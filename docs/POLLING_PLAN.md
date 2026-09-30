# Live Scoreboard Polling Plan

Status: **design, not implemented.** Written 2026-09-17.

---

## 1. Problem

The scoreboard path today is a one-shot, whole-season seed:

```
ESPN scoreboard API → csv/nfl/season_schedule.csv → blind COPY into Postgres
```

Three gaps make it unusable for live scores:

1. **No live path.** `main.py:73`'s `pull_new_week()` is `print("Pulling new week... TO DO")`.
2. **The load is not idempotent.** `nfl_seed.seed_scoreboard()` (`nfl_seed.py:422-448`) issues a positional `COPY` with no `ON CONFLICT`. The second run raises a unique violation on the `gameid` primary key. A poller writes the *same* game hundreds of times, so upsert is mandatory, not a nicety.
3. **It isn't wired in.** `main.py`'s `seed_db()` never calls `nfl_schedule_fetch_clean.main()`; the README confirms the module must be run by hand.

`nfl_scoreboard` has `gameid bigint primary key` and no other unique constraint, so **the upsert conflict target is `('gameid',)`** — ESPN's game id is stable across polls and is the natural identity for a live row.

---

## 2. Measurements

Every number below was taken live against the ESPN endpoint on 2026-09-17, week 2 of the 2026 season. Design decisions reference these rather than assumptions.

### Payload sizes

| Quantity | Value |
|---|---|
| Scoreboard response, wire (gzipped) | **21,740 bytes** |
| Scoreboard response, decompressed | 275,563 bytes |
| Events per response | 16 (the entire week) |
| One cleaned game, JSON | **259 bytes** |
| All 16 cleaned games, JSON | 4,124 bytes |
| Ratio, inbound : outbound per game | **~1064x** |

The response is ~1000x richer than the row we keep. Inbound traffic is ~99% of the total. **If only one direction is ever optimized, it is the fetch.**

Note the gzip gap: `requests` transparently decompresses, so `len(r.content)` reports 275 KB while only 21.7 KB crossed the socket. Use the `Content-Length` *response header* for wire cost and `len(r.content)` for parse cost — they answer different questions and differ by 12.7x here.

### What ESPN does and does not support

| Probe | Result | Consequence |
|---|---|---|
| `ETag` response header | **absent** | No `If-None-Match`. No cheap 304. Every poll pays full price. |
| `Last-Modified` header | **absent** | No `If-Modified-Since` either. |
| `Cache-Control` | `max-age=2` | ESPN considers data stale after 2s; polling faster buys nothing. |
| `Content-Encoding` | `gzip` | Already compressed; nothing to gain. |
| `dates=20260901-20270101` | **HTTP 400** | Date ranges rejected. Multi-week fetch = one request per week. |
| `dates=<range>` + `limit=1000` | **HTTP 400** | Same. |

The absence of validators is the most important finding: **there is no way to ask "has anything changed?" cheaply.** Any freshness we want, we pay 21.7 KB for. This rules out the usual conditional-request optimization and pushes all savings into *how often* we fetch and *how much we forward*.

### Connection reuse

Five sequential scoreboard fetches:

```
new conn each:    192    118    123    142    117   mean  138 ms
Session reuse:    153     43     44     59     70   mean   74 ms
```

And 300 POSTs to a local Python server:

```
keep-alive : 300 posts in 0.23s =  1319 req/s   p50 0.72 ms  p99 1.41 ms
new conn   : 300 posts in 5.12s =    59 req/s
```

**22x on the POST side, ~2x on the fetch side**, from reusing the TCP connection. The repo currently has no `requests.Session()` anywhere — `data_fetch.py` and `nfl_schedule_fetch_clean.py` both call module-level `requests.get`. This is the single cheapest improvement available.

### Server capacity

Our real load is 16 games per tick at one tick per 30s = **0.53 req/s**, against a measured 1319 req/s. That is **0.04% of capacity**, ~2500x headroom. Even on the slow no-keep-alive path there's 100x margin.

**Conclusion: overwhelming our own Python server is not a credible risk.** The real exposure is ESPN rate-limiting an undocumented public endpoint, which argues for polling conservatively and only when there is something to watch.

---

## 3. Architecture

Two tiers, deliberately separate because they have different costs and different failure modes.

```
┌─────────────────────────────────────────────────────────┐
│ Tier 1 — Daily schedule check     (~03:00 local)        │
│   fetch remaining weeks, one request each               │
│   detect flexes / postponements / new kickoff times     │
│   recompute polling windows                             │
│   ~390 KB/day, ~18 requests                             │
└───────────────────────┬─────────────────────────────────┘
                        │ writes window list
┌───────────────────────▼─────────────────────────────────┐
│ Tier 2 — Window poller            (only when live)      │
│   sleep until next window opens                         │
│   every 30s: fetch → clean → diff → batch POST          │
│   exit when every game in window is terminal            │
│   ~43 MB/week                                           │
└─────────────────────────────────────────────────────────┘
```

### The governing invariant

**One fetch per tick covers every live game.** The response always contains the full week regardless of how many games are in progress, so a 13-game Sunday afternoon costs exactly what a 1-game Thursday night costs. Any design that fetches per game multiplies cost by 16 for identical bytes.

This is worth stating explicitly because the natural loop shape — "for each game, poll until it's final" — is precisely wrong.

### Tier 1: daily schedule check

NFL schedules move. Sunday-night games get flexed with ~12 days' notice, and weather postpones games outright. A daily fetch of the remaining weeks catches this for ~390 KB.

Because date-range queries return 400, this is 18 sequential requests on one `Session`. At ~74ms each that's ~1.3 seconds of work, once a day.

Its output is the **window list** for the coming days. It should also refresh `csv/nfl/season_schedule.csv` so the existing seed path stays current — closing gap (3) from §1.

### Tier 2: window computation

A "slot" is not a kickoff time. Week 2 has 6 distinct kickoff times, but games overlap:

```
16 games, 6 distinct kickoff times:
  Thu 05:15PM MST   1 game
  Sun 10:00AM MST   8 games
  Sun 01:05PM MST   2 games
  Sun 01:25PM MST   3 games
  Sun 05:20PM MST   1 game
  Mon 05:15PM MST   1 game
```

Expand each kickoff by a nominal run time and merge intervals separated by less than a small gap:

```python
RUN = timedelta(hours=3, minutes=15)   # nominal game length
GAP = timedelta(minutes=30)            # merge windows closer than this
```

Week 2 then collapses to **4 windows totalling 16.4 live hours**:

```
Thu 05:15PM -> Thu 08:30PM  =  3.2 h
Sun 10:00AM -> Sun 04:40PM  =  6.7 h   (the 10:00, 1:05 and 1:25 slots merged)
Sun 05:20PM -> Sun 08:35PM  =  3.2 h
Mon 05:15PM -> Mon 08:30PM  =  3.2 h
```

Against 168 hours in a week, polling only inside these windows is a **10x reduction**. This dwarfs every other optimization in this document.

`RUN` is a lower bound used only for *scheduling*, never for deciding when to stop — overtime and long reviews routinely exceed it. The poller exits on game status (§5), not on the clock. The window end is a hint for when to *stop expecting* games, and the poller should extend past it if any game is still live.

### Poll interval

Chosen: **30 seconds.**

| Interval | Polls/week | Inbound/week | Inbound/season | Staleness |
|---|---|---|---|---|
| 20s | 2,955 | 64.2 MB | 1,156 MB | ≤20s |
| **30s** | **1,970** | **42.8 MB** | **771 MB** | **≤30s** |
| 60s | 985 | 21.4 MB | 385 MB | ≤60s |

30s balances freshness against traffic; scores rarely move meaningfully faster. `Cache-Control: max-age=2` sets the useful floor at ~2s, so 30s is comfortably conservative with respect to rate limiting.

An **adaptive interval** — 15s in the fourth quarter or when the margin is within one score, 60s otherwise — is the obvious refinement. It is deliberately *not* in v1: it adds state and edge cases for a saving smaller than the window-merging already delivers. Revisit once the fixed-interval version has run for a season.

---

## 4. Optimizing the fetch

### Session reuse

A module-level `requests.Session()`, created once, used by both tiers. Measured ~2x latency improvement (138ms → 74ms mean). The first request still pays TCP + TLS handshake; every subsequent one rides the open connection.

### Retry with backoff

`fetch_week()` today has `raise_for_status()` and nothing else — one transient 503 kills the loop. A poller runs unattended for hours and must survive blips.

There is no retry library in `requirements.txt` and no retry/backoff code anywhere in the repo. Recommend mounting a `urllib3.Retry` adapter on the Session rather than hand-rolling:

- retry on connection errors and 5xx
- exponential backoff, capped
- a small total attempt budget — a tick that can't complete in well under the 30s interval should be abandoned, not retried into the next tick
- **never retry a 4xx**; a 400 means the request shape is wrong and will stay wrong

A failed tick is not an error condition. Log it and carry on to the next one; the following tick re-fetches full state anyway, so there is nothing to reconcile.

### What not to attempt

Documented so nobody spends an afternoon on it: **conditional requests are unavailable.** No `ETag`, no `Last-Modified`. Sending `If-None-Match` gets a full 200 with the whole body. There is no 304 path.

Similarly, **do not try to widen the query.** `dates=<start>-<end>` returns 400, with or without `limit`.

---

## 5. Tracking what changed

### The diff

Keep the last-sent state in memory and forward only games whose volatile fields moved:

```python
def volatile(g):
    """The fields that actually change during play."""
    return (g['home_score'], g['away_score'], g['period'],
            g['gameclock'], g['game_status'])

# last: dict[str, tuple]  gameid -> volatile key
changed = [g for g in games if volatile(g) != last.get(g['gameid'])]
last.update({g['gameid']: volatile(g) for g in changed})
```

Immutable fields — `gameid`, `season`, `week`, `home_team`, `away_team` — are excluded because they never move within a window. `game_datetime` is excluded for the same reason at this tier; Tier 1 is what watches for reschedules.

A typical tick moves **1–3 of 16 games**, cutting outbound by roughly 80%.

### Cases to handle

**Cold start.** `last` is empty, so the first tick forwards every game. This is correct, not a bug — the receiver needs a baseline. It costs one 4.1 KB batch.

**Restart mid-window.** Same as cold start: everything is re-sent once. Because the receiver upserts on `gameid` this is harmless. Persisting `last` across restarts is possible but not worth the complexity for a 4 KB resend.

**`gameclock` dominates.** The clock ticks continuously during play, so almost any game that is genuinely in progress will diff on every tick. Most of the 80% saving therefore comes from games that are *not* currently running — pre-game, halftime, finished games still inside the window. If outbound traffic ever needs cutting further, dropping `gameclock` from the key is the lever, at the cost of clock freshness in the UI. Scores and period would still propagate immediately.

### Terminal statuses

A window closes when every game in it reaches a terminal state. The status vocabulary is already enumerated at `nfl_schedule_fetch_clean.py:28`:

```
STATUS_SCHEDULED, STATUS_IN_PROGRESS, STATUS_HALFTIME, STATUS_END_PERIOD,
STATUS_FINAL, STATUS_POSTPONED, STATUS_CANCELED, STATUS_DELAYED, STATUS_SUSPENDED
```

Terminal for our purposes:

```python
TERMINAL = {'STATUS_FINAL', 'STATUS_POSTPONED', 'STATUS_CANCELED', 'STATUS_SUSPENDED'}
```

`STATUS_DELAYED` is **not** terminal — a lightning delay resumes. It should, however, trigger a backoff to a slower interval, since nothing will change for a while.

> **Gotcha.** A loop keyed only on `STATUS_FINAL` never exits on a postponed game. It spins forever, hammering both ESPN and the receiving API. This exact shape — `while game['game_status'] != 'STATUS_FINAL'` with no other exit — currently exists in `tests/test_fetching.py`. Any implementation needs both the terminal-set check *and* a hard wall-clock cap on window duration as a backstop.

---

## 6. Batching the posts

### One request per tick

Send a single POST carrying an array of changed games, rather than one request per game:

```
POST {SCOREBOARD_API_URL}/scoreboard/batch
Content-Type: application/json
Authorization: Bearer <token>

{"games": [ {...}, {...} ]}
```

The saving is larger than the body math suggests. At 259 bytes per game, the request line, `Host`, `Authorization`, `Content-Type` and `User-Agent` headers are a substantial fraction of each message. Sixteen separate POSTs pay that overhead sixteen times; one batch pays it once.

### Connection reuse

A single module-level `httpx.Client`, opened once for the life of the poller. **Measured 22x** (1319 vs 59 req/s). This matters less for a batched design than an unbatched one, but it also removes per-request TLS handshake latency from the tick budget.

### Skip empty ticks

When the diff is empty, **send nothing at all.** No request, no empty array. Outside active play this is the common case, and a request that carries no information is pure cost on both ends.

### Idempotency

The receiver upserts on `gameid`, so a retried or duplicated batch converges to the same state. This is what makes the "re-send everything on restart" behaviour safe and lets the retry policy be naive.

### Ordering

Batches must be applied in order — an older batch overwriting a newer one would roll scores backwards. With a single-threaded poller and one in-flight request at a time this is automatic. **Do not parallelize the POSTs.** If throughput ever demands it, add a monotonically increasing tick sequence number and have the receiver reject stale batches.

---

## 7. Configuration

New `.env` variables (names only; values never belong in this file or in git):

| Variable | Purpose |
|---|---|
| `SCOREBOARD_API_URL` | Base URL of the receiving API |
| `SCOREBOARD_API_TOKEN` | Bearer token for the POST |
| `POLL_INTERVAL_SECONDS` | Defaults to 30 |

The existing `.env` holds only `API_KEY` and the `PG*` set, so all three are additions. `db.py` already calls `load_dotenv()`.

---

## 8. Prerequisites and known gaps

### Blocking

**The receiving endpoint does not exist.** There is no controller, service, entity, repository or DTO for the scoreboard anywhere in `springapi/src/main/java`. The table exists on both sides — `sql/schema/nfl_scoreboard.sql` and `springapi/.../V16__create_nfl_scoreboard.sql` — but nothing serves it.

Two consequences:

- `SecurityConfig.java` runs the `production` profile with `.anyRequest().authenticated()`, and the permit-list covers only `/login`, `/register`, `/oauth/google` and GETs on `/players/**`, `/teams/**`, `/stats/**`. A new POST route needs an explicit matcher and ideally an admin role; there is commented-out scaffolding for this.
- Field naming needs a decision. `clean_week()` emits snake_case matching the table columns exactly, while every existing Spring DTO is a camelCase Java record. The DTO needs `@JsonProperty` annotations or a naming strategy.

Development is **not** blocked: the `capture_server` fixture in `tests/conftest.py` stands in for the endpoint and records exactly what was sent.

### Data correctness, pre-existing

**Scores arrive as strings.** ESPN returns `"score": "27"`, and `clean_week()` passes it through untouched into an `int` column. Confirmed in `json/scoring/week.json`: `('SEA', 'home', "'0'")`. This is the same class of bug as `fg_long` in commit `ad7f2cd`. Coerce in `clean_week()`.

**Home/away is positional.** `nfl_schedule_fetch_clean.py:31-34` reads `competitors[0]` as home and `[1]` as away. Verified correct in saved data, but ESPN labels each competitor with a `homeAway` field, and keying off that is the robust form:

```python
teams = {c['homeAway']: c for c in comp['competitors']}
```

If ESPN ever reorders, the positional version silently swaps home and away — no crash, just wrong scores.

### Operational

**Logging config is a side effect of importing `db`.** `db.py:13-20` is the only `basicConfig` in the repo. A standalone poller that never imports `db` gets no handlers and logs nothing. Either `import db` or configure explicitly.

**Log volume.** A tick that changed nothing belongs at DEBUG. At 30s the poller emits ~2,880 lines/day, nearly all of them "0 changed", and at INFO that buries everything worth reading. Reserve INFO for ticks that actually moved rows, plus window open/close and error events. `database.log` is a relative path and lands in the cwd.

**Import style is inconsistent.** `main.py:3` prepends `python/` to `sys.path` so modules import flat (`import nfl_seed`), while `tests/test_fetching.py` uses package style (`from python.nfl_schedule_fetch_clean import ...`). The latter only resolves because `python3 -m pytest` puts the cwd on `sys.path`. A `pytest.ini` with `pythonpath = .` would pin it. Pick one convention before adding another module.

---

## 9. Verification

Tests must not depend on the network or on live game state — a suite that only passes during a game is not a suite.

**Offline fixtures.** Save one real ESPN response per interesting state (pre-game, in-progress, halftime, final, postponed) under `json/scoring/`. Feed them to `clean_week()` directly; no HTTP involved.

**Diff logic.** Pure function, no I/O. Assert that identical consecutive snapshots produce an empty change list, that a score change produces exactly one game, and that a cold start produces all of them.

**Window computation.** Pure function. Assert week 2's 16 games collapse to the 4 windows in §3, and that a game starting inside another's run time merges rather than opening a new window.

**Batching and transport.** Use the existing `capture_server` fixture, which yields `(url, received)` and records method, path, headers and parsed body per request. Assert one request per tick, the expected game count in the array, and — importantly — **zero requests on an empty diff**.

**Termination.** Drive the poller with a scripted sequence of snapshots ending in `STATUS_POSTPONED` and assert it exits. This is the regression test for the infinite-loop gotcha in §5.

---

## 10. Implementation steps

Ordered so that each step is independently testable and nothing depends on the Spring endpoint until the last one. Steps 1–2 are useful on their own even if the poller is never built.

### Step 0 — Pin the import path

**File:** new `pytest.ini` at the repo root.

```ini
[pytest]
pythonpath = .
```

Today `from python.nfl_schedule_fetch_clean import ...` only resolves because `python3 -m pytest` puts the cwd on `sys.path`; bare `pytest` fails with `ModuleNotFoundError`. Pin it before adding more modules.

**Done when:** both `pytest` and `python3 -m pytest` collect and pass from the repo root.

### Step 1 — Fix `clean_week()` correctness

**File:** `python/nfl_schedule_fetch_clean.py`, the dict built at lines 22–35.

Two changes, both in §8:

- Coerce `home_score` / `away_score` with `int()`. ESPN sends `"27"`; the column is `int`. Guard the pre-game case where the field can be absent or empty.
- Replace positional `competitors[0]` / `[1]` with a lookup keyed on each competitor's `homeAway` field.

```python
comp = event['competitions'][0]
teams = {c['homeAway']: c for c in comp['competitors']}
```

**Done when:** a test feeding a saved pre-game, in-progress and final response asserts `isinstance(g['home_score'], int)` and that home/away match the `homeAway` labels.

**Watch for:** `period` is `0` pre-game, while the column comment says 1–5. Decide whether `0` is allowed or mapped to NULL — the column is `NOT NULL`, so it must be one or the other.

### Step 2 — Session and retry

**File:** `python/nfl_schedule_fetch_clean.py`.

Add a module-level `requests.Session()` with a mounted `HTTPAdapter(max_retries=Retry(...))` — retry on connection errors and 5xx, exponential backoff, small attempt budget, never on 4xx. Change `fetch_week()` to use it. Keep `timeout=30`.

`requirements.txt` needs no new entry; `urllib3` ships with `requests`.

**Done when:** `fetch_week()` survives a simulated 503 and gives up rather than hanging on a 400. Measured expectation: repeated fetches drop from ~138ms to ~74ms mean.

### Step 3 — Pure functions, no I/O

**File:** new `python/live_poller.py`.

Write these four first, with no network and no clock, so they are trivially testable:

```python
def volatile(game: dict) -> tuple
    # the diff key from §5

def diff(games: list[dict], last: dict[str, tuple]) -> tuple[list[dict], dict[str, tuple]]
    # returns (changed_games, updated_last) -- pure, does not mutate `last`

def merge_windows(games: list[dict], run=RUN, gap=GAP) -> list[tuple[datetime, datetime]]
    # §3 window collapsing

def is_window_done(games: list[dict]) -> bool
    # all(g['game_status'] in TERMINAL for g in games)
```

Module constants: `RUN = timedelta(hours=3, minutes=15)`, `GAP = timedelta(minutes=30)`, `TERMINAL = {...}` from §5.

**Done when:** unit tests cover identical-snapshot → empty diff, score change → exactly one game, cold start → all games, week-2 fixture → the 4 windows in §3, and a `STATUS_POSTPONED` snapshot → `is_window_done()` is true.

### Step 4 — The sender

**File:** `python/live_poller.py`.

```python
def send_batch(client: httpx.Client, games: list[dict]) -> bool
    # POST {url}/scoreboard/batch with {"games": [...]}; no-op returning True on empty
```

Takes the client as a parameter rather than creating one — that is what makes it testable against `capture_server`, and it matches the injection pattern `sleeper_fetch.get_rosters()` already uses. Read `SCOREBOARD_API_URL` and `SCOREBOARD_API_TOKEN` via `os.getenv` at module level.

**Done when:** a `capture_server` test asserts one request per call, the right game count in the body, the `Authorization` header present, and **zero requests for an empty list**.

### Step 5 — The loop

**File:** `python/live_poller.py`.

```python
def poll_window(window_end: datetime, *, interval: int = 30) -> None
def next_window(now: datetime) -> tuple[datetime, datetime] | None
def main() -> int
```

`poll_window` is the tick loop: fetch → clean → diff → send → sleep. It exits on `is_window_done()` **or** a hard wall-clock cap past `window_end` (the §5 backstop against a game that never reports terminal). A failed tick logs and continues rather than raising.

Call `import db` at the top, or the module gets no log handlers (§8).

**Done when:** driving the loop with a scripted sequence of snapshots ending in `STATUS_POSTPONED` exits cleanly, and a sequence that never goes terminal exits on the cap.

### Step 6 — Daily schedule check

**File:** `python/live_poller.py` or alongside it.

```python
def refresh_schedule(season: int, from_week: int) -> list[dict]
```

Fetches remaining weeks on the shared Session (one request each — date ranges are 400, §2), rewrites `csv/nfl/season_schedule.csv`, returns the games for window computation. This also closes gap (3) from §1, since nothing currently refreshes that CSV from the menu.

**Done when:** it writes the CSV and its output feeds `merge_windows()` unchanged.

### Step 7 — Wire into the CLI

**File:** `main.py:73`, the `pull_new_week()` stub.

Replace the `print("TO DO")` with a call into the poller. Note `main.py:3` prepends `python/` to `sys.path`, so the import there is flat (`import live_poller`), not `from python import live_poller`.

**Done when:** the menu item runs the daily refresh and enters the next window, or reports that no window is upcoming.

### Step 8 — The receiving endpoint (blocked)

**Files:** `springapi/src/main/java/.../scoreboard/` — controller, DTO, service, repository.

Needs `POST /scoreboard/batch` accepting `{"games": [...]}`, upserting on `gameid`, plus a `SecurityConfig.java` matcher since the `production` profile is `.anyRequest().authenticated()`. The DTO needs `@JsonProperty` or a naming strategy for the snake_case payload (§8).

Everything above is testable against `capture_server` without this; only real delivery is blocked.

## 11. Follow-on work

Implementation would land as `python/live_poller.py`, wired into `main.py`'s `pull_new_week()` menu item, which is currently a stub and is the natural mount point.

If the poller is ever pointed at Postgres directly rather than at the API, it needs an upsert helper that does not exist yet — `db.py` has only `connect()`. `league_seed.py`'s `copy_stage()` is the closest existing pattern: it stages into a temp table built with `create temp table ... as select ... with no data`, then merges. Note it uses `ON CONFLICT DO NOTHING`, which cannot apply live score changes; a poller needs `DO UPDATE`.

> **Worth checking first:** a `python/live_update.py` appears to have existed at some point — it is referenced by name, with line numbers for its `upsert()` and `diff()` functions, in older project notes, but the file is not in the working tree. It sounds like a prior prototype of exactly this poller. `git log --all -- python/live_update.py` before writing from scratch.

Unrelated but noted while surveying: `python/espn_fetch_clean.py:93-97` contains committed ESPN credentials (`swid` and `espn_s2` cookies). Those should be rotated and moved to `.env`.
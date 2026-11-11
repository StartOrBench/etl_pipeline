# etl_pipeline

Recurring jobs that keep StartOrBench's data fresh after the database is seeded. Seeding (building the
schema and loading nflverse data) lives in [database_local](https://github.com/StartOrBench/database_local);
the API lives in [SpringAPI](https://github.com/StartOrBench/SpringAPI).

## Jobs

| Job | Command | Schedule | What it does |
|---|---|---|---|
| Rosters | `python -m pipeline.main rosters` | Daily, 8:00 AM ET | Refetches every imported Sleeper/ESPN league's rosters and replaces them via `POST /fantasy/rosters/batch` |
| Standings | `python -m pipeline.main standings` | Tuesdays, 8:00 AM ET | Refetches wins/losses/points and each league's current week, and upserts them via `POST /fantasy/teams/standings/batch` |
| Scoreboard | `python -m pipeline.main scoreboard` | Game days, shortly before each kickoff window | Polls ESPN's NFL scoreboard every 30s and upserts the games that changed via `POST /nfl/scoreboard/batch`. Exits once no game is live or kicking off within 15 minutes; a second run started while one is going exits immediately |
| Box scores | `python -m pipeline.main boxscores` | Game days, alongside the scoreboard | Polls Sleeper's weekly stats every 30s and sends the lines that changed: player box-score columns via `POST /stats/weekly/live/batch`, D/ST lines via `POST /stats/weekly/defense/live/batch`. The poll after a game ends is what stores its final D/ST numbers. Stops the same way as the scoreboard, and a second run exits immediately |
| Matchups | `python -m pipeline.main matchups` | Tuesdays, 8:15 AM ET | For every imported league, fetches the regular season's pairings (Sleeper `/league/{id}/matchups/{week}`, ESPN's whole schedule in one request) and posts each league's weeks via `POST /fantasy/schedule/batch`, one league per request, so commissioner edits land (a newly imported league's pairings are already loaded by the API's `POST /import`). Then sends the final points and result (H/A/T) of finished games that aren't stored yet via `PUT /fantasy/schedule/matchups/batch`, keyed by `matchup_id`. Sleeper has no home side, so the lower `roster_id` is home; its weeks up to `last_scored_leg` are final, and ESPN's are final once `winner` isn't `UNDECIDED`. Playoff weeks aren't loaded |
| Matchup scores | `python -m pipeline.main matchup_scores` | Game days, alongside the scoreboard | Polls every imported league's current-week points every 2 minutes (Sleeper matchups, ESPN's `totalPointsLive`) and sends the ones that changed via `PUT /fantasy/schedule/matchups/batch`, points only; results stay with the daily job. Stops the same way as the scoreboard, and a second run exits immediately |
| Final stats | `python -m pipeline.main final_stats` | Daily, 6:00 AM ET, September–February | Loads nflverse player and team stats, shapes them to the table columns and upserts the latest week plus season totals via the four `/stats/{weekly,season}[/team]/final/batch` routes. Schedule it outside game windows so it never overlaps a box score run |
| Players | `python -m pipeline.main players` | Tuesdays, 5:30 AM ET, August–February | Loads nflverse's rosters for the season and posts them via `POST /players/batch`, matched on `gsis_id`. Keeps team, status and active current for players we already have and adds new ones, except offensive linemen and long snappers. A player with no `nfl_player_info` row has their final stats dropped, so this runs ahead of `final_stats`. |
| Settle week | `python -m pipeline.main settle_week` | Tuesdays and Wednesdays, 9:00 AM ET | Asks the API to score and advance every native league waiting on a finished week: `POST /fantasy/leagues/weekly/settle {season, week}`, one request per week from the oldest week any league is stuck on up to the latest week whose games are all final, oldest first. The API decides whether the week's stats are final; a `GAMES_NOT_FINAL` / `STATS_NOT_FINAL` skip is normal on Tuesday and retried Wednesday, and counts as a failure once the week's last game ended more than `SETTLE_GRACE_HOURS` (default 30) ago. **Unlike the other jobs it exits non-zero** on any failure (HTTP error, timeout, missing `STATS_SERVICE_KEY`, `ERROR` or unknown skip reason, malformed response, an `http://` non-local `SOB_API_URL`) so cron shows it; nothing to settle exits 0. A second run while one is going exits 0 immediately (Postgres advisory lock). Logs carry league ids and reason codes only |
| Injuries | `python -m pipeline.main injuries` | Tuesday–Saturday, 5:00 PM ET, plus 75 minutes before each kickoff window | Fetches ESPN's league-wide injury report, swaps each ESPN athlete id for our `player_id` through `nfl_player_id_link`, and upserts the rows via `POST /injuries/batch`, keyed by ESPN's `injury_id`. Players with no id link (or no `nfl_player_info` row) are dropped. The 5 PM run picks up the day's practice reports; the pre-kickoff run catches inactives and late status changes |
| Schedule | `python -m pipeline.main schedule --install` | Daily, 7:10 AM ET | Rewrites the crontab: the jobs above, plus a scoreboard, box score and matchup scores start 10 minutes before each upcoming kickoff in `nfl_scoreboard`, and an injuries run 75 minutes before it. See [Scheduling](#scheduling) |

Leagues get into the database through the API's `POST /import` (a user linking their Sleeper or ESPN
account). These jobs only refresh leagues that are already there.

### How the jobs talk to the API

The batch endpoints only accept a `SERVICE`-role token. Each job gets one from `POST /service-auth/token`
by sending the current epoch-millis timestamp and `hex(HMAC-SHA256(STATS_SERVICE_KEY, timestamp))`. The key
is shared with the API ahead of time through `STATS_SERVICE_KEY` and never goes over the wire. Tokens
expire after 5 minutes, so a new one is requested for each batch.

The jobs read Postgres directly for the list of leagues, our team and defense ids, player id links, the stats
tables' columns, the stored matchups, and the ESPN cookies users saved on import. All writes go
through the API.

Stats that are missing at the source are sent as `null`, never `0`. Sleeper leaves out stats that are zero, so
for a player or D/ST that played, a missing Sleeper stat is `0`.

## Setup

1. **Python 3.10+**, then:

   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Postgres and the API running.** The jobs need the seeded database and a reachable `SOB_API_URL`.

Run everything from the repo root with `python -m ...`, so the `pipeline` and `python` packages resolve.
Job logs are written to `pipeline/pipeline.log` as well as the console.

`settle_week` also reads `SETTLE_GRACE_HOURS` (default `30`) and refuses to run if `SOB_API_URL` is plain `http://` to anything but localhost.

## Scheduling

The schedule job owns a block of the crontab between `# BEGIN etl_pipeline` and `# END etl_pipeline` and leaves
every other line alone. Times are written in the machine's own time zone, since that's what cron uses.

```bash
python -m pipeline.main schedule             # print the block
python -m pipeline.main schedule --install   # install it; the block reinstalls itself every morning after that
python -m pipeline.main schedule --out etl_crontab --tz UTC --repo-dir /opt/etl_pipeline   # for another machine
```

A scoreboard run at 7:00 AM ET stores the current week's games, and the schedule run after it picks up their
kickoffs, so flex-week and playoff games get scheduled once ESPN sets their times. Each kickoff window (every
distinct kickoff time, e.g. Sunday 1:00, 4:05/4:25 and 8:20 PM) gets an injuries run 75 minutes ahead and the
three pollers 10 minutes ahead. Until then ESPN lists them at
midnight ET and they're skipped. Pollers that start while one is already running exit right away, so starting
one before every kickoff is safe.

Commands run from the repo with `.venv/bin/python` and append to `pipeline/cron.log`. On macOS, cron needs Full
Disk Access to read a repo under `~/Documents`, and the machine has to be awake with Postgres and the API up.

## Layout

```
pipeline/     job entry point (main.py), the third-party fantasy jobs (thirdpartyfantasy.py), imported
              leagues' matchups and live matchup scores (fantasy_matchups.py), the live
              scoreboard and box score pollers (nfl_scoreboard.py, nfl_boxscores.py), the nightly final
              stats job (nfl_final_stats.py), injury reports (injuries.py), weekly settlement (settlement.py)
              and the crontab builder
              (schedule.py)
python/       db connection, Sleeper fetch/clean, ESPN fetch/clean, nflverse stats clean
sql/queries/  the batch SQL as the API runs it, for the tests
tests/        pytest suite (fixtures/ holds saved Sleeper and ESPN responses)
docs/         design notes
```

## Tests

```bash
python -m pytest -q
```

- The database tests run against the Postgres in `.env`, each inside a transaction that's rolled back.
- The payload tests (`test_rosters_payload.py`, `test_standings_payload.py`) call Sleeper and ESPN live
  and capture the batch instead of sending it.
- The import and current-week SQL tests run the API's own SQL from a SpringAPI checkout, `../springapi`
  by default or `SPRINGAPI_DIR`. They're skipped if it isn't found.
- The live ESPN tests in `test_espn_clean.py` are skipped unless `ESPN_SWID` and `ESPN_S2` are set.
- The scoreboard tests run from saved scoreboards in `tests/fixtures/nfl/`; the one live fetch is skipped unless
  `ESPN_LIVE=1`.
- The box score tests fake Sleeper, ESPN and the database; the live Sleeper fetch is skipped unless `SLEEPER_LIVE=1`.
- The final stats tests fake nflverse and the database; the live nflverse fetch is skipped unless `NFL_LIVE=1`.
- The injury tests (`test_injuries.py`, `test_update_injuries.py`) fake ESPN, the API and the database; the live
  ESPN fetch and the id-link lookup against the `.env` database are skipped unless `ESPN_LIVE=1`.
- The matchup tests (`test_fantasy_matchups.py`) run from hand-built Sleeper and ESPN rows with no network or
  database.

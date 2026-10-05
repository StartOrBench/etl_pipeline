# etl_pipeline

Recurring jobs that keep StartOrBench's data fresh after the database is seeded. Seeding (building the
schema and loading nflverse data) lives in [database_local](https://github.com/StartOrBench/database_local);
the API lives in [SpringAPI](https://github.com/StartOrBench/SpringAPI).

## Jobs

| Job | Command | Schedule | What it does |
|---|---|---|---|
| Rosters | `python -m pipeline.main rosters` | Daily, 8:00 AM ET | Refetches every imported Sleeper/ESPN league's rosters and replaces them via `POST /fantasy/rosters/batch` |
| Standings | `python -m pipeline.main standings` | Tuesdays, 8:00 AM ET | Refetches wins/losses/points and each league's current week, and upserts them via `POST /fantasy/teams/standings/batch` |
| Scoreboard | `python -m pipeline.main scoreboard` | Game days, shortly before each kickoff window | Polls ESPN's NFL scoreboard every 30s and upserts the games that changed via `POST /nfl/scoreboard/batch` (endpoint not in SpringAPI yet). Exits once no game is live or kicking off within 15 minutes; a second run started while one is going exits immediately |

Leagues get into the database through the API's `POST /import` (a user linking their Sleeper or ESPN
account). These jobs only refresh leagues that are already there.

### How the jobs talk to the API

The batch endpoints only accept a `SERVICE`-role token. Each job gets one from `POST /service-auth/token`
by sending the current epoch-millis timestamp and `hex(HMAC-SHA256(STATS_SERVICE_KEY, timestamp))`. The key
is shared with the API ahead of time through `STATS_SERVICE_KEY` and never goes over the wire. Tokens
expire after 5 minutes, so a new one is requested for each batch.

The jobs read Postgres directly for the list of leagues, our team ids, player id links and the ESPN
cookies users saved on import. All writes go through the API.

## Setup

1. **Python 3.10+**, then:

   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Postgres and the API running.** The jobs need the seeded database and a reachable `SOB_API_URL`.

Run everything from the repo root with `python -m ...`, so the `pipeline` and `python` packages resolve.
Job logs are written to `pipeline/pipeline.log` as well as the console.

## Layout

```
pipeline/     job entry point (main.py), the third-party fantasy jobs (thirdpartyfantasy.py) and the live
              scoreboard poller (nfl_scoreboard.py)
python/       db connection, Sleeper fetch/clean, ESPN fetch/clean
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

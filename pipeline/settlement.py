"""
Weekly settlement trigger. Asks the API to score and advance every native league that is waiting on a finished NFL
week: POST /fantasy/leagues/weekly/settle {season, week} with a SERVICE token, one week at a time from the oldest
week any league is stuck on up to the latest fully final week, so a league that fell behind catches up in order.

The API decides whether a week is really final (every game over and every starter's stats in) and answers 200 with
the leagues it skipped. Early in the week that is normal (Tuesday's run may beat the stats load; Wednesday's retries),
so a skip only counts as a failure once the week's last game ended more than SETTLE_GRACE_HOURS ago. Unlike the other
jobs this one reports failure through its exit status, so cron mail / the log shows a stuck week.

Logs carry league ids and reason codes only: never the key, token, signature, Authorization header or a response body.
"""
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

import python.db
from pipeline import service

logger = logging.getLogger(__name__)

# any constant works; it only has to be the same for every settle run (see SCOREBOARD_LOCK_ID in main.py)
SETTLE_LOCK_ID = 7_301_003
settle_url = '/fantasy/leagues/weekly/settle'
EXPECTED_SKIPS = {'GAMES_NOT_FINAL', 'STATS_NOT_FINAL'}
# the scoreboard stores kickoff times only; a game is over about this long after kickoff
GAME_LENGTH = timedelta(hours=4)
LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1'}
REQUEST_TIMEOUT = 30

# a postponed/canceled game never counts as final, same as the API
FINAL_WEEKS_SQL = """
    select week from nfl_scoreboard where season = %s group by week
    having bool_and(game_state = 'post'
                    and game_status not in ('STATUS_POSTPONED', 'STATUS_CANCELED', 'STATUS_SUSPENDED', 'STATUS_DELAYED'))
    order by week desc limit 1"""


@dataclass(frozen=True)
class Target:
    """One settle request: the season and week, and when the week's last game was over (None if unknown)."""
    season: int
    week: int
    last_game_end: datetime | None


def grace_hours() -> float:
    return float(os.getenv('SETTLE_GRACE_HOURS', '30'))


def plan_weeks(cur) -> list[Target]:
    """
    Per season with IN_SEASON native leagues: every week from the oldest current_week up to the latest week in which
    every game is final, oldest first. Nothing to do (no league behind, no fully final week) gives an empty list.
    """
    targets = []
    behind = cur.execute("""select season, min(current_week) from fantasy_leagues
                            where provider = 'SOB' and status = 'IN_SEASON' and current_week is not null
                            group by season order by season""").fetchall()
    for season, oldest in behind:
        final = cur.execute(FINAL_WEEKS_SQL, (season,)).fetchone()
        if final is None or final[0] < oldest:
            continue
        ends = dict(cur.execute("""select week, max(game_datetime) from nfl_scoreboard
                                   where season = %s and week between %s and %s group by week""",
                                (season, oldest, final[0])).fetchall())
        for week in range(oldest, final[0] + 1):
            kickoff = ends.get(week)
            targets.append(Target(season, week, kickoff + GAME_LENGTH if kickoff else None))
    return targets


def api_url_is_safe(url: str) -> bool:
    """https anywhere, plain http only for a local API."""
    parsed = urlparse(url)
    return parsed.scheme == 'https' or (parsed.scheme == 'http' and parsed.hostname in LOCAL_HOSTS)


def skip_is_expected(target: Target, reason, now: datetime) -> bool:
    """GAMES_NOT_FINAL / STATS_NOT_FINAL are fine while the week is recent; later they mean something is stuck."""
    if reason not in EXPECTED_SKIPS or target.last_game_end is None:
        return False
    return now - target.last_game_end <= timedelta(hours=grace_hours())


def parse_response(body) -> tuple[list, list]:
    """The settled and skipped lists, or ValueError if the body isn't the documented shape."""
    if not isinstance(body, dict) or not isinstance(body.get('settled'), list) or not isinstance(body.get('skipped'), list):
        raise ValueError('malformed settle response')
    for entry in body['settled']:
        if not isinstance(entry, dict) or not isinstance(entry.get('leagueId'), int):
            raise ValueError('malformed settle response')
    for entry in body['skipped']:
        if not isinstance(entry, dict) or not isinstance(entry.get('leagueId'), int) or not isinstance(entry.get('reason'), str):
            raise ValueError('malformed settle response')
    return body['settled'], body['skipped']


def settle_targets(targets: list[Target], now: datetime) -> int:
    """
    Sends one request per target in order. Returns 0 if everything came back settled or expectedly skipped, 1 otherwise.
    A transport or HTTP failure stops the run (the API is down or refusing us); a league-level ERROR or an unexpected
    skip is recorded and the later weeks still run.
    """
    failed = False
    try:
        with httpx.Client() as client:
            for target in targets:
                token = service.service_token(client)
                response = client.post(service.SOB_API_URL + settle_url,
                                       json={'season': target.season, 'week': target.week},
                                       headers={'Authorization': f'Bearer {token}'},
                                       timeout=REQUEST_TIMEOUT)
                response.raise_for_status()
                try:
                    settled, skipped = parse_response(response.json())
                except ValueError:
                    logger.error(f'Settle season {target.season} week {target.week}: malformed response')
                    failed = True
                    continue

                if settled:
                    logger.info(f'Settled season {target.season} week {target.week}: leagues '
                                f'{sorted(s["leagueId"] for s in settled)}')
                for entry in skipped:
                    if skip_is_expected(target, entry['reason'], now):
                        logger.info(f'Season {target.season} week {target.week}: league {entry["leagueId"]} not ready '
                                    f'({entry["reason"]}); the next run retries')
                    else:
                        logger.error(f'Season {target.season} week {target.week}: league {entry["leagueId"]} skipped '
                                     f'({entry["reason"]})')
                        failed = True
    except httpx.HTTPStatusError as e:
        logger.error(f'Settle failed: HTTP {e.response.status_code}')
        return 1
    except RuntimeError as e:      # service_token: STATS_SERVICE_KEY not set
        logger.error(f'Settle failed: {e}')
        return 1
    except Exception as e:
        logger.error(f'Settle failed: {type(e).__name__}')
        return 1
    return 1 if failed else 0


def settle_week(now: datetime | None = None) -> int:
    """
    The job. Returns the process exit status: 0 for nothing to do, all settled, expected waiting, or another run
    already going; 1 for anything that needs a person to look.
    """
    if not api_url_is_safe(service.SOB_API_URL):
        logger.error('Settle refused: SOB_API_URL must be https unless it is localhost')
        return 1
    now = now or datetime.now(timezone.utc)

    with python.db.connect() as conn:
        if not conn.execute('select pg_try_advisory_lock(%s)', (SETTLE_LOCK_ID,)).fetchone()[0]:
            logger.info('Another settle run is in progress; exiting.')
            return 0
        try:
            conn.commit()
            with conn.cursor() as cur:
                targets = plan_weeks(cur)
            conn.commit()
            if not targets:
                logger.info('Nothing to settle.')
                return 0
            logger.info(f'Settling {[(t.season, t.week) for t in targets]}')
            return settle_targets(targets, now)
        finally:
            conn.rollback()
            conn.execute('select pg_advisory_unlock(%s)', (SETTLE_LOCK_ID,))
            conn.commit()

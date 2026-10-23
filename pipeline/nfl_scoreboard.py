import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any
import os
import httpx
import jsondiff
from pipeline.service import service_token

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
scoreboard_batch_url = "/nfl/scoreboard/batch"

SCOREBOARD_URL = 'https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard'
POLL_SECONDS = 30
KICKOFF_BUFFER = timedelta(minutes=15)
MAX_RUNTIME = timedelta(hours=14)
TEAM_CODES = {'WSH': 'WAS'}
logger = logging.getLogger(__name__)

def utcnow() -> datetime:
    return datetime.now(timezone.utc)

def fetch_scoreboard() -> Any:
    """
    Fetch the scoreboard json, raising httpx.HTTPStatusError on a non-2xx response.
    """
    r = httpx.get(SCOREBOARD_URL, timeout=10)
    r.raise_for_status()
    return r.json()


def game_row(event: dict) -> dict:
    """One nfl_scoreboard row. competitors[0] is always the home team."""
    home, away = event['competitions'][0]['competitors'][:2]
    return {
        'gameid': event['id'],
        'season': event['season']['year'],
        'week': event['week']['number'],
        'game_datetime': event['date'],
        'game_state': event['status']['type']['state'],
        'game_status': event['status']['type']['name'],
        'period': event['status']['period'],
        'gameclock': event['status']['displayClock'],
        'home_team': team_code(home['team']['abbreviation']),
        'home_score': int(home['score']),
        'away_team': team_code(away['team']['abbreviation']),
        'away_score': int(away['score'])
    }

def team_code(abbreviation: str) -> str:
    """ESPN's team abbreviation as our team_key."""
    return TEAM_CODES.get(abbreviation, abbreviation)

def fetch_scoreboard_diff(old_sb, new_sb) -> list[dict]:
    """
    Rows for the games that changed between two scoreboards. A live game changes both its competitions and its
    status (the clock), so a diff with more than one top-level key is a game needing an update.
    The events list never changes size, so each game is diffed against its partner.
    """
    diff = {i: jsondiff.diff(old, new) for i, (old, new) in enumerate(zip(old_sb["events"], new_sb["events"]))}
    live_games = {int(k): v for k, v in diff.items() if len(v) > 1}
    game_data = [game_row(new_sb["events"][arr_pos]) for arr_pos in live_games.keys()]
    logger.info(f"Found {len(game_data)} games needing update")
    return game_data

def should_keep_polling(sb, now: datetime) -> bool:
    """True while any game is live or kicks off within KICKOFF_BUFFER."""
    for event in sb['events']:
        state = event['status']['type']['state']
        kickoff = datetime.fromisoformat(event['date'].replace('Z', '+00:00'))
        if state == 'in' or (state == 'pre' and kickoff - now <= KICKOFF_BUFFER):
            return True
    return False

def send_scoreboard_batch(rows: list[dict]) -> bool:
    """
    POSTs the changed games, one row per game. The receiver upserts on gameid.
    :return: True if the batch was delivered or there was nothing to send
    """
    if not rows:
        logger.info('No scoreboard changes to send.')
        return True

    try:
        with httpx.Client() as client:
            response = client.post(SOB_API_URL + scoreboard_batch_url,
                                   json=rows,
                                   headers={'Authorization': f'Bearer {service_token(client)}'},
                                   timeout=10)
            response.raise_for_status()
        logger.info(f'Sent {len(rows)} scoreboard rows.')
        return True
    except Exception as e:
        logger.error(f'Error sending scoreboard batch: {e}')
        return False

def update_nfl_scoreboard(fetch=fetch_scoreboard, send=send_scoreboard_batch, sleep=time.sleep, now=utcnow):
    """
    Polls the scoreboard every POLL_SECONDS and sends the games that changed, until nothing is live or about to
    kick off. The first poll sends every game to seed the table. The baseline only advances once a send succeeds,
    so a failed send is still in the next diff and gets retried.
    """
    started = now()
    old_sb = None
    while now() - started < MAX_RUNTIME:
        try:
            sb = fetch()
        except Exception as e:
            logger.warning(f'Error fetching {SCOREBOARD_URL}, retrying: {e}')
            sleep(POLL_SECONDS)
            continue

        data = [game_row(e) for e in sb['events']] if old_sb is None else fetch_scoreboard_diff(old_sb, sb)
        if not data or send(data):
            old_sb = sb

        if old_sb is sb and not should_keep_polling(sb, now()):
            logger.info('No live or upcoming games; stopping.')
            return
        sleep(POLL_SECONDS)
    logger.warning(f'Stopped after hitting MAX_RUNTIME ({MAX_RUNTIME}).')
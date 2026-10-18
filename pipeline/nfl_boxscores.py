import httpx
import logging

logger = logging.getLogger(__name__)

def get_week() -> (int, int, str):
    r = httpx.get('https://api.sleeper.app/v1/state/nfl')
    if r.status_code == 200:
        data = r.json()
        week = int(data['week'])
        season = int(data['season'])
        season_type = str(data['season_type'])
        return week,season,season_type
    else:
        logger.error(f"Error fetching current week from Sleeper: {r.status_code}")
        raise Exception
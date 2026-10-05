from typing import Any

import httpx
import logging

logger = logging.getLogger(__name__)

BOXSCORE_URL = STATS_URL = f'https://site.web.api.espn.com/apis/site/v2/sports/football/nfl/summary?event={0}'
def fetch_boxscore(game_id) -> Any | Exception:
    """
    Fetch the boxscore json or returns response exception.
    """
    r = httpx.get(get_boxscore_url(game_id))
    if r.status_code == 200:
        return r.json()
    else:
        logger.error(f"Error fetching {BOXSCORE_URL}: {r.status_code}")
        raise Exception

def get_boxscore_url(game_id):
    return BOXSCORE_URL.format(game_id)
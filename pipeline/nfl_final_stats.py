import nflreadpy as nfl
import logging
import python.nfl_stats_clean
import python.db
import httpx
import os
from pipeline.service import service_token

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
# one route per row type, in the same order as clean_stats() returns them
final_stats_urls = ('/stats/weekly/final/batch',         # player week
                    '/stats/season/final/batch',         # player season
                    '/stats/weekly/team/final/batch',    # team week
                    '/stats/season/team/final/batch')    # team season
logger = logging.getLogger(__name__)
SEASON = 2026

# --- fetchers for player + team stats ---

def get_final_player_stats_week():
    data = nfl.load_player_stats(SEASON, summary_level='week')
    logger.info('Player weekly stats fetched.')
    return data
def get_final_player_stats_season():
    data = nfl.load_player_stats(SEASON, summary_level='reg+post')
    logger.info('Player season stats fetched.')
    return data

def get_final_team_stats_week():
    data = nfl.load_team_stats(SEASON, summary_level='week')
    logger.info('Team weekly stats fetched.')
    return data
def get_final_team_stats_season():
    data = nfl.load_team_stats(SEASON, summary_level='reg+post')
    logger.info('Team season stats fetched.')
    return data

def clean_stats() -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """
    Clean the final stats data
    """
    player_week = python.nfl_stats_clean.clean_nfl_player_weekly_stats(get_final_player_stats_week())
    player_season = python.nfl_stats_clean.clean_nfl_player_season_stats(get_final_player_stats_season())
    team_week = python.nfl_stats_clean.clean_nfl_team_weekly_stats(get_final_team_stats_week())
    team_season = python.nfl_stats_clean.clean_nfl_team_seasonal_stats(get_final_team_stats_season())

    # Join given ids (gsis_id) to our player ids (uuid)
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            cur.execute('''select gsis_id, player_id from nfl_player_id_link where gsis_id is not null;''')
            ids = dict(cur.fetchall())

    player_week = link_player_ids(ids, player_week)
    player_season = link_player_ids(ids, player_season)

    return player_week, player_season, team_week, team_season

def link_player_ids(ids: dict, rows: list[dict]) -> list[dict]:
    """
    Swaps nflverse's player_id (a gsis_id, e.g. '00-0033873') for our uuid player_id.
    Rows for players missing from nfl_player_id_link are dropped.
    """
    linked = []
    for row in rows:
        player_id = ids.get(row['player_id'])
        if player_id is None:
            continue
        linked.append({**row, 'player_id': str(player_id)})
    if len(linked) < len(rows):
        logger.info(f'Dropped {len(rows) - len(linked)} stat rows with no gsis_id link.')
    return linked

def send_stats_batch(stats: tuple[list[dict], list[dict], list[dict], list[dict]]) -> bool:
    """
    Posts player_week, player_season, team_week and team_season each to its own route, as a bare list.
    An empty list is skipped (the API rejects []). A failed post doesn't stop the rest.
    Returns True only if every non-empty list was delivered.
    """
    delivered = True
    with httpx.Client() as client:
        for url, rows in zip(final_stats_urls, stats):
            if not rows:
                logger.info(f'No rows for {url}; skipped.')
                continue
            try:
                response = client.post(SOB_API_URL + url,
                                       json=rows,
                                       headers={'Authorization': f'Bearer {service_token(client)}'},
                                       timeout=10)
                response.raise_for_status()
                logger.info(f'Sent {len(rows)} rows to {url}.')
            except Exception as e:
                logger.error(f'Error sending {url}: {e}')
                delivered = False
    return delivered

def update_final_stats():
    send_stats_batch(clean_stats())

if __name__ == '__main__':
    update_final_stats()
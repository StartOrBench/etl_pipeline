import nflreadpy as nfl
import logging
import python.nfl_stats_clean
import python.db
import httpx
import os
from pipeline.service import service_token

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
final_stats_urls = ('/stats/weekly/final/batch',         # player week
                    '/stats/season/final/batch',         # player season
                    '/stats/weekly/team/final/batch',    # team week
                    '/stats/season/team/final/batch')    # team season
stats_tables = ('nfl_player_weekly_stats', 'nfl_player_seasonal_stats', 'nfl_team_weekly_stats', 'nfl_team_seasonal_stats')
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

def get_final_team_stats_week(season: int = SEASON):
    data = nfl.load_team_stats(season, summary_level='week')
    logger.info('Team weekly stats fetched.')
    return data
def get_final_team_stats_season(season: int = SEASON):
    data = nfl.load_team_stats(season, summary_level='reg+post')
    logger.info('Team season stats fetched.')
    return data

def clean_stats() -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """
    Clean the final stats data
    """
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            player_week_cols, player_season_cols, team_week_cols, team_season_cols = (
                table_columns(cur, table) for table in stats_tables)
            cur.execute('''select l.gsis_id, l.player_id
                           from nfl_player_id_link l
                                    join nfl_player_info i using (player_id)
                           where l.gsis_id is not null;''')
            ids = dict(cur.fetchall())
            cur.execute('''select team_key, team_id from nfl_team_info where team_key is not null;''')
            team_ids = dict(cur.fetchall())

    clean = python.nfl_stats_clean
    player_week = latest_week(clean.clean_nfl_player_weekly_stats(get_final_player_stats_week(), player_week_cols))
    player_season = clean.clean_nfl_player_season_stats(get_final_player_stats_season(), player_season_cols)
    team_week = latest_week(clean.clean_nfl_team_weekly_stats(get_final_team_stats_week(), team_week_cols))
    team_season = clean.clean_nfl_team_seasonal_stats(get_final_team_stats_season(), team_season_cols)

    player_week = link_player_ids(ids, player_week)
    player_season = link_player_ids(ids, player_season)
    team_week = link_team_ids(team_ids, team_week)
    team_season = link_team_ids(team_ids, team_season)

    return player_week, player_season, team_week, team_season

def backfill_team_stats(seasons: list[int], team_key: str = 'LAR') -> bool:
    """One-off: posts every week and season total of one team's nflverse team stats for the given seasons."""
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            team_week_cols, team_season_cols = (table_columns(cur, table) for table in stats_tables[2:])
            cur.execute('''select team_key, team_id from nfl_team_info where team_key is not null;''')
            team_ids = dict(cur.fetchall())

    team_id = str(team_ids[team_key])
    clean = python.nfl_stats_clean
    team_week, team_season = [], []
    for season in seasons:
        week_rows = link_team_ids(team_ids, clean.clean_nfl_team_weekly_stats(get_final_team_stats_week(season), team_week_cols))
        season_rows = link_team_ids(team_ids, clean.clean_nfl_team_seasonal_stats(get_final_team_stats_season(season), team_season_cols))
        team_week += [row for row in week_rows if row['team_id'] == team_id]
        team_season += [row for row in season_rows if row['team_id'] == team_id]
    logger.info(f'Backfilling {team_key}: {len(team_week)} weekly and {len(team_season)} season rows for {seasons}.')
    return send_stats_batch(([], [], team_week, team_season))

def latest_week(rows: list[dict]) -> list[dict]:
    """Keeps only the most recent week's rows; nflverse's weekly summary returns every week so far."""
    if not rows:
        return rows
    week = max(row['week'] for row in rows)
    return [row for row in rows if row['week'] == week]

def table_columns(cur, table: str) -> dict[str, str]:
    """Column name -> data type for a public table, in table order."""
    cur.execute('''select column_name, data_type from information_schema.columns
                   where table_schema = 'public' and table_name = %s order by ordinal_position;''', (table,))
    return dict(cur.fetchall())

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
        logger.warning(f'Dropped {len(rows) - len(linked)} stat rows with no gsis_id link.')
    return linked

def link_team_ids(ids: dict, rows: list[dict]) -> list[dict]:
    """
    Swaps nflverse's team abbreviation (e.g. 'KC') for our uuid team_id
    """
    linked, unknown = [], set()
    for row in rows:
        team_id = ids.get(row.get('team'))
        if team_id is None:
            unknown.add(str(row.get('team')))
            continue
        linked.append({'team_id': str(team_id), **{k: v for k, v in row.items() if k != 'team'}})
    if unknown:
        logger.info(f'Dropped {len(rows) - len(linked)} team stat rows with unknown abbreviations: {sorted(unknown)}.')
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
                                       timeout=30)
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
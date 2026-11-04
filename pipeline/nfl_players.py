import httpx
import logging
import nflreadpy as nfl
import os
import python.db
from pipeline.nfl_final_stats import SEASON
from pipeline.service import service_token
from python.nfl_stats_clean import TEAM_CODES

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
players_batch_url = '/players/batch'
logger = logging.getLogger(__name__)

NEW_PLAYER_SKIPPED_POSITIONS = ('OL', 'LS')
POSITION_CATEGORIES = {'QB': 'OFF', 'RB': 'OFF', 'WR': 'OFF', 'TE': 'OFF', 'OL': 'OFF',
                       'DB': 'DEF', 'DL': 'DEF', 'LB': 'DEF',
                       'K': 'ST', 'P': 'ST', 'LS': 'ST'}
ACTIVE_STATUSES = {'ACT': 'Active', 'INA': 'Active', 'DEV': 'Practice Squad', 'RES': 'Injured Reserve', 'PUP': 'PUP', 'EXE':'EXE'}

def load_known_ids() -> tuple[set, set]:
    """gsis ids that already have an nfl_player_info row, and the valid team keys."""
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            cur.execute('''select l.gsis_id
                           from nfl_player_id_link l
                                    join nfl_player_info i using (player_id)
                           where l.gsis_id is not null;''')
            known = {row[0] for row in cur.fetchall()}
            cur.execute('''select team_key from nfl_team_info where team_key is not null;''')
            return known, {row[0] for row in cur.fetchall()}

def to_int(value) -> int | None:
    """nflverse sends the external ids as strings."""
    return None if value is None else int(value)

def format_height(inches: int | None) -> str | None:
    """74 -> 6'2", the format nfl_player_info stores."""
    return None if inches is None else f'{inches // 12}\'{inches % 12}"'

def first_college(college: str | None) -> str | None:
    """'California; Butte College' -> 'California'"""
    return None if college is None else college.split(';')[0].strip()

def shape_player(row: dict, bio: dict, team_key: str | None) -> dict:
    """One roster row as the /players/batch payload. bio is the player's load_players row, for the draft columns."""
    active = row['status'] in ACTIVE_STATUSES
    return {'gsis_id': row['gsis_id'],
            'sleeper_id': to_int(row['sleeper_id']),
            'espn_id': to_int(row['espn_id']),
            'fantasy_data_id': to_int(row['fantasy_data_id']),
            'team_key': team_key,
            'number': row['jersey_number'],
            'first_name': row['football_name'] or row['first_name'],
            'last_name': row['last_name'],
            'full_name': row['full_name'],
            'position': row['position'],
            'pos_category': POSITION_CATEGORIES.get(row['position']),
            'active': active,
            'status': ACTIVE_STATUSES.get(row['status'], 'Inactive'),
            'height': format_height(row['height']),
            'weight': row['weight'],
            'birthdate': None if row['birth_date'] is None else str(row['birth_date']),
            'experience': row['years_exp'],
            'headshot_url': row['headshot_url'],
            'college': first_college(row['college']),
            'draft_yr': bio.get('draft_year'),
            'draft_rd': bio.get('draft_round'),
            'draft_pick': bio.get('draft_pick'),
            'draft_team': bio.get('draft_team')}

def build_player_rows(rosters: list[dict], bios: list[dict], known: set, team_keys: set) -> list[dict]:
    """
    Every player we already have, so team and status stay current, plus new players except OL and LS.
    Inactive players get no team: their roster team can be stale. An unknown team would fail the batch, so it's dropped.
    """
    bio_by_gsis = {bio['gsis_id']: bio for bio in bios if bio.get('gsis_id')}
    rows, unknown_teams = [], set()
    for row in rosters:
        gsis_id = row['gsis_id']
        if not gsis_id or (gsis_id not in known and row['position'] in NEW_PLAYER_SKIPPED_POSITIONS):
            continue
        team_key = TEAM_CODES.get(row['team'], row['team']) if row['status'] in ACTIVE_STATUSES else None
        if team_key is not None and team_key not in team_keys:
            unknown_teams.add(team_key)
            continue
        rows.append(shape_player(row, bio_by_gsis.get(gsis_id, {}), team_key))
    if unknown_teams:
        logger.warning(f'Dropped players with unknown teams: {sorted(unknown_teams)}.')
    return rows

def send_players(rows: list[dict]) -> bool:
    """Posts the rows as a bare list. An empty list is skipped (the API rejects []). Returns True if delivered."""
    if not rows:
        logger.info(f'No rows for {players_batch_url}; skipped.')
        return True
    try:
        with httpx.Client() as client:
            response = client.post(SOB_API_URL + players_batch_url,
                                   json=rows,
                                   headers={'Authorization': f'Bearer {service_token(client)}'},
                                   timeout=60)
            response.raise_for_status()
        logger.info(f'Sent {len(rows)} rows to {players_batch_url}.')
        return True
    except Exception as e:
        logger.error(f'Error sending {players_batch_url}: {e}')
        return False

def update_players() -> bool:
    known, team_keys = load_known_ids()
    return send_players(build_player_rows(nfl.load_rosters(SEASON).to_dicts(), nfl.load_players().to_dicts(), known, team_keys))

if __name__ == '__main__':
    update_players()

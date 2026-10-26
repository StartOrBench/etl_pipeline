import httpx
import logging
import os
import time
import python.db
from pipeline import nfl_scoreboard
from pipeline.nfl_scoreboard import MAX_RUNTIME, POLL_SECONDS, utcnow
from pipeline.service import service_token

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
boxscores_batch_url = '/stats/weekly/live/batch'
dst_batch_url = '/stats/weekly/defense/live/batch'
logger = logging.getLogger(__name__)
DST_COLUMNS = {'points_allowed': 'pts_allow', 'yards_allowed': 'yds_allow', 'sacks': 'sack', 'sack_yards': 'sack_yd',
               'qb_hits': 'qb_hit', 'interceptions': 'int', 'fumbles_forced': 'ff', 'fumble_recoveries': 'fum_rec',
               'def_tds': 'def_td', 'special_teams_tds': 'def_st_td', 'safeties': 'safe', 'blocked_kicks': 'blk_kick'}
DST_FLOATS = ('sacks',)


def fetch_nfl_boxscores():
    wk, season, s_type = get_week()
    r = httpx.get(f'https://api.sleeper.com/stats/nfl/{season}/{wk}?season_type={s_type}', timeout=10)
    r.raise_for_status()
    lines = r.json()
    return stat_line(lines, season, wk) + dst_line(lines, season, wk)


def get_week() -> (int, int, str):
    r = httpx.get('https://api.sleeper.app/v1/state/nfl')
    if r.status_code == 200:
        data = r.json()
        week = int(data['week'])
        season = int(data['season'])
        season_type = str(data['season_type'])
        return week, season, season_type
    else:
        logger.error(f"Error fetching current week from Sleeper: {r.status_code}")
        raise Exception


def stat_line(lines: list[dict], season: int, week: int) -> list[dict]:
    """
    Fetches, for when available:
    player_id, completions, attempts, passing yards, passing TDs, passing INTs,
    rush attempts, rushing yards, rushing TDs, receptions, targets, receiving yds,
    receiving TDs, fumbles lost, fg made, fg attempted, fg missed, PAT made, PAT attempted,
    and fantasy points PPR.

    Players who didn't play (no gp) are skipped. Sleeper omits zero stats, so a missing stat is 0.
    """
    stats = []
    for line in lines:
        if not is_player(line['player_id']) or not line['stats'].get('gp'):
            continue
        stats.append({
            'player_id': int(line['player_id']),
            'season': season,
            'week': week,
            'completions': int(line['stats']['pass_cmp']) if 'pass_cmp' in line['stats'] else 0,
            'attempts': int(line['stats']['pass_att']) if 'pass_att' in line['stats'] else 0,
            'passing_yards': int(line['stats']['pass_yd']) if 'pass_yd' in line['stats'] else 0,
            'passing_tds': int(line['stats']['pass_td']) if 'pass_td' in line['stats'] else 0,
            'passing_interceptions': int(line['stats']['pass_int']) if 'pass_int' in line['stats'] else 0,
            'carries': int(line['stats']['rush_att']) if 'rush_att' in line['stats'] else 0,
            'rushing_yards': int(line['stats']['rush_yd']) if 'rush_yd' in line['stats'] else 0,
            'rushing_tds': int(line['stats']['rush_td']) if 'rush_td' in line['stats'] else 0,
            'receptions': int(line['stats']['rec']) if 'rec' in line['stats'] else 0,
            'targets': int(line['stats']['rec_tgt']) if 'rec_tgt' in line['stats'] else 0,
            'receiving_yards': int(line['stats']['rec_yd']) if 'rec_yd' in line['stats'] else 0,
            'receiving_tds': int(line['stats']['rec_td']) if 'rec_td' in line['stats'] else 0,
            'fumbles_lost_total': int(line['stats']['fum_lost']) if 'fum_lost' in line['stats'] else 0,
            'fg_made': int(line['stats']['fgm']) if 'fgm' in line['stats'] else 0,
            'fg_att': int(line['stats']['fga']) if 'fga' in line['stats'] else 0,
            'fg_missed': int(line['stats']['fgmiss']) if 'fgmiss' in line['stats'] else 0,
            'pat_made': int(line['stats']['xpm']) if 'xpm' in line['stats'] else 0,
            'pat_att': int(line['stats']['xpa']) if 'xpa' in line['stats'] else 0,
            'fantasy_points_ppr': float(line['stats']['pts_ppr']) if 'pts_ppr' in line['stats'] else 0,
        })
    return stats

def dst_line(lines: list[dict], season: int, week: int) -> list[dict]:
    """D/ST rows (position DEF, not TEAM) for teams that played, keyed by team until link_def_ids. Missing stats are 0."""
    rows = []
    for line in lines:
        stats = line.get('stats') or {}
        if (line.get('player') or {}).get('position') != 'DEF' or not stats.get('gp'):
            continue
        rows.append({
            'team': line['player_id'],
            'season': season,
            'week': week,
            'opponent_team': line.get('opponent'),
            **{col: (float if col in DST_FLOATS else int)(stats.get(key, 0)) for col, key in DST_COLUMNS.items()},
            'fantasy_points_ppr': float(stats.get('pts_ppr', 0)),
        })
    return rows

def is_player(str) -> bool:
    try:
        int(str)
        return True
    except ValueError:
        return False

def fetch_boxscores_diff(old_rows: list[dict], new_rows: list[dict]) -> list[dict]:
    """
    Stat lines that are new or changed since the last poll. Rows are flat, so a player's line changed if its dict
    isn't equal to the old one.
    """
    old = {row_key(row): row for row in old_rows}
    changed = [row for row in new_rows if old.get(row_key(row)) != row]
    logger.info(f'Found {len(changed)} stat lines needing update')
    return changed

def row_key(row: dict):
    """Sleeper player id for player lines, team abbreviation for D/ST lines (before linking)."""
    return row['player_id'] if 'player_id' in row else row['team']

def load_player_ids() -> dict:
    """
    Maps Sleeper's numeric player ids to our player ids (uuid) through nfl_player_id_link. Only players that also
    have an nfl_player_info row: nfl_player_weekly_stats references it, and one missing player fails the whole batch.
    """
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            cur.execute('select l.sleeper_id, l.player_id from nfl_player_id_link l '
                        'join nfl_player_info i using (player_id) where l.sleeper_id is not null;')
            return dict(cur.fetchall())

def load_def_ids() -> dict:
    """Maps team abbreviations (Sleeper's D/ST ids) to nfl_defenses.def_id (uuid)."""
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            cur.execute('select team_abbr, def_id from nfl_defenses;')
            return dict(cur.fetchall())

def link_player_ids(ids: dict, rows: list[dict]) -> list[dict]:
    """
    Swaps Sleeper's player_id for our uuid player_id.
    Rows for players missing from nfl_player_id_link are dropped.
    """
    linked = []
    for row in rows:
        player_id = ids.get(row['player_id'])
        if player_id is None:
            continue
        linked.append({**row, 'player_id': str(player_id)})
    if len(linked) < len(rows):
        logger.info(f'Dropped {len(rows) - len(linked)} stat lines with no sleeper_id link or player info.')
    return linked

def link_def_ids(ids: dict, rows: list[dict]) -> list[dict]:
    """Swaps a D/ST row's team abbreviation for our def_id; unknown abbreviations are dropped."""
    linked, unknown = [], set()
    for row in rows:
        def_id = ids.get(row['team'])
        if def_id is None:
            unknown.add(str(row['team']))
            continue
        linked.append({'def_id': str(def_id), **{k: v for k, v in row.items() if k != 'team'}})
    if unknown:
        logger.info(f'Dropped {len(rows) - len(linked)} D/ST lines with unknown abbreviations: {sorted(unknown)}.')
    return linked

def link_rows(ids: dict, def_ids: dict, rows: list[dict]) -> list[dict]:
    """Links player lines to player_id and D/ST lines to def_id."""
    return (link_player_ids(ids, [row for row in rows if 'player_id' in row]) +
            link_def_ids(def_ids, [row for row in rows if 'player_id' not in row]))

def send_boxscores_batch(rows: list[dict]) -> bool:
    """
    POSTs the changed player lines and D/ST lines, each to its own route. A failed post doesn't stop the other.
    :return: True if every non-empty batch was delivered or there was nothing to send
    """
    if not rows:
        logger.info('No stat line changes to send.')
        return True

    delivered = True
    batches = ((boxscores_batch_url, [row for row in rows if 'player_id' in row]),
               (dst_batch_url, [row for row in rows if 'def_id' in row]))
    with httpx.Client() as client:
        for url, batch in batches:
            if not batch:
                continue
            try:
                response = client.post(SOB_API_URL + url,
                                       json=batch,
                                       headers={'Authorization': f'Bearer {service_token(client)}'},
                                       timeout=10)
                response.raise_for_status()
                logger.info(f'Sent {len(batch)} rows to {url}.')
            except httpx.HTTPStatusError as e:
                logger.error(f'Error sending {url}: {e} Response body: {e.response.text[:1000]}')
                delivered = False
            except Exception as e:
                logger.error(f'Error sending {url}: {e}')
                delivered = False
    return delivered

def update_nfl_boxscores(fetch=fetch_nfl_boxscores, fetch_sb=nfl_scoreboard.fetch_scoreboard,
                         send=send_boxscores_batch, sleep=time.sleep, now=utcnow, ids=None, def_ids=None):
    """
    Polls Sleeper's stats every POLL_SECONDS and sends the stat lines that changed, until the ESPN scoreboard has
    nothing live or about to kick off. The first poll sends every line to seed the table. The baseline only
    advances once a send succeeds, so a failed send is still in the next diff and gets retried.
    """
    ids = load_player_ids() if ids is None else ids
    def_ids = load_def_ids() if def_ids is None else def_ids
    started = now()
    old_rows = None
    while now() - started < MAX_RUNTIME:
        try:
            rows = fetch()
        except Exception as e:
            logger.warning(f'Error fetching Sleeper stats, retrying: {e}')
            sleep(POLL_SECONDS)
            continue

        data = rows if old_rows is None else fetch_boxscores_diff(old_rows, rows)
        if not data or send(link_rows(ids, def_ids, data)):
            old_rows = rows

        # only once this poll was delivered, so a player's final line goes out before we exit
        if old_rows is rows:
            try:
                if not nfl_scoreboard.should_keep_polling(fetch_sb(), now()):
                    logger.info('No live or upcoming games; stopping.')
                    return
            except Exception as e:
                logger.warning(f'Error fetching scoreboard, still polling: {e}')
        sleep(POLL_SECONDS)
    logger.warning(f'Stopped after hitting MAX_RUNTIME ({MAX_RUNTIME}).')

if __name__ == '__main__':
    update_nfl_boxscores()

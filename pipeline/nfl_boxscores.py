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
logger = logging.getLogger(__name__)


def fetch_nfl_boxscores():
    wk, season, s_type = get_week()
    r = httpx.get(f'https://api.sleeper.com/stats/nfl/{season}/{wk}?season_type={s_type}', timeout=10)
    r.raise_for_status()
    return stat_line(r.json(), season, wk)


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
    old = {row['player_id']: row for row in old_rows}
    changed = [row for row in new_rows if old.get(row['player_id']) != row]
    logger.info(f'Found {len(changed)} stat lines needing update')
    return changed

def load_player_ids() -> dict:
    """Maps Sleeper's numeric player ids to our player ids (uuid) through nfl_player_id_link."""
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            cur.execute('select sleeper_id, player_id from nfl_player_id_link where sleeper_id is not null;')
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
        logger.info(f'Dropped {len(rows) - len(linked)} stat lines with no sleeper_id link.')
    return linked

def send_boxscores_batch(rows: list[dict]) -> bool:
    """
    POSTs the changed stat lines, one row per player. The receiver upserts on player_id.
    :return: True if the batch was delivered or there was nothing to send
    """
    if not rows:
        logger.info('No stat line changes to send.')
        return True

    try:
        with httpx.Client() as client:
            response = client.post(SOB_API_URL + boxscores_batch_url,
                                   json=rows,
                                   headers={'Authorization': f'Bearer {service_token(client)}'},
                                   timeout=10)
            response.raise_for_status()
        logger.info(f'Sent {len(rows)} stat lines.')
        return True
    except Exception as e:
        logger.error(f'Error sending stat lines batch: {e}')
        return False

def update_nfl_boxscores(fetch=fetch_nfl_boxscores, fetch_sb=nfl_scoreboard.fetch_scoreboard,
                         send=send_boxscores_batch, sleep=time.sleep, now=utcnow, ids=None):
    """
    Polls Sleeper's stats every POLL_SECONDS and sends the stat lines that changed, until the ESPN scoreboard has
    nothing live or about to kick off. The first poll sends every line to seed the table. The baseline only
    advances once a send succeeds, so a failed send is still in the next diff and gets retried.
    """
    ids = load_player_ids() if ids is None else ids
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
        if not data or send(link_player_ids(ids, data)):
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

import logging
import os
import httpx
from pipeline.service import service_token
from python.espn_fetch_clean import get_injuries
import python.db

logger = logging.getLogger(__name__)

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
injuries_batch_url = '/injuries/batch'

def update_injuries():
    """
    Sends ESPN's current injury report to the API. Runs Tuesday-Saturday at 5 PM ET and 75 minutes before each kickoff window.

    Each row carries injury id, player id, status, and information about their injury, if applicable.

    Update tables:
    nfl_player_injuries
    """
    injuries = get_injuries()
    return send_injuries_batch(resolve_injuries(injuries))

def send_injuries_batch(injuries: list[dict]) -> bool:
    """
    POSTs all player injuries in one batch request, one row per injury.
    :param injuries: list of injuries
    :return: True if all injuries were sent, False otherwise
    """
    if not injuries:
        logger.info('No injuries found')
        return True

    try:
        with httpx.Client() as client:
            response = client.post(SOB_API_URL + injuries_batch_url,
                                   json = injuries,
                                   headers={'Authorization': f'Bearer {service_token(client)}'},
                                   timeout=10)
            response.raise_for_status()
        logger.info(f'Sent {len(injuries)} injury rows')
        return True
    except Exception as e:
        logger.error(f'Failed to send injuries batch: {e}')
        return False

def resolve_injuries(injuries: list[dict]) -> list[dict]:
    """
    Replace ESPN IDs with our UUIDS.
    :param injuries: list of injuries
    :return: list of injuries with SOB UUIDs
    """
    espn_ids = [r['player_id'] for r in injuries]
    with python.db.connect() as conn, conn.cursor() as cur:
        cur.execute("""
                    SELECT l.espn_id, l.player_id
                    FROM nfl_player_id_link l
                             INNER JOIN nfl_player_info p ON l.player_id = p.player_id
                    WHERE l.espn_id = ANY (%s)
                    """, (sorted(set(espn_ids)),))
        join = {espn_id: str(pid) for espn_id, pid in cur.fetchall()}
    return [{**i, 'player_id': join[i['player_id']]}
                for i in injuries if i['player_id'] in join]

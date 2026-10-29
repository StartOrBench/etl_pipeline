import logging
import python.sleeper_fetch
import python.sleeper_clean
import python.espn_fetch_clean
import python.db
import httpx
import os
from pipeline.service import service_token

logger = logging.getLogger(__name__)

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
standings_batch_url = "/fantasy/teams/standings/batch"
rosters_batch_url = "/fantasy/rosters/batch"

# Candidate leagues for the provider sync: imported Sleeper/ESPN leagues that have teams. An allowlist, not an
# exclusion: native leagues are stored with provider 'SOB' and must never be picked up here.
PROVIDER_LEAGUES_SQL = """select distinct fantasy_leagues.league_id as league_id, external_id, provider
                          from fantasy_leagues
                                   join fantasy_team_info on fantasy_leagues.league_id = fantasy_team_info.league_id
                          where lower(provider) in ('sleeper', 'espn')"""


def provider_leagues(cur) -> tuple[list, list]:
    """
    :return: (sleeper_leagues, espn_leagues), each a list of (league_id, external_id, provider) rows
    """
    cur.execute(PROVIDER_LEAGUES_SQL)
    leagues = cur.fetchall()
    sleeper_leagues = [p for p in leagues if p[2].lower() == 'sleeper']
    espn_leagues = [p for p in leagues if p[2].lower() == 'espn']
    return sleeper_leagues, espn_leagues


def update_league_standings():
    """
    Runs Tuesday mornings at 8:00 AM EST. Updates data for fantasy league standings + other relevant information
    for all 3rd party leagues we track.

    Every row carries its league's current week as the provider reports it, and the API sets
    fantasy_leagues.current_week from that.

    Updated tables:
    - fantasy_team_info
    - fantasy_leagues (current_week)
    """
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            sleeper_leagues, espn_leagues = provider_leagues(cur)

    sleeper_teams = []
    #Sleeper
    with httpx.Client() as client:
        for league_id, external_id, _ in sleeper_leagues:
            try:
                rosters, users = python.sleeper_fetch.get_league(client, external_id)
                week = python.sleeper_fetch.get_league_week(client, external_id)
            except Exception as e:
                logger.error(f'Error in fetching sleeper league {external_id}: {e}')
                continue
            _, team_info = python.sleeper_clean.clean_sleeper_league(rosters, users)
            sleeper_teams.extend({'league_id': league_id, **team, 'current_week': week} for team in team_rows(team_info))
    logger.info(f'Cleaned standings for {len(sleeper_teams)} Sleeper teams.')

    #ESPN
    espn_teams = []
    for league_id, external_id, _ in espn_leagues:
        league_info, team_info, _ = python.espn_fetch_clean.clean_espn_league(external_id, None, None)
        week = league_info[0]['current_week'] if league_info else None
        espn_teams.extend({'league_id': league_id, **espn_team_row(team), 'current_week': week} for team in team_info)
    logger.info(f'Cleaned standings for {len(espn_teams)} ESPN teams.')

    send_standings_batch(sleeper_teams + espn_teams)

def update_rosters():
    """
    Runs every day at 8:00 AM EST. Updates data for fantasy rosters and starters.

    Updated tables:
    - fantasy_rosters
    """
    sleeper_rosters = []
    espn_rosters = []
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            sleeper_leagues, espn_leagues = provider_leagues(cur)

            # Sleeper
            with httpx.Client() as client:
                for league_id, external_id, _ in sleeper_leagues:
                    try:
                        rosters, users = python.sleeper_fetch.get_league(client, external_id)
                    except Exception as e:
                        logger.error(f'Error in fetching sleeper league {external_id}: {e}')
                        continue
                    roster, _ = python.sleeper_clean.clean_sleeper_league(rosters, users)
                    rows = python.sleeper_clean.resolve_sleeper_players(cur, roster)
                    warn_if_empty(rows, 'Sleeper', external_id)
                    sleeper_rosters.extend(roster_rows(roster_ids(cur, league_id), rows))
            logger.info(f'Cleaned rosters for {len(sleeper_rosters)} entries.')

            # ESPN -- espn_api does its own fetching
            for league_id, external_id, _ in espn_leagues:
                _, _, roster = python.espn_fetch_clean.clean_espn_league(external_id, None, None)
                rows = python.espn_fetch_clean.resolve_espn_players(cur, roster)
                warn_if_empty(rows, 'ESPN', external_id)
                espn_rosters.extend(roster_rows(roster_ids(cur, league_id), rows))
            logger.info(f'Cleaned rosters for {len(espn_rosters)} entries.')

    send_rosters_batch(sleeper_rosters + espn_rosters)

def warn_if_empty(rows: list[dict], provider: str, external_id) -> None:
    # teams missing from the batch aren't cleared, so an empty league keeps its old rosters
    if not rows:
        logger.warning(f'No roster rows for {provider} league {external_id}; its rosters are left unchanged.')

def send_rosters_batch(rosters: list[dict]) -> bool:
    """
    POSTs every player on every team's roster in one request, one row per player. The receiver replaces each
    roster_id it sees, so teams absent from the batch keep their old rosters.
    :return: True if the batch was delivered or there was nothing to send
    """
    if not rosters:
        logger.info('No roster changes to send.')
        return True

    try:
        with httpx.Client() as client:
            response = client.post(SOB_API_URL + rosters_batch_url,
                                   json=rosters,
                                   headers={'Authorization': f'Bearer {service_token(client)}'},
                                   timeout=10)
            response.raise_for_status()
        logger.info(f'Sent {len(rosters)} roster rows.')
        return True
    except Exception as e:
        logger.error(f'Error sending rosters batch: {e}')
        return False

def send_standings_batch(teams: list[dict]) -> bool:
    """
    POSTs every team's standings in one request. The receiver upserts on (league_id, provider_team_id),
    so re-sending the same batch is harmless.
    :return: True if the batch was delivered or there was nothing to send
    """
    if not teams:
        logger.info('No standings to send.')
        return True

    try:
        with httpx.Client() as client:
            response = client.post(SOB_API_URL + standings_batch_url,
                                   json=teams,
                                   headers={'Authorization': f'Bearer {service_token(client)}'},
                                   timeout=10)
            response.raise_for_status()
        logger.info(f'Sent standings for {len(teams)} teams.')
        return True
    except Exception as e:
        logger.error(f'Error sending standings batch: {e}')
        return False

def team_rows(team_info: list[dict]) -> list[dict]:
    """
    Renames cleaned Sleeper team info to fantasy_team_info's columns. Teams with no owner have no
    team_name/owner_name, which are NOT NULL, so they are skipped rather than failing the whole batch.
    """
    rows = []
    for row in team_info:
        if row['team_name'] is None or row['display_name'] is None:
            logger.warning(f'Skipping Sleeper team {row["provider_team_id"]}: no owner.')
            continue
        rows.append({
            'provider_team_id': row['provider_team_id'],
            'provider_user_id': row['provider_user_id'],
            'team_name': row['team_name'],
            'owner_name': row['display_name'],
            'wins': row['wins'],
            'losses': row['losses'],
            'tot_points': row['fpts'],
        })
    return rows

def espn_team_row(row: dict) -> dict:
    """Cleaned ESPN team info already uses fantasy_team_info's column names; drops external_id to match team_rows."""
    return {key: row[key] for key in ('provider_team_id', 'provider_user_id', 'team_name', 'owner_name',
                                      'wins', 'losses', 'tot_points')}

def roster_ids(cur, league_id) -> dict:
    """Maps the provider's team ids to our roster_id (= fantasy_team_info.user_team_id) for one league."""
    cur.execute('select provider_team_id, user_team_id from fantasy_team_info where league_id = %s', (league_id,))
    return dict(cur.fetchall())

def roster_rows(ids: dict, rows: list[dict]) -> list[dict]:
    """
    Resolved roster rows shaped like insert_roster_player. Teams not in fantasy_team_info are skipped, since
    there's no roster_id to write them under. UUIDs go out as strings; httpx can't serialize uuid.UUID.
    """
    out = []
    unknown = set()
    for row in rows:
        roster_id = ids.get(row['provider_team_id'])
        if roster_id is None:
            unknown.add(row['provider_team_id'])
            continue
        out.append({
            'roster_id': str(roster_id),
            'player_id': str(row['player_id']) if row['player_id'] else None,
            'def_id': str(row['def_id']) if row['def_id'] else None,
            'is_starter': row['is_starter'],
        })
    for provider_team_id in sorted(unknown):
        logger.warning(f'Skipping roster for provider team {provider_team_id}: not in fantasy_team_info.')
    return out

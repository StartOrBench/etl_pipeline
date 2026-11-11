import httpx
from espn_api.football import League
from espn_api.football.constant import PRO_TEAM_MAP
import json
import pandas as pd
import logging
from python import db
from python.sleeper_clean import to_records
import re

logger = logging.getLogger(__name__)

# espn abbreviations that disagree with nfl_team_info.team_key
ESPN_TEAM_KEY_OVERRIDES = {'WSH': 'WAS'}

INJURY_URL = 'https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries'

def espn_credentials(cur, leagueid) -> tuple[str, str] | None:
    """swid/espn_s2 of any SOB user linked to the league. Any member's cookies can read the whole league."""
    query = '''
            select espn_swid, espn_s2
            from users
                     join fantasy_team_info on users.user_id = fantasy_team_info.user_id
                     join fantasy_leagues on fantasy_team_info.league_id = fantasy_leagues.league_id
            where external_id = %s
              and espn_swid is not null
              and espn_s2 is not null
            limit 1
            '''
    cur.execute(query, (leagueid,))
    return cur.fetchone()

def get_schedule(leagueid, swid, espn_s2, year=2026) -> list[dict]:
    """
    ESPN's whole-season schedule in one request (the mMatchupScore view; espn_api's scoreboard() re-fetches it per
    week). Each entry: matchupPeriodId, home/away {teamId, totalPoints} (away absent on a bye), winner
    (HOME/AWAY/TIE/UNDECIDED), playoffTierType (NONE in the regular season).
    """
    fleague = League(league_id=leagueid, year=year, swid=swid, espn_s2=espn_s2, fetch_league=False)
    return fleague.espn_request.league_get(params={'view': 'mMatchupScore'}).get('schedule') or []

def get_week_schedule(leagueid, swid, espn_s2, week, year=2026) -> list[dict]:
    """
    One week's schedule entries with live points: the mScoreboard view adds totalPointsLive to each side while its
    games are on (the box score request espn_api makes, without its per-player parts).
    """
    fleague = League(league_id=leagueid, year=year, swid=swid, espn_s2=espn_s2, fetch_league=False)
    params = {'view': ['mMatchupScore', 'mScoreboard'], 'scoringPeriodId': week}
    headers = {'x-fantasy-filter': json.dumps({'schedule': {'filterMatchupPeriodIds': {'value': [week]}}})}
    return fleague.espn_request.league_get(params=params, headers=headers).get('schedule') or []

def clean_espn_league(leagueid, swid, espn_s2, year=2026) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Fetches an ESPN league and cleans it. The live pipeline passes None for swid/espn_s2 and they are
    looked up from the league's linked users.
    :return: (league info rows, team info rows, roster rows)
    """
    try:
        if not swid or not espn_s2:
            conn = db.connect()
            with conn:
                with conn.cursor() as cur:
                    credentials = espn_credentials(cur, leagueid)
            if not credentials:
                logger.error(f'No found ESPN credentials for ESPN league {leagueid}.')
                return [], [], []
            swid, espn_s2 = credentials

        fleague = League(league_id=leagueid,
                         year=year,
                         swid=swid,
                         espn_s2=espn_s2,
                         fetch_league=True)

        leagueinfo_df = pd.DataFrame([{
            'external_id': leagueid,
            'provider': 'espn',
            'commissioner_id': pd.NA,
            'season': year,
            'league_name': fleague.settings.name,
            # Reached with swid/espn_s2 cookies, so the league is private by definition.
            'visibility': 'PRIVATE',
            'join_policy': 'COMMISSIONER_INVITE',
            'roster_size': sum(fleague.settings.position_slot_counts.values()),
            'num_teams': len(fleague.teams),
            'current_week': fleague.current_week,
            'league_rules': json.dumps(getattr(fleague.settings, 'scoring_format', None) or {}),
            'draft_id': 0,
        }])

        teams = []
        for team in fleague.teams:
            # owner_name is not null in fantasy_team_info, so an ownerless team can't be sent
            if not team.owners:
                logger.warning(f'Skipping ESPN team {team.team_id} in league {leagueid}: no owner.')
                continue
            owners = team.owners
            teams.append({
                'external_id': leagueid,
                'provider_team_id': team.team_id,
                'provider_user_id': str(owners[0].get('id')).strip('{}').upper(),
                'tot_points': team.points_for,
                'wins': team.wins,
                'losses': team.losses,
                'team_name': team.team_name,
                'owner_name': owners[0].get('displayName')
            })

        teaminfo_df = pd.DataFrame(teams, columns=['external_id', 'provider_team_id', 'provider_user_id', 'tot_points', 'wins', 'losses',
                                                   'team_name', 'owner_name'])
        rosters = []
        for team in fleague.teams:
            team_id = team.team_id
            for player in team.roster:
                rosters.append({'provider_team_id': team_id, 'player_id': espn_player_key(player),
                                'is_starter': player.lineupSlot not in ('BE', 'IR')})
        roster_df = pd.DataFrame(rosters, columns=['provider_team_id', 'player_id', 'is_starter'])

    except Exception as e:
        logger.error(f'Error building espn_league dataframe: {e}. Returning no rows. '
                     f'Check league id {leagueid} and credentials.')
        return [], [], []

    return to_records(leagueinfo_df), to_records(teaminfo_df), to_records(roster_df)

def resolve_espn_players(cur, roster_rows: list[dict]) -> list[dict]:
    """
    Maps cleaned ESPN roster rows onto our ids: numeric ESPN player ids through nfl_player_id_link,
    team abbreviations (ESPN's d/st, already normalized by espn_player_key) through nfl_defenses. Rows that
    match neither (players we don't track) are dropped.
    :return: rows of provider_team_id, player_id, def_id, is_starter
    """
    espn_ids = sorted({int(row['player_id']) for row in roster_rows if str(row['player_id']).isdigit()})
    cur.execute("""
        SELECT l.espn_id, l.player_id FROM nfl_player_id_link l
        INNER JOIN nfl_player_info p ON l.player_id = p.player_id
        WHERE l.espn_id = ANY(%s)
    """, (espn_ids,))
    players = dict(cur.fetchall())

    cur.execute('SELECT team_abbr, def_id FROM nfl_defenses')
    defenses = dict(cur.fetchall())

    resolved = []
    for row in roster_rows:
        espn_id = str(row['player_id'])
        if espn_id.isdigit():
            player_id, def_id = players.get(int(espn_id)), None
        else:
            player_id, def_id = None, defenses.get(espn_id)
        if player_id is None and def_id is None:
            continue
        resolved.append({
            'provider_team_id': row['provider_team_id'],
            'player_id': player_id,
            'def_id': def_id,
            'is_starter': row['is_starter'],
        })
    return resolved

def espn_player_key(player):
    # espn gives d/st a negative synthetic id, so write the team abbreviation into player_id instead.
    # this matches the sleeper roster csv, letting the seeder split players from defenses the same way.
    if player.playerId < 0:
        abbr = PRO_TEAM_MAP.get(-player.playerId - 16000)
        return ESPN_TEAM_KEY_OVERRIDES.get(abbr, abbr)
    return player.playerId

def get_injuries() -> list[dict]:
    injuries = []
    r = httpx.get(INJURY_URL)
    if r.status_code == 200:
        data = r.json()['injuries']
        for team in data:
            for i in team['injuries']:
                injuries.append({
                    'injury_id': i['id'],
                    'espn_player_id': get_id_from_link(i['athlete']['links'][0]['href']),
                    'status': i['status'],
                    'shortNews': i['shortComment'],
                    'longNews': i['longComment'],
                    'source': i['athlete']['notes']['items'][0]['source']
                })
        return injuries
    else:
        logger.error(f"Error getting injuries: {r.status_code}")
        raise Exception

def get_id_from_link(link: str) -> int:
    """
    Helper method for get_injuries. Given href link from player, grab ID from URL
    """
    return int(re.findall(r"\d+", link)[0])

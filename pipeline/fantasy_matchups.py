"""
Imported (Sleeper/ESPN) leagues' schedules. Runs daily after rosters: preloads every regular-season week's pairings
(POST /fantasy/schedule/batch, which also picks up a commissioner's edits) and sends the final points and result of
every finished week that isn't stored yet (PUT /fantasy/schedule/matchups/batch). Playoff weeks aren't loaded.

Games are dicts: week, home, away (None on a bye), home_points, away_points, final. Teams are our user_team_ids.
"""
import logging
import os
from decimal import Decimal

import httpx

import python.db
import python.espn_fetch_clean
import python.sleeper_fetch
from pipeline import thirdpartyfantasy
from pipeline.service import service_token

logger = logging.getLogger(__name__)

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
pairings_batch_url = '/fantasy/schedule/batch'
matchups_batch_url = '/fantasy/schedule/matchups/batch'
ESPN_WINNERS = {'HOME': 'H', 'AWAY': 'A', 'TIE': 'T'}

STORED_MATCHUPS_SQL = """select s.league_id, s.week, m.home, m.matchup_id, m.home_points, m.away_points, m.result
                         from schedule_matchups m join fantasy_league_schedule s using (schedule_id)
                         where s.league_id = any(%s) and s.season = %s"""


def result(home_points: float, away_points: float | None) -> str | None:
    """H, A or T for a finished game; None for a bye, which has no result."""
    if away_points is None:
        return None
    if home_points == away_points:
        return 'T'
    return 'H' if home_points > away_points else 'A'

def sleeper_games(rows: list[dict], week: int, team_ids: dict, final: bool) -> list[dict]:
    """
    One week of Sleeper matchup rows as games. Sleeper pairs two rosters under one matchup_id and has no home side,
    so the lower roster_id is home; a roster alone under its matchup_id has a bye, and a null matchup_id means no
    game. Rosters missing from team_ids (roster_id -> user_team_id) are skipped.
    """
    by_matchup = {}
    for row in rows:
        if row.get('matchup_id') is None or row.get('roster_id') not in team_ids:
            continue
        by_matchup.setdefault(row['matchup_id'], []).append(row)

    games = []
    for matchup_id in sorted(by_matchup):
        sides = sorted(by_matchup[matchup_id], key=lambda r: r['roster_id'])
        home, away = sides[0], sides[1] if len(sides) > 1 else None
        games.append({
            'week': week,
            'home': team_ids[home['roster_id']],
            'away': team_ids[away['roster_id']] if away else None,
            'home_points': float(home.get('points') or 0),
            'away_points': float(away.get('points') or 0) if away else None,
            'final': final,
        })
    return games

def espn_games(schedule: list[dict], team_ids: dict) -> list[dict]:
    """
    Regular-season entries of ESPN's schedule as games; ESPN marks home and away and says when a game is decided
    (winner isn't UNDECIDED). Teams missing from team_ids (ESPN teamId -> user_team_id) are skipped.
    """
    games = []
    for entry in schedule:
        if entry.get('playoffTierType', 'NONE') != 'NONE':
            continue
        home, away = entry.get('home') or {}, entry.get('away')
        if home.get('teamId') not in team_ids or (away and away.get('teamId') not in team_ids):
            continue
        games.append({
            'week': entry['matchupPeriodId'],
            'home': team_ids[home['teamId']],
            'away': team_ids[away['teamId']] if away else None,
            'home_points': float(home.get('totalPoints') or 0),
            'away_points': float(away.get('totalPoints') or 0) if away else None,
            'final': entry.get('winner', 'UNDECIDED') in ESPN_WINNERS,
        })
    return games

def fetch_sleeper(client: httpx.Client, external_id, team_ids: dict) -> list[dict]:
    """Every regular-season week, start_week up to the week before playoffs; weeks up to last_scored_leg are final."""
    settings = python.sleeper_fetch.get_league_settings(client, external_id)
    first = settings.get('start_week') or 1
    last = (settings.get('playoff_week_start') or 19) - 1
    scored = settings.get('last_scored_leg') or 0
    games = []
    for week in range(first, last + 1):
        rows = python.sleeper_fetch.get_matchups(client, external_id, week)
        games += sleeper_games(rows, week, team_ids, final=week <= scored)
    return games

def pairing_rows(league_id: int, season: int, games: list[dict]) -> list[dict]:
    """Games as POST /fantasy/schedule/batch rows. UUIDs go out as strings; httpx can't serialize uuid.UUID."""
    return [{'league_id': league_id, 'season': season, 'week': g['week'], 'home': str(g['home']),
             'away': str(g['away']) if g['away'] else None} for g in games]

def final_updates(league_id: int, games: list[dict], stored: dict) -> list[dict]:
    """
    PUT rows for the finished games whose points or result differ from what's stored. stored maps
    (league_id, week, home) -> (matchup_id, home_points, away_points, result); a game not in it is skipped.
    """
    updates = []
    for g in games:
        match = stored.get((league_id, g['week'], g['home']))
        if not g['final'] or match is None:
            continue
        matchup_id, home_points, away_points, stored_result = match
        new_result = result(g['home_points'], g['away_points']) or stored_result
        if (same_points(home_points, g['home_points']) and same_points(away_points, g['away_points'])
                and stored_result == new_result):
            continue
        updates.append({'matchup_id': matchup_id, 'home_points': g['home_points'],
                        'away_points': g['away_points'], 'result': new_result})
    return updates

def same_points(stored: Decimal | None, points: float | None) -> bool:
    if stored is None or points is None:
        return stored is None and points is None
    return round(float(stored), 2) == round(points, 2)

def load_stored(cur, league_ids: list[int], season: int) -> dict:
    """(league_id, week, home) -> (matchup_id, home_points, away_points, result) for the leagues' stored games."""
    cur.execute(STORED_MATCHUPS_SQL, (league_ids, season))
    return {(league_id, week, home): rest for league_id, week, home, *rest in cur.fetchall()}

def send_batch(client: httpx.Client, method: str, url: str, rows: list[dict]) -> bool:
    """Sends one batch; an empty one is skipped (the API rejects []). Returns True if delivered or empty."""
    if not rows:
        logger.info(f'No rows for {url}; skipped.')
        return True
    try:
        response = client.request(method, SOB_API_URL + url, json=rows,
                                  headers={'Authorization': f'Bearer {service_token(client)}'}, timeout=30)
        response.raise_for_status()
        logger.info(f'Sent {len(rows)} rows to {url}; API answered {response.text}.')
        return True
    except Exception as e:
        logger.error(f'Error sending {url}: {e}')
        return False

def update_matchups():
    """
    Daily: for every imported league, fetches the season's pairings and points, stores the pairings, then sends the
    final points and results not stored yet. One league failing to fetch doesn't stop the rest.
    """
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            sleeper_leagues, espn_leagues = thirdpartyfantasy.provider_leagues(cur)
            leagues = sleeper_leagues + espn_leagues
            if not leagues:
                logger.info('No imported leagues.')
                return
            cur.execute('select league_id, season from fantasy_leagues where league_id = any(%s)',
                        ([league_id for league_id, *_ in leagues],))
            seasons = dict(cur.fetchall())
            team_ids = {league_id: thirdpartyfantasy.roster_ids(cur, league_id) for league_id, *_ in leagues}
            cookies = {league_id: python.espn_fetch_clean.espn_credentials(cur, external_id)
                       for league_id, external_id, _ in espn_leagues}

    games = {}
    with httpx.Client() as client:
        for league_id, external_id, _ in sleeper_leagues:
            try:
                games[league_id] = fetch_sleeper(client, external_id, team_ids[league_id])
            except Exception as e:
                logger.error(f'Error fetching Sleeper league {external_id} matchups: {e}')
    for league_id, external_id, _ in espn_leagues:
        if not cookies[league_id]:
            logger.error(f'No ESPN credentials for ESPN league {external_id}; skipped.')
            continue
        try:
            schedule = python.espn_fetch_clean.get_schedule(external_id, *cookies[league_id], year=seasons[league_id])
            games[league_id] = espn_games(schedule, team_ids[league_id])
        except Exception as e:
            logger.error(f'Error fetching ESPN league {external_id} schedule: {e}')
    logger.info(f'Fetched {sum(len(g) for g in games.values())} games for {len(games)} leagues.')

    with httpx.Client() as client:
        # one league per post, so one league's bad pairing can't keep the others' out
        loaded = [league_id for league_id, gs in games.items()
                  if send_batch(client, 'POST', pairings_batch_url, pairing_rows(league_id, seasons[league_id], gs))]

        updates = []
        with python.db.connect() as conn, conn.cursor() as cur:
            for season in set(seasons[league_id] for league_id in loaded):
                league_ids = [league_id for league_id in loaded if seasons[league_id] == season]
                stored = load_stored(cur, league_ids, season)
                for league_id in league_ids:
                    updates += final_updates(league_id, games[league_id], stored)
        send_batch(client, 'PUT', matchups_batch_url, updates)

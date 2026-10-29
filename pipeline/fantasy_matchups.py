"""
Imported (Sleeper/ESPN) leagues' schedules. update_matchups runs daily after rosters: preloads every regular-season
week's pairings (POST /fantasy/schedule/batch, which also picks up a commissioner's edits) and sends the final points
and result of every finished week that isn't stored yet (PUT /fantasy/schedule/matchups/batch). Playoff weeks aren't
loaded. update_matchup_scores starts at each kickoff and keeps the current week's points live until no game is on.
update_projections runs daily after the preload and sets each game's projected totals: the sum of our own
projections (nfl_player_projected_stats) for each team's current starters, never a provider's.

Games are dicts: week, home, away (None on a bye), home_points, away_points, final. Teams are our user_team_ids.
"""
import logging
import os
import time
from decimal import Decimal

import httpx

import python.db
import python.espn_fetch_clean
import python.sleeper_fetch
from pipeline import nfl_boxscores, nfl_scoreboard, thirdpartyfantasy
from pipeline.nfl_scoreboard import MAX_RUNTIME, utcnow
from pipeline.service import service_token

logger = logging.getLogger(__name__)

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
pairings_batch_url = '/fantasy/schedule/batch'
matchups_batch_url = '/fantasy/schedule/matchups/batch'
ESPN_WINNERS = {'HOME': 'H', 'AWAY': 'A', 'TIE': 'T'}
# fantasy totals move slower than box scores, and each poll is a request per league
LIVE_POLL_SECONDS = 120

# Per game of an imported league's week: each side's summed starter projections (null when none of its starters has
# one) next to what's stored. Defenses have no projection, so they add nothing.
PROJECTED_TOTALS_SQL = """
    with team_projection as (
        select r.roster_id as team, sum(p.proj_points) as projected
        from fantasy_rosters r
        join nfl_player_projected_stats p on p.player_id = r.player_id and p.season = %(season)s and p.week = %(week)s
        where r.is_starter and p.proj_points is not null
        group by r.roster_id)
    select m.matchup_id, home.projected, away.projected, m.home_projected, m.away_projected
    from schedule_matchups m
    join fantasy_league_schedule s using (schedule_id)
    join fantasy_leagues l using (league_id)
    left join team_projection home on home.team = m.home
    left join team_projection away on away.team = m.away
    where s.season = %(season)s and s.week = %(week)s and lower(l.provider) in ('sleeper', 'espn')
    order by m.matchup_id"""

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
            'home_points': espn_points(home),
            'away_points': espn_points(away) if away else None,
            'final': entry.get('winner', 'UNDECIDED') in ESPN_WINNERS,
        })
    return games

def espn_points(side: dict) -> float:
    """The live total while the week's games are on (only in the mScoreboard view), else the stored total."""
    points = side.get('totalPointsLive')
    return float(points if points is not None else side.get('totalPoints') or 0)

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

# --- live points (matchup_scores) ---

def live_updates(games: list[tuple[int, dict]], stored: dict) -> dict:
    """
    (league_id, week, home) -> PUT row (points only) for every (league_id, game) whose points differ from stored.
    Games not stored yet (the daily job hasn't loaded the league) are skipped.
    """
    changed = {}
    for league_id, g in games:
        key = (league_id, g['week'], g['home'])
        match = stored.get(key)
        if match is None:
            continue
        matchup_id, home_points, away_points, _ = match
        if same_points(home_points, g['home_points']) and same_points(away_points, g['away_points']):
            continue
        changed[key] = {'matchup_id': matchup_id, 'home_points': g['home_points'], 'away_points': g['away_points']}
    return changed

def live_context():
    """
    Loaded once per run: a fetch() that returns this NFL week's (league_id, game) pairs for every imported league of
    this season, and the week's stored games as the baseline. One league failing to fetch only drops its games.
    """
    week, season, _ = nfl_boxscores.get_week()
    with python.db.connect() as conn, conn.cursor() as cur:
        sleeper_leagues, espn_leagues = thirdpartyfantasy.provider_leagues(cur)
        cur.execute('select league_id from fantasy_leagues where league_id = any(%s) and season = %s',
                    ([league_id for league_id, *_ in sleeper_leagues + espn_leagues], season))
        current = {league_id for (league_id,) in cur.fetchall()}
        sleeper_leagues = [l for l in sleeper_leagues if l[0] in current]
        espn_leagues = [l for l in espn_leagues if l[0] in current]
        team_ids = {league_id: thirdpartyfantasy.roster_ids(cur, league_id) for league_id in current}
        cookies = {league_id: python.espn_fetch_clean.espn_credentials(cur, external_id)
                   for league_id, external_id, _ in espn_leagues}
        stored = {key: value for key, value in load_stored(cur, list(current), season).items() if key[1] == week}
    logger.info(f'Polling week {week} of {len(current)} leagues ({len(stored)} stored games).')

    def fetch() -> list[tuple[int, dict]]:
        games = []
        with httpx.Client() as client:
            for league_id, external_id, _ in sleeper_leagues:
                try:
                    rows = python.sleeper_fetch.get_matchups(client, external_id, week)
                    games += [(league_id, g) for g in sleeper_games(rows, week, team_ids[league_id], final=False)]
                except Exception as e:
                    logger.warning(f'Error fetching Sleeper league {external_id} week {week}: {e}')
        for league_id, external_id, _ in espn_leagues:
            if not cookies[league_id]:
                continue
            try:
                schedule = python.espn_fetch_clean.get_week_schedule(external_id, *cookies[league_id], week, year=season)
                games += [(league_id, g) for g in espn_games(schedule, team_ids[league_id]) if g['week'] == week]
            except Exception as e:
                logger.warning(f'Error fetching ESPN league {external_id} week {week}: {e}')
        return games

    return fetch, stored

def send_points(rows: list[dict]) -> bool:
    with httpx.Client() as client:
        return send_batch(client, 'PUT', matchups_batch_url, rows)

def update_matchup_scores(fetch=None, fetch_sb=nfl_scoreboard.fetch_scoreboard, send=send_points, sleep=time.sleep,
                          now=utcnow, stored=None):
    """
    Polls every imported league's current-week points every LIVE_POLL_SECONDS and sends the ones that changed, until
    the ESPN scoreboard has nothing live or about to kick off. The baseline is what's stored and only advances once a
    send succeeds, so a failed send is in the next diff. Results stay with the daily job.
    """
    if fetch is None:
        fetch, stored = live_context()
    started = now()
    while now() - started < MAX_RUNTIME:
        try:
            games = fetch()
        except Exception as e:
            logger.warning(f'Error fetching matchups, retrying: {e}')
            sleep(LIVE_POLL_SECONDS)
            continue

        changed = live_updates(games, stored)
        delivered = not changed or send(list(changed.values()))
        if changed and delivered:
            for key, row in changed.items():
                matchup_id, _, _, stored_result = stored[key]
                stored[key] = (matchup_id, row['home_points'], row['away_points'], stored_result)
            logger.info(f'Sent points for {len(changed)} matchups.')

        # only once this poll was delivered, so the last points go out before we exit
        if delivered:
            try:
                if not nfl_scoreboard.should_keep_polling(fetch_sb(), now()):
                    logger.info('No live or upcoming games; stopping.')
                    return
            except Exception as e:
                logger.warning(f'Error fetching scoreboard, still polling: {e}')
        sleep(LIVE_POLL_SECONDS)
    logger.warning(f'Stopped after hitting MAX_RUNTIME ({MAX_RUNTIME}).')

# --- projected totals (projections) ---

def projection_updates(rows: list[tuple]) -> list[dict]:
    """
    PUT rows for the games whose summed projections differ from what's stored. rows are PROJECTED_TOTALS_SQL's
    (matchup_id, home_sum, away_sum, home_stored, away_stored). A side with no sum is left out (None), so the API keeps
    its stored value; a game with neither is skipped.
    """
    updates = []
    for matchup_id, home_sum, away_sum, home_stored, away_stored in rows:
        home = float(home_sum) if home_sum is not None and not same_points(home_stored, float(home_sum)) else None
        away = float(away_sum) if away_sum is not None and not same_points(away_stored, float(away_sum)) else None
        if home is None and away is None:
            continue
        updates.append({'matchup_id': matchup_id, 'home_projected': home, 'away_projected': away})
    return updates

def update_projections(week: int | None = None, season: int | None = None) -> bool:
    """
    Sends the current NFL week's projected totals for every imported league's games, only those that changed.
    Run daily after the preload, and after the ML service writes a week's projections.
    """
    if week is None:
        week, season, _ = nfl_boxscores.get_week()
    with python.db.connect() as conn, conn.cursor() as cur:
        cur.execute(PROJECTED_TOTALS_SQL, {'season': season, 'week': week})
        rows = cur.fetchall()
    unprojected = sum(1 for _, home_sum, away_sum, *_ in rows if home_sum is None and away_sum is None)
    logger.info(f'Week {week}: {len(rows)} games, {unprojected} with no starter projections yet.')
    with httpx.Client() as client:
        return send_batch(client, 'PUT', matchups_batch_url, projection_updates(rows))

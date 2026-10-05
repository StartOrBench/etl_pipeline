"""
Runs the queries in sql/queries/ exactly as the API will, against the real database. The league import tests
run the Java API's own SQL (springapi/src/main/resources/sql), since the import now lives there. Every test runs
inside a transaction that is rolled back, so nothing is left behind.
"""
import json
import os
import re
from pathlib import Path
import pytest
import python.db
from pipeline.thirdpartyfantasy import roster_ids

QUERIES = Path(__file__).resolve().parent.parent / 'sql' / 'queries'
# The API owns the import and current-week SQL; these tests run it straight from a SpringAPI checkout, which
# defaults to a sibling of this repo (Capstone/springapi) and can be pointed elsewhere with SPRINGAPI_DIR.
SPRINGAPI_DIR = Path(os.getenv('SPRINGAPI_DIR', Path(__file__).resolve().parents[2] / 'springapi'))
API_SQL = SPRINGAPI_DIR / 'src' / 'main' / 'resources' / 'sql'
requires_api_sql = pytest.mark.skipif(not API_SQL.is_dir(),
                                      reason=f'SpringAPI SQL not found at {API_SQL}; set SPRINGAPI_DIR to a SpringAPI checkout')
EXTERNAL_ID = -1
PROVIDER = 'test'
SEASON = 2026


def load_queries(filename: str) -> dict[str, str]:
    """Splits a .sql file on `-- name: x` markers and converts JDBC `?` placeholders to psycopg's `%s`."""
    queries = {}
    for block in re.split(r'^-- name: ', (QUERIES / filename).read_text(), flags=re.M)[1:]:
        name, _, body = block.partition('\n')
        sql = '\n'.join(line for line in body.splitlines() if not line.lstrip().startswith('--'))
        queries[name.strip()] = sql.strip().rstrip(';').replace('?', '%s')
    return queries


def load_api_query(path: str) -> str:
    """One statement from the Java API's sql/ folder, with its `:name` parameters converted to psycopg's `%(name)s`."""
    body = (API_SQL / path).read_text()
    sql = '\n'.join(line for line in body.splitlines() if not line.lstrip().startswith('--'))
    return re.sub(r'(?<!:):([A-Za-z]\w*)', r'%(\1)s', sql.strip().rstrip(';'))


STANDINGS = load_queries('fantasy_standings_weekly.sql')
ROSTERS = load_queries('fantasy_rosters_daily.sql')
SCOREBOARD = load_queries('nfl_scores_concurrent.sql')
IMPORT = {} if not API_SQL.is_dir() else {name: load_api_query(path) for name, path in {
    'insert_league': 'thirdparty/import/insertLeague.sql',
    'league_id': 'thirdparty/import/findLeagueId.sql',
    'unlink_user': 'thirdparty/import/unlinkUser.sql',
    'upsert_team': 'thirdparty/import/upsertTeam.sql',
    'clear_roster': 'upserts/fantasy_rosters_clear.sql',
    'insert_roster_player': 'upserts/fantasy_rosters_insert.sql',
}.items()}
CURRENT_WEEK = load_api_query('upserts/fantasy_leagues_current_week.sql') if API_SQL.is_dir() else None


@pytest.fixture
def cur():
    conn = python.db.connect()
    with conn:
        with conn.transaction(force_rollback=True):
            with conn.cursor() as cur:
                yield cur


@pytest.fixture
def league(cur):
    """A throwaway league with two teams; team 1 is linked to an SOB user."""
    league_id = cur.execute('''insert into fantasy_leagues (external_id, provider, season, league_name, visibility,
                                                            join_policy, roster_size, num_teams, league_rules)
                               values (%s, %s, %s, 'update test', 'PRIVATE', 'OPEN', 15, 2, %s)
                               returning league_id''',
                            (EXTERNAL_ID, PROVIDER, SEASON, json.dumps({}))).fetchone()[0]
    user_id = cur.execute('''insert into users (email, first_name, last_name, username)
                             values ('linked@test', 'L', 'U', 'linkeduser') returning user_id''').fetchone()[0]
    teams = {}
    for provider_team_id, linked in ((1, user_id), (2, None)):
        teams[provider_team_id] = cur.execute(
            '''insert into fantasy_team_info (league_id, user_id, provider_team_id, tot_points, wins, losses,
                                              team_name, owner_name)
               values (%s, %s, %s, 0, 0, 0, %s, %s) returning user_team_id''',
            (league_id, linked, provider_team_id, f'Team {provider_team_id}', f'owner{provider_team_id}')).fetchone()[0]
    return {'league_id': league_id, 'user_id': user_id, 'teams': teams}


@pytest.fixture
def players(cur):
    player_ids = [row[0] for row in cur.execute('select player_id from nfl_player_info order by player_id limit 4')]
    def_id = cur.execute('select def_id from nfl_defenses order by def_id limit 1').fetchone()[0]
    return player_ids, def_id


def team(cur, league_id, provider_team_id):
    return cur.execute('''select user_id, tot_points, wins, losses, team_name, owner_name from fantasy_team_info
                          where league_id = %s and provider_team_id = %s''', (league_id, provider_team_id)).fetchone()


def roster(cur, roster_id):
    return set(cur.execute('select player_id, def_id, is_starter from fantasy_rosters where roster_id = %s',
                           (roster_id,)).fetchall())


def replace_roster(cur, provider_team_id, rows):
    """What the daily job does for one team: the pipeline looks up its roster_id, the API clears and inserts."""
    league_id = cur.execute('select league_id from fantasy_leagues where provider = %s and external_id = %s',
                            (PROVIDER, EXTERNAL_ID)).fetchone()[0]
    roster_id = roster_ids(cur, league_id)[provider_team_id]
    cur.execute(ROSTERS['clear_roster'], (roster_id,))
    cur.executemany(ROSTERS['insert_roster_player'], [(roster_id, *row) for row in rows])
    return roster_id


# ---- weekly standings ----

def test_standings_update_existing_team(cur, league):
    cur.execute(STANDINGS['upsert_standings'], (league['league_id'], 1, 250.5, 3, 1, 'Renamed', 'newowner'))

    assert team(cur, league['league_id'], 1) == (league['user_id'], 250.5, 3, 1, 'Renamed', 'newowner')


def test_standings_keep_user_link(cur, league):
    """The weekly job never sends user_id, so a linked team stays linked."""
    cur.execute(STANDINGS['upsert_standings'], (league['league_id'], 1, 100, 1, 0, 'Team 1', 'owner1'))

    assert team(cur, league['league_id'], 1)[0] == league['user_id']


def test_standings_insert_new_team_unlinked(cur, league):
    cur.execute(STANDINGS['upsert_standings'], (league['league_id'], 3, 90, 0, 1, 'Team 3', 'owner3'))

    assert team(cur, league['league_id'], 3) == (None, 90, 0, 1, 'Team 3', 'owner3')


def test_standings_rerun_is_idempotent(cur, league):
    for _ in range(2):
        cur.execute(STANDINGS['upsert_standings'], (league['league_id'], 1, 120, 2, 0, 'Team 1', 'owner1'))

    count = cur.execute('select count(*) from fantasy_team_info where league_id = %s',
                        (league['league_id'],)).fetchone()[0]
    assert count == 2
    assert team(cur, league['league_id'], 1)[1:4] == (120, 2, 0)


# ---- daily rosters ----

def test_roster_ids_maps_provider_team_to_roster_id(cur, league):
    assert roster_ids(cur, league['league_id']) == league['teams']


def test_roster_ids_scoped_to_one_league(cur, league):
    assert roster_ids(cur, league['league_id'] + 1_000_000) == {}


def test_roster_first_load(cur, league, players):
    player_ids, def_id = players
    rows = [(player_ids[0], None, True), (player_ids[1], None, False), (None, def_id, True)]

    roster_id = replace_roster(cur, 1, rows)

    assert roster(cur, roster_id) == set(rows)


def test_roster_replace_drops_adds_and_changes_starters(cur, league, players):
    player_ids, def_id = players
    replace_roster(cur, 1, [(player_ids[0], None, True), (player_ids[1], None, False), (None, def_id, True)])

    # player 1 released, player 2 added, player 0 benched
    new_rows = [(player_ids[0], None, False), (player_ids[2], None, True), (None, def_id, True)]
    roster_id = replace_roster(cur, 1, new_rows)

    assert roster(cur, roster_id) == set(new_rows)


def test_roster_replace_leaves_other_teams_alone(cur, league, players):
    player_ids, _ = players
    other = replace_roster(cur, 2, [(player_ids[3], None, True)])

    replace_roster(cur, 1, [(player_ids[0], None, True)])

    assert roster(cur, other) == {(player_ids[3], None, True)}


def test_roster_rerun_is_idempotent(cur, league, players):
    player_ids, def_id = players
    rows = [(player_ids[0], None, True), (None, def_id, False)]

    replace_roster(cur, 1, rows)
    roster_id = replace_roster(cur, 1, rows)

    count = cur.execute('select count(*) from fantasy_rosters where roster_id = %s', (roster_id,)).fetchone()[0]
    assert count == len(rows)


def test_roster_update_keeps_user_link(cur, league, players):
    """Roster updates never touch fantasy_team_info."""
    player_ids, _ = players
    replace_roster(cur, 1, [(player_ids[0], None, True)])

    assert team(cur, league['league_id'], 1)[0] == league['user_id']


def current_week(cur, league_id):
    return cur.execute('select current_week from fantasy_leagues where league_id = %s', (league_id,)).fetchone()[0]


@requires_api_sql
def test_current_week_is_set_not_incremented(cur, league):
    cur.execute(CURRENT_WEEK, {'leagueId': league['league_id'], 'currentWeek': 4})
    cur.execute(CURRENT_WEEK, {'leagueId': league['league_id'], 'currentWeek': 4})  # a re-sent batch

    assert current_week(cur, league['league_id']) == 4


@requires_api_sql
def test_current_week_only_touches_its_league(cur, league):
    other = cur.execute('''insert into fantasy_leagues (external_id, provider, season, league_name, visibility,
                                                         join_policy, roster_size, num_teams, current_week, league_rules)
                            values (-2, %s, %s, 'other', 'PRIVATE', 'OPEN', 15, 2, 7, '{}')
                            returning league_id''', (PROVIDER, SEASON)).fetchone()[0]

    cur.execute(CURRENT_WEEK, {'leagueId': league['league_id'], 'currentWeek': 4})

    assert current_week(cur, other) == 7


# ---- league import ----

def make_user(cur, name):
    return cur.execute("""insert into users (email, first_name, last_name, username)
                          values (%s, 'T', 'U', %s) returning user_id""", (f'{name}@test', name)).fetchone()[0]


def import_league(cur, user_id, teams, league_name='import test'):
    """
    What the API does for one league in the payload. `teams` is a list of
    (provider_team_id, owned_by_importer, wins, roster_rows).
    :return: (league rows inserted, league_id, {provider_team_id: user_team_id})
    """
    cur.execute(IMPORT['insert_league'], {
        'externalId': EXTERNAL_ID, 'provider': PROVIDER, 'season': SEASON, 'leagueName': league_name,
        'visibility': 'PRIVATE', 'joinPolicy': 'OPEN', 'rosterSize': 15, 'numTeams': 2, 'currentWeek': 1,
        'leagueRules': json.dumps({}), 'draftId': None})
    inserted = cur.rowcount
    league_id = cur.execute(IMPORT['league_id'],
                            {'provider': PROVIDER, 'externalId': EXTERNAL_ID, 'season': SEASON}).fetchone()[0]
    cur.execute(IMPORT['unlink_user'], {'leagueId': league_id, 'userId': user_id})
    ids = {}
    for provider_team_id, owned, wins, roster_rows in teams:
        ids[provider_team_id] = cur.execute(IMPORT['upsert_team'], {
            'leagueId': league_id, 'userId': user_id if owned else None, 'providerTeamId': provider_team_id,
            'totPoints': 100, 'wins': wins, 'losses': 0,
            'teamName': f'Team {provider_team_id}', 'ownerName': f'owner{provider_team_id}'}).fetchone()[0]
        cur.execute(IMPORT['clear_roster'], {'rosterId': ids[provider_team_id]})
        cur.executemany(IMPORT['insert_roster_player'], [
            {'rosterId': ids[provider_team_id], 'playerId': player_id, 'defId': def_id, 'isStarter': starter}
            for player_id, def_id, starter in roster_rows])
    return inserted, league_id, ids


def links(cur, league_id):
    return dict(cur.execute('select provider_team_id, user_id from fantasy_team_info where league_id = %s',
                            (league_id,)).fetchall())


@requires_api_sql
def test_import_first_time_seeds_league_teams_rosters(cur, players):
    player_ids, def_id = players
    user = make_user(cur, 'importer')
    rows = [(player_ids[0], None, True), (None, def_id, False)]

    inserted, league_id, ids = import_league(cur, user, [(1, True, 0, rows),
                                                         (2, False, 0, [(player_ids[1], None, True)])])

    assert inserted == 1
    assert links(cur, league_id) == {1: user, 2: None}
    assert roster(cur, ids[1]) == set(rows)
    assert roster(cur, ids[2]) == {(player_ids[1], None, True)}


@requires_api_sql
def test_import_already_seeded_reuses_league(cur, league, players):
    player_ids, _ = players
    name_before = cur.execute('select league_name from fantasy_leagues where league_id = %s',
                              (league['league_id'],)).fetchone()[0]
    leaguemate = make_user(cur, 'leaguemate')

    inserted, league_id, ids = import_league(cur, leaguemate,
                                             [(1, False, 3, []), (2, True, 1, [(player_ids[0], None, True)])],
                                             league_name='a different name')

    assert inserted == 0
    assert league_id == league['league_id']
    assert ids == league['teams']  # same team rows, updated in place
    assert cur.execute('select league_name from fantasy_leagues where league_id = %s',
                       (league_id,)).fetchone()[0] == name_before  # league fields are locked
    assert team(cur, league_id, 1)[2] == 3  # standings updated


@requires_api_sql
def test_import_by_leaguemate_keeps_earlier_links(cur, league):
    leaguemate = make_user(cur, 'leaguemate')

    _, league_id, _ = import_league(cur, leaguemate, [(1, False, 0, []), (2, True, 0, [])])

    assert links(cur, league_id) == {1: league['user_id'], 2: leaguemate}


@requires_api_sql
def test_import_user_switching_teams_moves_link(cur, league):
    """The fixture user owns team 1; after a takeover their Sleeper account owns team 2."""
    _, league_id, _ = import_league(cur, league['user_id'], [(1, False, 0, []), (2, True, 0, [])])

    assert links(cur, league_id) == {1: None, 2: league['user_id']}


@requires_api_sql
def test_import_rerun_is_idempotent(cur, players):
    player_ids, def_id = players
    user = make_user(cur, 'importer')
    teams = [(1, True, 2, [(player_ids[0], None, True), (None, def_id, True)]), (2, False, 1, [])]

    import_league(cur, user, teams)
    inserted, league_id, ids = import_league(cur, user, teams)

    assert inserted == 0
    assert links(cur, league_id) == {1: user, 2: None}
    count = cur.execute('select count(*) from fantasy_rosters where roster_id = %s', (ids[1],)).fetchone()[0]
    assert count == 2


GAME_ID = -1


def upsert_game(cur, state, period, clock, home_score, away_score):
    cur.execute(SCOREBOARD['upsert_scoreboard'], (GAME_ID, 2026, 4, '2026-10-02T00:15Z', state, 'STATUS_TEST', period,
                                                   clock, 'CLE', home_score, 'PIT', away_score))


def game(cur):
    return cur.execute('select game_state, period, gameclock, home_score, away_score from nfl_scoreboard '
                       'where gameid = %s', (GAME_ID,)).fetchone()


def test_scoreboard_upsert_updates_live_game(cur):
    upsert_game(cur, 'in', 4, '15:00', 21, 10)
    upsert_game(cur, 'in', 4, '8:45', 21, 16)

    assert game(cur) == ('in', 4, '8:45', 21, 16)


def test_scoreboard_upsert_ignores_earlier_period(cur):
    """A stale CDN response from an earlier period doesn't move the game backwards."""
    upsert_game(cur, 'in', 4, '8:45', 21, 16)
    upsert_game(cur, 'in', 3, '2:00', 21, 10)

    assert game(cur) == ('in', 4, '8:45', 21, 16)


def test_scoreboard_upsert_never_reopens_final(cur):
    upsert_game(cur, 'post', 4, '0:00', 27, 24)
    upsert_game(cur, 'in', 4, '2:00', 21, 20)

    assert game(cur) == ('post', 4, '0:00', 27, 24)

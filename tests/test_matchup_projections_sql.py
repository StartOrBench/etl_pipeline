"""
PROJECTED_TOTALS_SQL against the real database inside a rolled-back transaction: each side of an imported league's
game is the sum of its starters' own projections; bench players, other weeks and native leagues don't count.
"""
import json
import pytest
import pipeline.fantasy_matchups as fm
import python.db

SEASON, WEEK = 2099, 8


@pytest.fixture
def cur():
    conn = python.db.connect()
    with conn:
        with conn.transaction(force_rollback=True):
            with conn.cursor() as cur:
                yield cur


def league_game(cur, provider, external_id):
    """A league with two teams and one week-WEEK game between them; returns (matchup_id, home, away)."""
    league_id = cur.execute('''insert into fantasy_leagues (external_id, provider, season, league_name, visibility,
                                                            join_policy, roster_size, num_teams, league_rules)
                               values (%s, %s, %s, 'projections test', 'PRIVATE', 'OPEN', 15, 2, %s)
                               returning league_id''', (external_id, provider, SEASON, json.dumps({}))).fetchone()[0]
    home, away = (cur.execute('''insert into fantasy_team_info (league_id, provider_team_id, tot_points, wins, losses,
                                                                team_name, owner_name)
                                 values (%s, %s, 0, 0, 0, 'T', 'o') returning user_team_id''',
                              (league_id, team)).fetchone()[0] for team in (1, 2))
    schedule_id = cur.execute('insert into fantasy_league_schedule (league_id, season, week) values (%s, %s, %s) '
                              'returning schedule_id', (league_id, SEASON, WEEK)).fetchone()[0]
    matchup_id = cur.execute('insert into schedule_matchups (schedule_id, home, away) values (%s, %s, %s) '
                             'returning matchup_id', (schedule_id, home, away)).fetchone()[0]
    return matchup_id, home, away


def roster(cur, team, player, starter):
    cur.execute('insert into fantasy_rosters (roster_id, player_id, is_starter) values (%s, %s, %s)',
                (team, player, starter))


def project(cur, player, week, points):
    cur.execute('insert into nfl_player_projected_stats (player_id, season, week, proj_points) values (%s, %s, %s, %s)',
                (player, SEASON, week, points))


def totals(cur):
    cur.execute(fm.PROJECTED_TOTALS_SQL, {'season': SEASON, 'week': WEEK})
    return {row[0]: row[1:] for row in cur.fetchall()}


def test_sums_each_sides_starters_for_the_week(cur):
    p = [row[0] for row in cur.execute('select player_id from nfl_player_info order by player_id limit 5').fetchall()]
    matchup_id, home, away = league_game(cur, 'sleeper', -9101)
    roster(cur, home, p[0], True)
    roster(cur, home, p[1], True)
    roster(cur, home, p[2], False)             # bench
    roster(cur, away, p[3], True)
    roster(cur, away, p[4], True)              # starter with no projection this week
    project(cur, p[0], WEEK, 20.5)
    project(cur, p[1], WEEK, 11.25)
    project(cur, p[2], WEEK, 30)
    project(cur, p[3], WEEK, 14)
    project(cur, p[4], WEEK + 1, 9)            # another week

    home_sum, away_sum, home_stored, away_stored = totals(cur)[matchup_id]

    assert (float(home_sum), float(away_sum)) == (31.75, 14.0)
    assert (home_stored, away_stored) == (None, None)


def test_a_side_with_no_projected_starters_is_null(cur):
    matchup_id, _, _ = league_game(cur, 'ESPN', -9102)

    assert totals(cur)[matchup_id][:2] == (None, None)


def test_native_leagues_are_left_out(cur):
    matchup_id, _, _ = league_game(cur, 'SOB', -9103)

    assert matchup_id not in totals(cur)

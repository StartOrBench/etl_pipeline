import os
import pytest
import python.espn_fetch_clean as espn
from python.espn_fetch_clean import clean_espn_league, espn_credentials

LEAGUE_ID = 886531664
SWID = os.getenv('ESPN_SWID')
ESPN_S2 = os.getenv('ESPN_S2')
live = pytest.mark.skipif(not (SWID and ESPN_S2), reason='set ESPN_SWID and ESPN_S2 to hit ESPN')

LEAGUE_KEYS = {'external_id', 'provider', 'commissioner_id', 'season', 'league_name', 'visibility', 'join_policy',
               'roster_size', 'num_teams', 'current_week', 'league_rules', 'draft_id'}
TEAM_INFO_KEYS = {'external_id', 'provider_team_id', 'provider_user_id', 'tot_points', 'wins', 'losses',
                  'team_name', 'owner_name'}
ROSTER_KEYS = {'provider_team_id', 'player_id', 'is_starter'}


class FakeCursor:
    def __init__(self, row):
        self.row = row
        self.params = None

    def execute(self, query, params=None):
        self.params = params

    def fetchone(self):
        return self.row

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConn(FakeCursor):
    """Stands in for both `with conn:` and `with conn.cursor() as cur:`."""
    def cursor(self):
        return self


def test_credentials_found():
    cur = FakeCursor(('swid', 's2'))
    assert espn_credentials(cur, LEAGUE_ID) == ('swid', 's2')
    assert cur.params == (LEAGUE_ID,)


def test_credentials_missing():
    assert espn_credentials(FakeCursor(None), LEAGUE_ID) is None


def test_no_credentials_returns_empty(monkeypatch):
    monkeypatch.setattr(espn.db, 'connect', lambda: FakeConn(None))
    assert clean_espn_league(LEAGUE_ID, None, None) == ([], [], [])


def test_league_error_returns_empty(monkeypatch):
    def boom(**kwargs):
        raise RuntimeError('espn down')
    monkeypatch.setattr(espn, 'League', boom)
    assert clean_espn_league(LEAGUE_ID, 'swid', 's2') == ([], [], [])


@live
def test_live_league_shape():
    league_info, team_info, rosters = clean_espn_league(LEAGUE_ID, SWID, ESPN_S2, 2026)
    assert len(league_info) == 1 and set(league_info[0]) == LEAGUE_KEYS
    assert team_info and all(set(row) == TEAM_INFO_KEYS for row in team_info)
    assert rosters and all(set(row) == ROSTER_KEYS for row in rosters)
    assert all(row['owner_name'] for row in team_info)


@live
def test_live_defenses_are_team_keys():
    _, _, rosters = clean_espn_league(LEAGUE_ID, SWID, ESPN_S2, 2026)
    ids = [row['player_id'] for row in rosters]
    assert not any(isinstance(i, int) and i < 0 for i in ids)
    assert 'WSH' not in ids


@live
def test_bad_credentials_return_empty():
    assert clean_espn_league(LEAGUE_ID, 'bad', 'bad', 2026) == ([], [], [])


@live
def test_live_resolve_espn_players():
    conn = espn.db.connect()
    with conn:
        with conn.cursor() as cur:
            _, _, rosters = clean_espn_league(LEAGUE_ID, SWID, ESPN_S2, 2026)
            resolved = espn.resolve_espn_players(cur, rosters)
    assert resolved and all((row['player_id'] is None) != (row['def_id'] is None) for row in resolved)
    assert any(row['def_id'] for row in resolved)

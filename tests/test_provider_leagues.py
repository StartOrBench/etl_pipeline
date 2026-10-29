"""
The provider sync (update_league_standings, update_rosters) must only ever act on imported Sleeper/ESPN leagues.
Native leagues are stored with provider 'SOB'; the query that picks candidate leagues is run against the real
database inside a rolled-back transaction so the result is asserted directly, not through later Python filters.
"""
import json
from pathlib import Path
import pytest
import pipeline.thirdpartyfantasy as tpf
import python.db
import python.espn_fetch_clean
import python.sleeper_fetch

SEASON = 2026
# provider -> external_id. fantasy_leagues.provider is NOT NULL, so a NULL provider cannot exist.
LEAGUES = {
    'SOB': -9001,
    'sob': -9002,
    ' SOB ': -9003,
    'sleeper': -9004,
    'Sleeper': -9005,
    'espn': -9006,
    'ESPN': -9007,
}
IMPORTED = {'sleeper', 'Sleeper', 'espn', 'ESPN'}


@pytest.fixture
def cur():
    """Same as tests/test_fantasy_updates.py: a cursor inside a transaction that is rolled back."""
    conn = python.db.connect()
    with conn:
        with conn.transaction(force_rollback=True):
            with conn.cursor() as cur:
                yield cur


@pytest.fixture
def seeded(cur):
    """One league with one team per provider spelling above; returns {provider: league_id}."""
    ids = {}
    for provider, external_id in LEAGUES.items():
        league_id = cur.execute('''insert into fantasy_leagues (external_id, provider, season, league_name, visibility,
                                                                join_policy, roster_size, num_teams, league_rules)
                                   values (%s, %s, %s, 'provider filter test', 'PRIVATE', 'OPEN', 15, 2, %s)
                                   returning league_id''',
                                (external_id, provider, SEASON, json.dumps({}))).fetchone()[0]
        cur.execute('''insert into fantasy_team_info (league_id, provider_team_id, tot_points, wins, losses,
                                                      team_name, owner_name)
                       values (%s, 1, 0, 0, 0, 'T', 'o')''', (league_id,))
        ids[provider] = league_id
    return ids


def test_query_returns_exactly_the_imported_leagues(cur, seeded):
    rows = cur.execute(tpf.PROVIDER_LEAGUES_SQL).fetchall()
    mine = {provider for league_id, _, provider in rows if league_id in set(seeded.values())}
    assert mine == IMPORTED


def test_provider_leagues_splits_by_provider_ignoring_case(cur, seeded):
    sleeper, espn = tpf.provider_leagues(cur)
    ours = set(seeded.values())
    assert {row[0] for row in sleeper if row[0] in ours} == {seeded['sleeper'], seeded['Sleeper']}
    assert {row[0] for row in espn if row[0] in ours} == {seeded['espn'], seeded['ESPN']}


def test_module_no_longer_excludes_by_sob_literal():
    source = Path(tpf.__file__).read_text()
    assert "!= 'sob'" not in source


class OurLeaguesOnly:
    """Delegates to the real cursor but narrows the provider-league query to the seeded leagues, so the sync
    never touches real leagues in the developer database."""

    def __init__(self, cur, league_ids):
        self.cur, self.league_ids, self.narrow = cur, league_ids, False

    def execute(self, sql, *args, **kwargs):
        self.narrow = 'fantasy_leagues.league_id as league_id' in sql
        self.cur.execute(sql, *args, **kwargs)
        return self

    def fetchall(self):
        rows = self.cur.fetchall()
        return [r for r in rows if r[0] in self.league_ids] if self.narrow else rows

    def __getattr__(self, name):
        return getattr(self.cur, name)


@pytest.mark.parametrize('job', ['update_league_standings', 'update_rosters'])
def test_sync_never_requests_or_sends_for_a_native_league(cur, seeded, monkeypatch, job):
    narrowed = OurLeaguesOnly(cur, set(seeded.values()))

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def cursor(self):
            class Ctx:
                def __enter__(_):
                    return narrowed

                def __exit__(_, *exc):
                    return False
            return Ctx()

    fetched = []

    def fake_sleeper(client, external_id):
        fetched.append(('sleeper', external_id))
        raise RuntimeError('no network in tests')

    def fake_espn(external_id, *args):
        fetched.append(('espn', external_id))
        return [], [], []

    sent = []
    monkeypatch.setattr(tpf.python.db, 'connect', lambda *a, **k: Conn())
    monkeypatch.setattr(python.sleeper_fetch, 'get_league', fake_sleeper)
    monkeypatch.setattr(python.sleeper_fetch, 'get_league_week', fake_sleeper)
    monkeypatch.setattr(python.espn_fetch_clean, 'clean_espn_league', fake_espn)
    monkeypatch.setattr(python.espn_fetch_clean, 'resolve_espn_players', lambda cur, roster: [])
    monkeypatch.setattr(tpf, 'send_standings_batch', lambda teams: sent.append(teams) or True)
    monkeypatch.setattr(tpf, 'send_rosters_batch', lambda rosters: sent.append(rosters) or True)

    getattr(tpf, job)()

    native_external_ids = {LEAGUES['SOB'], LEAGUES['sob'], LEAGUES[' SOB ']}
    assert not [call for call in fetched if call[1] in native_external_ids]
    # the imported leagues were reached (so the narrowing and the monkeypatching are really in play)
    assert {call[1] for call in fetched} == {LEAGUES[p] for p in IMPORTED}
    assert all(not payload for payload in sent)

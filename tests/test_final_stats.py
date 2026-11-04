"""Final stats tests. nflreadpy and the database are faked; only test_fetching_live hits nflverse."""
import os
import uuid
import pandas as pd
import pytest
import pipeline.nfl_final_stats as fs
import pipeline.service
import python.nfl_stats_clean as clean
from tests.conftest import make_capture_handler, run_server

MAHOMES, KELCE = '00-0033873', '00-0030506'
MAHOMES_ID, KELCE_ID = uuid.uuid4(), uuid.uuid4()
ID_LINK = [(MAHOMES, MAHOMES_ID), (KELCE, KELCE_ID)]
KC_ID, LAR_ID = uuid.uuid4(), uuid.uuid4()
TEAM_LINK = [('KC', KC_ID), ('LAR', LAR_ID)]


class FakeConn:
    """Stands in for both `with conn:` and `with conn.cursor() as cur:`, answering each query by the table it reads."""
    def __init__(self, answers):
        self.answers = answers
        self.queries = []
        self.rows = []

    def cursor(self):
        return self

    def execute(self, query, params=None):
        self.queries.append(query)
        text = ' '.join([query, *map(str, params or ())])
        self.rows = next(rows for table, rows in self.answers.items() if table in text)

    def fetchall(self):
        return self.rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.skipif(not os.getenv('NFL_LIVE'), reason='set NFL_LIVE=1 to hit nflverse')
def test_fetching_live():
    columns = {'player_id': 'uuid', 'season': 'integer', 'week': 'integer'}
    rows = fs.python.nfl_stats_clean.clean_nfl_player_weekly_stats(fs.get_final_player_stats_week(), columns)

    assert rows and all(list(row) == list(columns) for row in rows)
    # nflverse has a nameless row with no player_id each week; link_player_ids drops it
    assert all(row['player_id'] is None or row['player_id'].startswith('00-') for row in rows)


def test_link_swaps_gsis_for_uuid():
    rows = [{'player_id': MAHOMES, 'week': 1, 'passing_yards': 300}]

    linked = fs.link_player_ids(dict(ID_LINK), rows)

    assert linked == [{'player_id': str(MAHOMES_ID), 'week': 1, 'passing_yards': 300}]
    assert rows[0]['player_id'] == MAHOMES                            # input rows aren't mutated


def test_link_drops_unknown_players():
    rows = [{'player_id': MAHOMES}, {'player_id': '00-9999999'}, {'player_id': None}]

    assert [row['player_id'] for row in fs.link_player_ids(dict(ID_LINK), rows)] == [str(MAHOMES_ID)]


def test_link_empty():
    assert fs.link_player_ids(dict(ID_LINK), []) == []
    assert fs.link_player_ids({}, [{'player_id': MAHOMES}]) == []


def test_link_team_swaps_abbreviation_for_uuid():
    rows = [{'team': 'KC', 'week': 1, 'opponent_team': 'LV', 'passing_yards': 300}]

    linked = fs.link_team_ids(dict(TEAM_LINK), rows)

    assert linked == [{'team_id': str(KC_ID), 'week': 1, 'opponent_team': 'LV', 'passing_yards': 300}]
    assert rows[0]['team'] == 'KC'                                    # input rows aren't mutated


def test_link_team_drops_unknown_abbreviations_and_logs_them(caplog):
    rows = [{'team': 'KC'}, {'team': 'LA'}, {'team': 'XYZ'}, {'team': 'LA'}]

    with caplog.at_level('INFO'):
        linked = fs.link_team_ids(dict(TEAM_LINK), rows)

    assert linked == [{'team_id': str(KC_ID)}]
    assert "Dropped 3 team stat rows with unknown abbreviations: ['LA', 'XYZ']" in caplog.text


def test_link_team_empty():
    assert fs.link_team_ids(dict(TEAM_LINK), []) == []
    assert fs.link_team_ids({}, [{'team': 'KC'}]) == []


def test_select_table_columns_drops_extras_and_adds_missing_in_table_order(caplog):
    df = pd.DataFrame([{'week': 1, 'player_id': 'p', 'headshot_url': 'x'}])

    with caplog.at_level('INFO'):
        out = clean.select_table_columns(df, ['player_id', 'season', 'week'], 'nfl_player_weekly_stats')

    assert out.to_dict('records') == [{'player_id': 'p', 'season': None, 'week': 1}]
    assert list(out.columns) == ['player_id', 'season', 'week']
    assert "dropping columns not in the table: ['headshot_url']" in caplog.text
    assert "sent as null: ['season']" in caplog.text


def test_select_table_columns_refuses_a_table_with_no_columns():
    with pytest.raises(ValueError):
        clean.select_table_columns(pd.DataFrame([{'week': 1}]), [], 'nfl_missing_table')


def test_pre_link_keeps_team_where_team_id_goes():
    assert clean.pre_link(['team_id', 'season', 'week']) == ['team', 'season', 'week']


def test_casts_keep_nulls():
    df = pd.DataFrame({'completions': [3.0, None], 'passing_epa': [1.23456, None], 'team': ['KC', None]})
    columns = {'completions': 'integer', 'passing_epa': 'numeric', 'team': 'text'}

    rows = clean.to_records(clean.cast_to_schema(df, columns))

    assert rows == [{'completions': 3, 'passing_epa': 1.23, 'team': 'KC'},
                    {'completions': None, 'passing_epa': None, 'team': None}]
    assert type(rows[0]['completions']) is int                        # 3, not 3.0


def test_team_cleaner_keeps_team_for_linking_and_casts():
    columns = {'team_id': 'uuid', 'season': 'integer', 'games': 'integer', 'def_sacks': 'numeric'}
    data = [{'team': 'KC', 'season': 2026, 'games': None, 'def_sacks': 2.5, 'timeouts': 3}]

    assert clean.clean_nfl_team_seasonal_stats(data, columns) == [
        {'team': 'KC', 'season': 2026, 'games': None, 'def_sacks': 2.5}]


def test_player_season_cleaner_renames_recent_team():
    columns = {'player_id': 'uuid', 'season': 'integer', 'team': 'text'}

    assert clean.clean_nfl_player_season_stats([{'player_id': MAHOMES, 'season': 2026, 'recent_team': 'KC'}],
                                               columns) == [{'player_id': MAHOMES, 'season': 2026, 'team': 'KC'}]


def test_team_cleaner_renames_rams_code_so_it_links():
    columns = {'team_id': 'uuid', 'season': 'integer', 'opponent_team': 'text'}

    rows = clean.clean_nfl_team_weekly_stats([{'team': 'LA', 'season': 2026, 'opponent_team': 'LA'}], columns)

    assert rows == [{'team': 'LAR', 'season': 2026, 'opponent_team': 'LAR'}]
    assert fs.link_team_ids(dict(TEAM_LINK), rows) == [{'team_id': str(LAR_ID), 'season': 2026, 'opponent_team': 'LAR'}]


def test_player_cleaner_renames_rams_code_in_team_columns():
    columns = {'player_id': 'uuid', 'team': 'text', 'opponent_team': 'text'}
    data = [{'player_id': MAHOMES, 'team': 'KC', 'opponent_team': 'LA'}]

    assert clean.clean_nfl_player_weekly_stats(data, columns) == [{'player_id': MAHOMES, 'team': 'KC',
                                                                   'opponent_team': 'LAR'}]


def test_latest_week_keeps_only_the_newest_week():
    rows = [{'week': 5, 'id': 'a'}, {'week': 6, 'id': 'b'}, {'week': 4, 'id': 'c'}, {'week': 6, 'id': 'd'}]

    assert fs.latest_week(rows) == [{'week': 6, 'id': 'b'}, {'week': 6, 'id': 'd'}]
    assert fs.latest_week([]) == []


def test_clean_stats_links_players_and_teams(monkeypatch):
    columns = {table: [(f'{table}_col', 'integer')] for table in fs.stats_tables}
    conn = FakeConn({**columns, 'nfl_player_id_link': ID_LINK, 'nfl_team_info': TEAM_LINK})
    monkeypatch.setattr(fs.python.db, 'connect', lambda: conn)
    for name in ('player_stats_week', 'player_stats_season', 'team_stats_week', 'team_stats_season'):
        monkeypatch.setattr(fs, f'get_final_{name}', lambda: None)
    got_columns = []
    def fake_clean(rows):
        return lambda _, cols: got_columns.append(cols) or rows
    monkeypatch.setattr(clean, 'clean_nfl_player_weekly_stats',
                        fake_clean([{'player_id': MAHOMES, 'week': 1}, {'player_id': '00-9999999', 'week': 1},
                                    {'player_id': KELCE, 'week': 0}]))
    monkeypatch.setattr(clean, 'clean_nfl_player_season_stats', fake_clean([{'player_id': KELCE, 'season': 2026}]))
    monkeypatch.setattr(clean, 'clean_nfl_team_weekly_stats',
                        fake_clean([{'team': 'KC', 'week': 1, 'opponent_team': 'LV'}, {'team': 'XYZ', 'week': 1},
                                    {'team': 'LAR', 'week': 0}]))
    monkeypatch.setattr(clean, 'clean_nfl_team_seasonal_stats', fake_clean([{'team': 'LAR', 'season': 2026}]))

    player_week, player_season, team_week, team_season = fs.clean_stats()

    assert len(conn.queries) == 6                                     # all lookups share one connection
    assert got_columns == [{f'{table}_col': 'integer'} for table in fs.stats_tables]
    assert player_week == [{'player_id': str(MAHOMES_ID), 'week': 1}]
    assert player_season == [{'player_id': str(KELCE_ID), 'season': 2026}]
    assert team_week == [{'team_id': str(KC_ID), 'week': 1, 'opponent_team': 'LV'}]
    assert team_season == [{'team_id': str(LAR_ID), 'season': 2026}]


def test_clean_stats_links_by_gsis_only_players_with_an_info_row(monkeypatch):
    conn = FakeConn({**{table: [] for table in fs.stats_tables}, 'nfl_player_id_link': ID_LINK, 'nfl_team_info': TEAM_LINK})
    monkeypatch.setattr(fs.python.db, 'connect', lambda: conn)
    for name in ('player_stats_week', 'player_stats_season', 'team_stats_week', 'team_stats_season'):
        monkeypatch.setattr(fs, f'get_final_{name}', lambda: None)
    for name in ('player_weekly', 'player_season', 'team_weekly', 'team_seasonal'):
        monkeypatch.setattr(clean, f'clean_nfl_{name}_stats', lambda *_: [])

    fs.clean_stats()

    query = ' '.join(next(q for q in conn.queries if 'nfl_player_id_link' in q).split())
    assert query.startswith('select l.gsis_id, l.player_id')          # stat rows carry gsis ids
    assert 'join nfl_player_info' in query                            # a player with no info row fails the whole batch


def test_backfill_posts_every_week_of_one_teams_stats(monkeypatch):
    columns = {'nfl_team_weekly_stats': [('team_id', 'uuid'), ('season', 'integer'), ('week', 'integer'), ('def_sacks', 'numeric')],
               'nfl_team_seasonal_stats': [('team_id', 'uuid'), ('season', 'integer'), ('games', 'integer')]}
    conn = FakeConn({**columns, 'nfl_team_info': TEAM_LINK})
    monkeypatch.setattr(fs.python.db, 'connect', lambda: conn)
    weeks = lambda season: [{'team': 'LA', 'season': season, 'week': w, 'def_sacks': 2.0} for w in (1, 2)] + \
                           [{'team': 'KC', 'season': season, 'week': 1, 'def_sacks': 1.0}]
    monkeypatch.setattr(fs, 'get_final_team_stats_week', weeks)
    monkeypatch.setattr(fs, 'get_final_team_stats_season', lambda season: [{'team': 'LA', 'season': season, 'games': 17},
                                                                           {'team': 'KC', 'season': season, 'games': 17}])
    sent = []
    monkeypatch.setattr(fs, 'send_stats_batch', lambda stats: sent.append(stats) or True)

    assert fs.backfill_team_stats([2024, 2025])

    player_week, player_season, team_week, team_season = sent[0]
    assert player_week == player_season == []
    assert [(r['season'], r['week']) for r in team_week] == [(2024, 1), (2024, 2), (2025, 1), (2025, 2)]
    assert {r['team_id'] for r in team_week + team_season} == {str(LAR_ID)}
    assert team_season == [{'team_id': str(LAR_ID), 'season': 2024, 'games': 17},
                           {'team_id': str(LAR_ID), 'season': 2025, 'games': 17}]

STATS = ([{'player_id': str(MAHOMES_ID), 'week': 1}], [{'player_id': str(MAHOMES_ID), 'season': 2026}],
         [{'team_id': str(KC_ID), 'week': 1}], [{'team_id': str(KC_ID), 'season': 2026}])


def test_send_stats_batch_posts_each_list_to_its_route(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    monkeypatch.setattr(fs, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)

    assert fs.send_stats_batch(STATS)

    tokens, posts = received[0::2], received[1::2]                    # each post fetches its own token first
    assert all(t['path'] == '/service-auth/token' for t in tokens)
    assert [p['path'] for p in posts] == ['/stats/weekly/final/batch', '/stats/season/final/batch',
                                          '/stats/weekly/team/final/batch', '/stats/season/team/final/batch']
    assert [p['body'] for p in posts] == list(STATS)                  # each body is its own bare list
    assert all(p['headers']['Authorization'] == 'Bearer service.jwt' for p in posts)


def test_send_skips_empty_list_but_sends_the_rest(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    monkeypatch.setattr(fs, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
    player_week, _, team_week, team_season = STATS

    assert fs.send_stats_batch((player_week, [], team_week, team_season))

    assert [p['path'] for p in received[1::2]] == ['/stats/weekly/final/batch', '/stats/weekly/team/final/batch',
                                                   '/stats/season/team/final/batch']


def test_send_nothing_skips_request(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setattr(fs, 'SOB_API_URL', url)

    assert fs.send_stats_batch(())
    assert received == []


def test_send_failure_returns_false_but_tries_every_post(monkeypatch):
    handler, received = make_capture_handler(status=500)
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    with run_server(handler) as url:
        monkeypatch.setattr(fs, 'SOB_API_URL', url)
        monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)

        assert not fs.send_stats_batch(STATS)

    assert len(received) == 4                                         # one failed token request per list

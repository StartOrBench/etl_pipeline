"""Player sync tests. nflreadpy and the database are faked."""
import datetime
import json
import pipeline.nfl_players as np
import pipeline.service
from tests.conftest import make_capture_handler, run_server

TEAM_KEYS = {'KC', 'LAR'}


def roster_row(**overrides):
    return {'gsis_id': '00-0033873', 'sleeper_id': '4046', 'espn_id': '3139477', 'fantasy_data_id': '18890',
            'team': 'KC', 'jersey_number': 15, 'football_name': 'Pat', 'first_name': 'Patrick', 'last_name': 'Mahomes',
            'full_name': 'Patrick Mahomes', 'position': 'QB', 'status': 'ACT', 'height': 74, 'weight': 225,
            'birth_date': datetime.date(1995, 9, 17), 'years_exp': 9,
            'headshot_url': 'https://example.com/mahomes.png', 'college': 'Texas Tech', **overrides}


def build(rosters, bios=(), known=()):
    return np.build_player_rows(rosters, list(bios), set(known), TEAM_KEYS)


def test_shape_matches_the_table():
    bios = [{'gsis_id': '00-0033873', 'draft_year': 2017, 'draft_round': 1, 'draft_pick': 10, 'draft_team': 'KC'}]

    assert build([roster_row()], bios) == [{
        'gsis_id': '00-0033873', 'sleeper_id': 4046, 'espn_id': 3139477, 'fantasy_data_id': 18890, 'team_key': 'KC',
        'number': 15, 'first_name': 'Pat', 'last_name': 'Mahomes', 'full_name': 'Patrick Mahomes', 'position': 'QB',
        'pos_category': 'OFF', 'active': True, 'status': 'Active', 'height': '6\'2"', 'weight': 225,
        'birthdate': '1995-09-17', 'experience': 9, 'headshot_url': 'https://example.com/mahomes.png',
        'college': 'Texas Tech', 'draft_yr': 2017, 'draft_rd': 1, 'draft_pick': 10, 'draft_team': 'KC'}]


def test_payload_serializes():
    json.dumps(build([roster_row()]))


def test_missing_values_stay_null():
    row = build([roster_row(sleeper_id=None, espn_id=None, fantasy_data_id=None, jersey_number=None, height=None,
                            birth_date=None, college=None, headshot_url=None)])[0]

    for key in ('sleeper_id', 'espn_id', 'fantasy_data_id', 'number', 'height', 'birthdate', 'college', 'headshot_url',
                'draft_yr', 'draft_rd', 'draft_pick', 'draft_team'):
        assert row[key] is None


def test_first_name_falls_back_when_no_football_name():
    assert build([roster_row(football_name=None)])[0]['first_name'] == 'Patrick'


def test_first_college_only():
    assert build([roster_row(college='California; Butte College')])[0]['college'] == 'California'


def test_new_ol_and_ls_are_skipped():
    rosters = [roster_row(gsis_id='00-1', position='OL'), roster_row(gsis_id='00-2', position='LS'),
               roster_row(gsis_id='00-3', position='DB')]

    assert [row['gsis_id'] for row in build(rosters)] == ['00-3']


def test_known_ol_and_ls_stay_current():
    rosters = [roster_row(gsis_id='00-1', position='OL'), roster_row(gsis_id='00-2', position='LS')]

    assert [row['gsis_id'] for row in build(rosters, known={'00-1', '00-2'})] == ['00-1', '00-2']


def test_rows_with_no_gsis_are_skipped():
    assert build([roster_row(gsis_id=None), roster_row(gsis_id='')]) == []


def test_position_categories():
    for position, category in (('WR', 'OFF'), ('OL', 'OFF'), ('DB', 'DEF'), ('LB', 'DEF'), ('K', 'ST'), ('LS', 'ST')):
        assert build([roster_row(position=position)], known={'00-0033873'})[0]['pos_category'] == category


def test_status_mapping():
    expected = {'ACT': ('Active', True), 'INA': ('Active', True), 'DEV': ('Practice Squad', True),
                'RES': ('Injured Reserve', True), 'PUP': ('PUP', True), 'EXE': ('EXE', True),
                'CUT': ('Inactive', False), 'RET': ('Inactive', False), 'TRD': ('Inactive', False)}
    for status, (stored, active) in expected.items():
        row = build([roster_row(status=status)])[0]
        assert (row['status'], row['active']) == (stored, active), status


def test_team_code_is_renamed():
    assert build([roster_row(team='LA')])[0]['team_key'] == 'LAR'


def test_inactive_player_has_no_team():
    assert build([roster_row(status='CUT')])[0]['team_key'] is None


def test_unknown_team_is_dropped_and_logged(caplog):
    rows = build([roster_row(team='XYZ'), roster_row(gsis_id='00-2')])

    assert [row['gsis_id'] for row in rows] == ['00-2']
    assert 'XYZ' in caplog.text


def test_inactive_player_on_unknown_team_is_kept():
    assert build([roster_row(team='XYZ', status='CUT')])[0]['team_key'] is None


def test_send_posts_a_bare_list_with_a_service_token(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    monkeypatch.setattr(np, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)

    assert np.send_players([{'gsis_id': '00-1'}])

    post = received[-1]
    assert post['path'] == '/players/batch'
    assert post['body'] == [{'gsis_id': '00-1'}]
    assert post['headers']['Authorization'] == 'Bearer service.jwt'


def test_send_nothing_skips_request(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setattr(np, 'SOB_API_URL', url)

    assert np.send_players([])
    assert received == []


def test_send_failure_returns_false(monkeypatch):
    handler, _ = make_capture_handler(status=500)
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    with run_server(handler) as url:
        monkeypatch.setattr(np, 'SOB_API_URL', url)
        monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)

        assert np.send_players([{'gsis_id': '00-1'}]) is False


class FakeFrame:
    def __init__(self, rows):
        self.rows = rows

    def to_dicts(self):
        return self.rows


def test_update_players_sends_the_built_rows(monkeypatch):
    sent = []
    monkeypatch.setattr(np, 'load_known_ids', lambda: (set(), TEAM_KEYS))
    monkeypatch.setattr(np.nfl, 'load_rosters', lambda season: FakeFrame([roster_row()]) if season == np.SEASON else None)
    monkeypatch.setattr(np.nfl, 'load_players', lambda: FakeFrame([]))
    monkeypatch.setattr(np, 'send_players', lambda rows: sent.append(rows) or True)

    assert np.update_players()
    assert [row['gsis_id'] for row in sent[0]] == ['00-0033873']

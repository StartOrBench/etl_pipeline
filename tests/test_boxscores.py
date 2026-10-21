"""Box score poller tests. Sleeper, ESPN and the database are faked; only test_fetching_live hits Sleeper."""
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
import httpx
import pytest
import pipeline.nfl_boxscores as bx
import pipeline.service

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'nfl'
# an hour after the Thursday game in the fixtures kicked off; the next kickoff is Sunday
GAME_NIGHT = datetime(2026, 10, 2, 1, 15, tzinfo=timezone.utc)
MAHOMES, KELCE = 4046, 1466
MAHOMES_ID, KELCE_ID = uuid.uuid4(), uuid.uuid4()
IDS = {MAHOMES: MAHOMES_ID, KELCE: KELCE_ID}
SEA_DEF_ID = uuid.uuid4()
DEF_IDS = {'SEA': SEA_DEF_ID}
# the Seattle D/ST line Sleeper sent for 2026 week 6 (stats trimmed to the ones that matter)
SEA_DST = {'player_id': 'SEA', 'team': 'SEA', 'opponent': 'DEN', 'player': {'position': 'DEF'},
           'stats': {'gp': 1.0, 'sack': 2.0, 'sack_yd': 13.0, 'qb_hit': 4.0, 'pts_allow': 17.0, 'yds_allow': 168.0,
                     'td': 1.0, 'pts_ppr': 3.0, 'def_pass_def': 4.0}}


def scoreboard(n: int) -> dict:
    with open(FIXTURES / f'scoreboard-{n}.json') as f:
        return json.load(f)


def line(player_id, played=True, **stats) -> dict:
    """One raw Sleeper stats entry; Sleeper only sends gp for players who played."""
    return {'player_id': str(player_id), 'stats': ({'gp': 1.0} if played else {}) | stats}


def rows(mahomes_yds=0, kelce_rec=0) -> list[dict]:
    return bx.stat_line([line(MAHOMES, pass_yd=mahomes_yds), line(KELCE, rec=kelce_rec), line('KC', pts_allow=7)],
                        2026, 4)


@pytest.mark.skipif(not os.getenv('SLEEPER_LIVE'), reason='set SLEEPER_LIVE=1 to hit Sleeper')
def test_fetching_live():
    assert all(isinstance(row['player_id'], int) for row in bx.fetch_nfl_boxscores())


def test_stat_line_skips_teams_and_fills_zeros():
    stats = bx.stat_line([line(MAHOMES, pass_yd=312.0, pass_td=3, pts_ppr=26.48), line('KC', pts_allow=7)], 2026, 4)

    assert len(stats) == 1
    row = stats[0]
    assert (row['player_id'], row['season'], row['week']) == (MAHOMES, 2026, 4)
    assert (row['passing_yards'], row['passing_tds']) == (312, 3)
    assert row['fantasy_points_ppr'] == 26.48
    assert row['carries'] == row['fg_made'] == 0


def test_stat_line_skips_players_who_did_not_play():
    stats = bx.stat_line([line(MAHOMES, pass_yd=250), line(KELCE, played=False)], 2026, 4)

    assert [row['player_id'] for row in stats] == [MAHOMES]


def test_stat_line_keys_are_the_live_columns():
    assert list(rows()[0]) == ['player_id', 'season', 'week', 'completions', 'attempts', 'passing_yards', 'passing_tds',
                               'passing_interceptions', 'carries', 'rushing_yards', 'rushing_tds', 'receptions',
                               'targets', 'receiving_yards', 'receiving_tds', 'fumbles_lost_total', 'fg_made', 'fg_att',
                               'fg_missed', 'pat_made', 'pat_att', 'fantasy_points_ppr']


def test_dst_line_maps_the_seattle_sample():
    assert bx.dst_line([SEA_DST], 2026, 6) == [{
        'team': 'SEA', 'season': 2026, 'week': 6, 'opponent_team': 'DEN', 'points_allowed': 17, 'yards_allowed': 168,
        'sacks': 2.0, 'sack_yards': 13, 'qb_hits': 4, 'interceptions': 0, 'fumbles_forced': 0, 'fumble_recoveries': 0,
        'def_tds': 0, 'special_teams_tds': 0, 'safeties': 0, 'blocked_kicks': 0, 'fantasy_points_ppr': 3.0}]


def test_dst_line_skips_players_team_rows_and_teams_that_did_not_play():
    team_row = {**SEA_DST, 'player_id': 'TEAM_SEA', 'player': {'position': 'TEAM'}}
    bye = {**SEA_DST, 'player_id': 'KC', 'stats': {}}

    assert bx.dst_line([line(MAHOMES, pass_yd=250), team_row, bye], 2026, 6) == []


def test_stat_line_skips_dst_rows():
    assert bx.stat_line([SEA_DST], 2026, 6) == []


def test_link_def_ids_swaps_team_and_drops_unknown(caplog):
    rows = bx.dst_line([SEA_DST, {**SEA_DST, 'player_id': 'XYZ'}], 2026, 6)

    with caplog.at_level('INFO'):
        linked = bx.link_def_ids(DEF_IDS, rows)

    assert [list(row)[:2] for row in linked] == [['def_id', 'season']]
    assert linked[0]['def_id'] == str(SEA_DEF_ID) and 'team' not in linked[0]
    assert "unknown abbreviations: ['XYZ']" in caplog.text


def test_diff_unchanged():
    assert bx.fetch_boxscores_diff(rows(100), rows(100)) == []


def test_diff_one_player_changed():
    changed = bx.fetch_boxscores_diff(rows(100, 3), rows(150, 3))

    assert [(row['player_id'], row['passing_yards']) for row in changed] == [(MAHOMES, 150)]


def test_diff_new_player():
    old = rows()[:1]

    assert [row['player_id'] for row in bx.fetch_boxscores_diff(old, rows())] == [KELCE]


def test_diff_tracks_dst_lines_by_team():
    before = rows() + bx.dst_line([SEA_DST], 2026, 6)
    after = rows() + bx.dst_line([{**SEA_DST, 'stats': {**SEA_DST['stats'], 'sack': 3.0}}], 2026, 6)

    assert [(row['team'], row['sacks']) for row in bx.fetch_boxscores_diff(before, after)] == [('SEA', 3.0)]


def test_link_swaps_sleeper_id_for_uuid():
    linked = bx.link_player_ids(IDS, rows() + bx.stat_line([line(9999)], 2026, 4))

    assert [row['player_id'] for row in linked] == [str(MAHOMES_ID), str(KELCE_ID)]


def test_link_rows_links_players_and_dst():
    linked = bx.link_rows(IDS, DEF_IDS, rows() + bx.dst_line([SEA_DST], 2026, 6))

    assert [row.get('player_id', row.get('def_id')) for row in linked] == [str(MAHOMES_ID), str(KELCE_ID),
                                                                            str(SEA_DEF_ID)]


class FakeConn:
    """Stands in for both `with conn:` and `with conn.cursor() as cur:`, answering with nfl_player_id_link rows."""
    def cursor(self):
        return self

    def execute(self, query, params=None):
        self.query = query

    def fetchall(self):
        return list(IDS.items())

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_load_player_ids(monkeypatch):
    monkeypatch.setattr(bx.python.db, 'connect', FakeConn)

    assert bx.load_player_ids() == IDS


def test_load_def_ids(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(bx.python.db, 'connect', lambda: conn)

    bx.load_def_ids()

    assert 'nfl_defenses' in conn.query


class Run:
    """Drives update_nfl_boxscores with fake Sleeper polls and ESPN scoreboards, recording every send and sleep."""

    def __init__(self, polls, scoreboards, send_results=()):
        self.polls = list(polls)
        self.scoreboards = list(scoreboards)
        self.send_results = list(send_results)
        self.sent, self.sleeps = [], 0
        self.clock = GAME_NIGHT

    def fetch(self):
        poll = self.polls.pop(0)
        if isinstance(poll, Exception):
            raise poll
        return poll

    def fetch_sb(self):
        board = self.scoreboards.pop(0) if len(self.scoreboards) > 1 else self.scoreboards[0]
        if isinstance(board, Exception):
            raise board
        return scoreboard(board)

    def send(self, rows):
        self.sent.append(rows)
        return self.send_results.pop(0) if self.send_results else True

    def sleep(self, _):
        self.sleeps += 1

    def __call__(self):
        bx.update_nfl_boxscores(fetch=self.fetch, fetch_sb=self.fetch_sb, send=self.send, sleep=self.sleep,
                                now=lambda: self.clock, ids=IDS, def_ids=DEF_IDS)
        return self


def test_loop_seeds_then_sends_changes_until_final():
    run = Run([rows(100, 3), rows(150, 3), rows(150, 5)], [2, 2, 3])()

    assert [row['player_id'] for row in run.sent[0]] == [str(MAHOMES_ID), str(KELCE_ID)]   # seed every player
    assert [(r['player_id'], r['passing_yards']) for r in run.sent[1]] == [(str(MAHOMES_ID), 150)]
    assert [(r['player_id'], r['receptions']) for r in run.sent[2]] == [(str(KELCE_ID), 5)]
    assert run.polls == [] and run.sleeps == 2                        # exits once the scoreboard is final


def test_loop_sends_dst_lines_linked_to_def_id():
    dst = bx.dst_line([SEA_DST], 2026, 6)
    run = Run([rows(100) + dst, rows(100) + dst], [2, 3])()

    assert [row.get('def_id') for row in run.sent[0]] == [None, None, str(SEA_DEF_ID)]
    assert len(run.sent) == 1                                         # unchanged D/ST line isn't resent


def test_loop_skips_send_when_nothing_changed():
    run = Run([rows(100), rows(100), rows(100)], [2, 2, 3])()

    assert len(run.sent) == 1 and run.polls == []


def test_loop_resends_after_failed_send():
    run = Run([rows(100), rows(150), rows(150), rows(150)], [2, 2, 3], send_results=[True, False])()

    assert run.sent[1] == run.sent[2]                                 # the failed batch is in the next diff


def test_loop_does_not_exit_until_last_lines_are_delivered():
    run = Run([rows(100), rows(150)], [3], send_results=[False, True])()

    assert len(run.sent) == 2 and run.polls == []                     # failed seed retried before stopping


def test_loop_survives_fetch_errors():
    run = Run([rows(100), httpx.ConnectError('down'), rows(150), rows(150)],
              [httpx.ConnectError('espn down'), 2, 3])()

    assert len(run.sent) == 2 and run.polls == []


def test_loop_stops_at_max_runtime():
    run = Run([rows(100)] * 5, [2])
    run.sleep = lambda _: setattr(run, 'clock', run.clock + bx.MAX_RUNTIME / 4)
    run()

    assert len(run.polls) == 1                                        # 4 polls fit in MAX_RUNTIME


def test_send_boxscores_batch(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    monkeypatch.setattr(bx, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
    linked = bx.link_player_ids(IDS, rows(100))

    assert bx.send_boxscores_batch(linked)

    token_request, batch_request = received
    assert token_request['path'] == '/service-auth/token'
    assert batch_request['path'] == '/stats/weekly/live/batch'
    assert batch_request['headers']['Authorization'] == 'Bearer service.jwt'
    assert batch_request['body'] == linked


def test_send_posts_players_and_dst_to_their_routes(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    monkeypatch.setattr(bx, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
    linked = bx.link_rows(IDS, DEF_IDS, rows(100) + bx.dst_line([SEA_DST], 2026, 6))

    assert bx.send_boxscores_batch(linked)

    posts = received[1::2]
    assert [p['path'] for p in posts] == ['/stats/weekly/live/batch', '/stats/weekly/defense/live/batch']
    assert posts[0]['body'] == linked[:2] and posts[1]['body'] == linked[2:]


def test_send_nothing_skips_request(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setattr(bx, 'SOB_API_URL', url)

    assert bx.send_boxscores_batch([])
    assert received == []

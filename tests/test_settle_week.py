"""
The settle_week job: which weeks it asks for, how it reads the answers, and that it never leaks the credentials.
Week selection runs against the real database inside a rolled-back transaction (like test_provider_leagues.py); the
HTTP side talks to a local fake API; the advisory lock uses two real connections.
"""
import hashlib
import hmac
import json
import logging
import threading
import time as time_module
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
import pytest

import pipeline.main
import pipeline.service
import pipeline.settlement as settlement
import python.db
from pipeline.settlement import Target
from conftest import run_server

KEY = 'settle-test-key'
NOW = datetime(2026, 10, 27, 13, 0, tzinfo=timezone.utc)          # Tuesday 9 AM EDT
MONDAY_NIGHT_END = datetime(2026, 10, 27, 4, 15, tzinfo=timezone.utc)   # 8:15 PM ET kickoff + 4 h
SEASON = 2090


# ---- a fake API --------------------------------------------------------------------------------

def make_api(settle_status=200, settle_body=None, delay=0.0):
    """A handler recording requests; /service-auth/token answers like the real one, the settle path as configured."""
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            received.append({'path': self.path, 'headers': dict(self.headers), 'body': json.loads(raw) if raw else None})
            if self.path == '/service-auth/token':
                status, body = 200, {'token': 'service.jwt', 'expiresInMs': 300000}
            else:
                if delay:
                    time_module.sleep(delay)
                status, body = settle_status, settle_body if settle_body is not None else {'settled': [], 'skipped': []}
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            try:
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    return Handler, received


@pytest.fixture
def api(monkeypatch):
    """Factory: api(status, body) -> received requests. Points the job at the fake server for the test's lifetime."""
    stack = []

    def start(settle_status=200, settle_body=None, delay=0.0):
        handler, received = make_api(settle_status, settle_body, delay)
        ctx = run_server(handler)
        url = ctx.__enter__()
        stack.append(ctx)
        monkeypatch.setenv('STATS_SERVICE_KEY', KEY)
        monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
        return received

    yield start
    for ctx in stack:
        ctx.__exit__(None, None, None)


def settle_requests(received):
    return [r for r in received if r['path'] == settlement.settle_url]


# ---- week selection (real database, rolled back) --------------------------------------------------

@pytest.fixture
def cur():
    conn = python.db.connect()
    with conn:
        with conn.transaction(force_rollback=True):
            with conn.cursor() as cur:
                yield cur


def league(cur, external_id, current_week, status='IN_SEASON', provider='SOB', season=SEASON):
    cur.execute('''insert into fantasy_leagues (external_id, provider, season, league_name, visibility, join_policy,
                                                roster_size, num_teams, league_rules, status, current_week)
                   values (%s, %s, %s, 'settle test', 'PRIVATE', 'OPEN', 15, 2, '{}'::jsonb, %s, %s)''',
                (external_id, provider, season, status, current_week))


_game_id = [9_000_000]


def game(cur, week, state='post', status='STATUS_FINAL', kickoff=None, season=SEASON):
    _game_id[0] += 1
    cur.execute('''insert into nfl_scoreboard (gameid, season, week, game_datetime, game_state, game_status, period,
                                               gameclock, home_team, home_score, away_team, away_score)
                   values (%s, %s, %s, %s, %s, %s, 4, '0:00', 'KC', 0, 'DEN', 0)''',
                (_game_id[0], season, week, kickoff or datetime(2026, 9, 1, 17, tzinfo=timezone.utc) + timedelta(weeks=week),
                 state, status))


def ours(targets):
    return [t for t in targets if t.season == SEASON]


def test_catches_every_stuck_league_up_in_order_to_the_latest_final_week(cur):
    league(cur, -90001, 5)
    league(cur, -90002, 7)
    for week in (5, 6, 7, 8):
        game(cur, week)
    game(cur, 9, state='pre', status='STATUS_SCHEDULED')

    targets = ours(settlement.plan_weeks(cur))

    assert [(t.season, t.week) for t in targets] == [(SEASON, 5), (SEASON, 6), (SEASON, 7), (SEASON, 8)]


def test_a_weeks_end_is_its_last_kickoff_plus_the_game_length(cur):
    league(cur, -90003, 5)
    last = datetime(2026, 10, 27, 0, 15, tzinfo=timezone.utc)
    game(cur, 5, kickoff=datetime(2026, 10, 22, 0, 20, tzinfo=timezone.utc))
    game(cur, 5, kickoff=last)

    (target,) = ours(settlement.plan_weeks(cur))

    assert target.last_game_end == last + settlement.GAME_LENGTH


@pytest.mark.parametrize('weeks_final', [[], [3]])
def test_no_fully_final_week_at_or_after_the_oldest_league_means_nothing_to_send(cur, weeks_final):
    league(cur, -90004, 5)
    game(cur, 5, state='in', status='STATUS_IN_PROGRESS')
    for week in weeks_final:
        game(cur, week)

    assert ours(settlement.plan_weeks(cur)) == []


def test_a_postponed_game_keeps_its_week_from_counting_as_final(cur):
    league(cur, -90005, 5)
    game(cur, 5)
    game(cur, 5, state='post', status='STATUS_POSTPONED')

    assert ours(settlement.plan_weeks(cur)) == []


@pytest.mark.parametrize('status, provider', [('DRAFT_COMPLETE', 'SOB'), ('REGULAR_SEASON_COMPLETE', 'SOB'),
                                              ('IN_SEASON', 'sleeper')])
def test_leagues_that_are_not_waiting_on_a_week_are_ignored(cur, status, provider):
    league(cur, -90006, 5, status=status, provider=provider)
    game(cur, 5)

    assert ours(settlement.plan_weeks(cur)) == []


# ---- the request and the answers ----------------------------------------------------------------

TARGET = Target(SEASON, 8, MONDAY_NIGHT_END)


def test_sends_a_signed_token_exchange_then_the_settle_post_with_the_bearer_token(api):
    received = api()

    assert settlement.settle_targets([TARGET], NOW) == 0

    token_request, settle = received
    assert token_request['path'] == '/service-auth/token'
    timestamp = token_request['body']['timestamp']
    assert token_request['body']['signature'] == hmac.new(KEY.encode(), str(timestamp).encode(), hashlib.sha256).hexdigest()
    assert settle['path'] == '/fantasy/leagues/weekly/settle'
    assert settle['headers']['Authorization'] == 'Bearer service.jwt'
    assert settle['body'] == {'season': SEASON, 'week': 8}


def test_weeks_are_sent_in_order(api):
    received = api()

    settlement.settle_targets([Target(SEASON, w, MONDAY_NIGHT_END) for w in (5, 6, 7)], NOW)

    assert [r['body']['week'] for r in settle_requests(received)] == [5, 6, 7]


def body(settled=(), skipped=()):
    return {'settled': [{'leagueId': i, 'week': 8, 'newCurrentWeek': 9, 'leagueStatus': 'IN_SEASON'} for i in settled],
            'skipped': [{'leagueId': i, 'reason': r} for i, r in skipped]}


def test_settled_leagues_exit_zero(api):
    api(settle_body=body(settled=[1, 2]))
    assert settlement.settle_targets([TARGET], NOW) == 0


@pytest.mark.parametrize('reason', ['GAMES_NOT_FINAL', 'STATS_NOT_FINAL'])
def test_an_expected_skip_within_the_grace_window_exits_zero(api, reason):
    api(settle_body=body(skipped=[(3, reason)]))
    assert settlement.settle_targets([TARGET], NOW) == 0                 # 9 AM Tuesday, last game ended ~8 h ago


@pytest.mark.parametrize('reason', ['GAMES_NOT_FINAL', 'STATS_NOT_FINAL'])
def test_the_same_skip_beyond_the_grace_window_exits_non_zero(api, reason):
    api(settle_body=body(skipped=[(3, reason)]))
    wednesday = NOW + timedelta(days=1)                                  # ~32 h after the last game, grace is 30 h
    assert settlement.settle_targets([TARGET], wednesday) == 1


def test_the_grace_window_is_configurable(api, monkeypatch):
    api(settle_body=body(skipped=[(3, 'STATS_NOT_FINAL')]))
    wednesday = NOW + timedelta(days=1)
    monkeypatch.setenv('SETTLE_GRACE_HOURS', '48')
    assert settlement.settle_targets([TARGET], wednesday) == 0
    monkeypatch.setenv('SETTLE_GRACE_HOURS', '2')
    assert settlement.settle_targets([TARGET], NOW) == 1


def test_a_skip_for_a_week_with_unknown_end_is_never_waved_through(api):
    api(settle_body=body(skipped=[(3, 'GAMES_NOT_FINAL')]))
    assert settlement.settle_targets([Target(SEASON, 8, None)], NOW) == 1


@pytest.mark.parametrize('reason', ['ERROR', 'SOMETHING_NEW', ''])
def test_error_and_unknown_reasons_exit_non_zero(api, reason):
    api(settle_body=body(skipped=[(3, reason)]))
    assert settlement.settle_targets([TARGET], NOW) == 1


@pytest.mark.parametrize('raw', [b'not json', b'[]', b'{"settled": 1, "skipped": []}',
                                 b'{"settled": [], "skipped": [{"reason": "ERROR"}]}',
                                 b'{"settled": [], "skipped": [{"leagueId": 1}]}'])
def test_a_malformed_body_exits_non_zero(api, raw):
    api(settle_body=raw)
    assert settlement.settle_targets([TARGET], NOW) == 1


@pytest.mark.parametrize('status', [400, 401, 403, 500, 503])
def test_a_non_2xx_status_exits_non_zero_and_stops(api, status):
    received = api(settle_status=status, settle_body={'error': 'nope'})

    assert settlement.settle_targets([Target(SEASON, 5, None), Target(SEASON, 6, None)], NOW) == 1
    assert len(settle_requests(received)) == 1


def test_a_timeout_exits_non_zero(api, monkeypatch):
    api(delay=1.0)
    monkeypatch.setattr(settlement, 'REQUEST_TIMEOUT', 0.2)
    assert settlement.settle_targets([TARGET], NOW) == 1


def test_a_missing_service_key_exits_non_zero_and_sends_nothing(api, monkeypatch):
    received = api()
    monkeypatch.delenv('STATS_SERVICE_KEY')

    assert settlement.settle_targets([TARGET], NOW) == 1
    assert received == []


def test_one_leagues_error_does_not_stop_the_later_weeks(api):
    received = api(settle_body=body(skipped=[(3, 'ERROR')]))

    assert settlement.settle_targets([Target(SEASON, 5, None), Target(SEASON, 6, None)], NOW) == 1
    assert len(settle_requests(received)) == 2


# ---- the whole job: https rule, lock, exit status --------------------------------------------------

def test_a_non_local_http_api_url_is_refused_before_anything_is_sent(monkeypatch, caplog):
    monkeypatch.setenv('STATS_SERVICE_KEY', KEY)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', 'http://api.example.com')
    monkeypatch.setattr(settlement, 'plan_weeks', lambda cur: pytest.fail('must not even plan'))
    monkeypatch.setattr(python.db, 'connect', lambda *a, **k: pytest.fail('must not even connect'))

    assert settlement.settle_week(NOW) == 1


@pytest.mark.parametrize('url, safe', [('https://api.example.com', True), ('http://localhost:8080', True),
                                       ('http://127.0.0.1:8080', True), ('http://api.example.com', False),
                                       ('ftp://localhost', False), ('localhost:8080', False)])
def test_api_url_rule(url, safe):
    assert settlement.api_url_is_safe(url) is safe


def test_a_second_run_exits_zero_without_sending_while_the_lock_is_held(api, monkeypatch):
    received = api()
    monkeypatch.setattr(settlement, 'plan_weeks', lambda cur: pytest.fail('a second run must not plan'))
    holder = python.db.connect()                      # a separate, committed connection holding the lock
    try:
        assert holder.execute('select pg_try_advisory_lock(%s)', (settlement.SETTLE_LOCK_ID,)).fetchone()[0]

        assert settlement.settle_week(NOW) == 0
    finally:
        holder.execute('select pg_advisory_unlock(%s)', (settlement.SETTLE_LOCK_ID,))
        holder.close()
    assert received == []


def lock_is_free():
    other = python.db.connect()
    try:
        got = other.execute('select pg_try_advisory_lock(%s)', (settlement.SETTLE_LOCK_ID,)).fetchone()[0]
        if got:
            other.execute('select pg_advisory_unlock(%s)', (settlement.SETTLE_LOCK_ID,))
        return got
    finally:
        other.close()


def test_the_lock_is_released_after_a_failing_run_and_after_a_clean_one(api, monkeypatch):
    api()
    monkeypatch.setattr(settlement, 'plan_weeks', lambda cur: [TARGET])
    monkeypatch.delenv('STATS_SERVICE_KEY')

    assert settlement.settle_week(NOW) == 1
    assert lock_is_free()

    monkeypatch.setattr(settlement, 'plan_weeks', lambda cur: [])
    assert settlement.settle_week(NOW) == 0
    assert lock_is_free()


def test_nothing_to_settle_sends_nothing_and_exits_zero(api, monkeypatch):
    received = api()
    monkeypatch.setattr(settlement, 'plan_weeks', lambda cur: [])

    assert settlement.settle_week(NOW) == 0
    assert received == []


def test_the_process_exit_status_is_the_jobs_return_value(monkeypatch):
    monkeypatch.setattr('sys.argv', ['pipeline.main', 'settle_week'])
    monkeypatch.setattr(settlement, 'settle_week', lambda: 3)

    with pytest.raises(SystemExit) as exit_info:
        pipeline.main.main()

    assert exit_info.value.code == 3


# ---- secrets never reach logs or output ------------------------------------------------------------

@pytest.mark.parametrize('settle_status, settle_body', [(200, body(settled=[1])), (200, body(skipped=[(2, 'ERROR')])),
                                                        (500, {'error': 'the key is settle-test-key'})])
def test_no_secret_appears_in_logs_or_output(api, monkeypatch, caplog, capsys, settle_status, settle_body):
    received = api(settle_status=settle_status, settle_body=settle_body)
    monkeypatch.setattr(settlement, 'plan_weeks', lambda cur: [TARGET])
    caplog.set_level(logging.DEBUG)

    settlement.settle_week(NOW)

    token_request = received[0]
    signature = token_request['body']['signature']
    out = capsys.readouterr()
    everything = caplog.text + out.out + out.err
    for secret in (KEY, 'service.jwt', signature, 'Authorization', 'Bearer'):
        assert secret not in everything
    assert 'the key is' not in everything                     # response bodies are never logged

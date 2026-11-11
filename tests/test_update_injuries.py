"""update_injuries and its pipeline pieces: resolve_injuries (ESPN id -> our UUID) and send_injuries_batch."""
import os
import uuid
import pytest
import pipeline.injuries as inj
import pipeline.service
from tests.conftest import make_capture_handler, run_server

ROW_KEYS = {'injury_id', 'player_id', 'status', 'shortNews', 'longNews', 'source'}
P1, P2 = str(uuid.uuid4()), str(uuid.uuid4())


def row(injury_id, espn_id, status='Questionable'):
    """An injury row as get_injuries emits it: player_id still holds the ESPN id."""
    return {'injury_id': injury_id, 'player_id': espn_id, 'status': status,
            'shortNews': f'short {injury_id}', 'longNews': f'long {injury_id}', 'source': 'RotoWire'}


class FakeCursor:
    """Answers the nfl_player_id_link query with (espn_id, player_id) pairs."""
    def __init__(self, links):
        self.links = links
        self.executed = []

    def execute(self, query, params=None):
        self.executed.append((query, params))

    def fetchall(self):
        wanted = set(self.executed[-1][1][0])
        return [(espn_id, pid) for espn_id, pid in self.links if espn_id in wanted]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, cur):
        self.cur = cur

    def cursor(self):
        return self.cur

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def db(monkeypatch):
    """Patch python.db.connect with a fake whose link table is [(4569609, P1), (100, P2)]. Yields the cursor."""
    cur = FakeCursor([(4569609, P1), (100, P2)])
    monkeypatch.setattr(inj.python.db, 'connect', lambda: FakeConn(cur))
    return cur


# resolve_injuries

def test_resolve_swaps_espn_id_for_uuid(db):
    assert inj.resolve_injuries([row('1', 4569609)]) == [{**row('1', 4569609), 'player_id': P1}]


def test_resolve_keeps_every_other_field(db):
    out = inj.resolve_injuries([row('1', 100, status='Out')])[0]
    assert set(out) == ROW_KEYS
    assert (out['injury_id'], out['status'], out['source']) == ('1', 'Out', 'RotoWire')


def test_resolve_drops_untracked_players(db):
    rows = inj.resolve_injuries([row('1', 4569609), row('2', 555), row('3', 100)])
    assert [(r['injury_id'], r['player_id']) for r in rows] == [('1', P1), ('3', P2)]


def test_resolve_queries_deduped_sorted_ids(db):
    inj.resolve_injuries([row('1', 100), row('2', 4569609), row('3', 100)])
    assert len(db.executed) == 1
    query, params = db.executed[0]
    assert 'nfl_player_id_link' in query
    assert params == ([100, 4569609],)


def test_resolve_player_with_two_injuries(db):
    rows = inj.resolve_injuries([row('1', 100), row('2', 100)])
    assert [r['player_id'] for r in rows] == [P2, P2]


def test_resolve_empty(db):
    assert inj.resolve_injuries([]) == []


# send_injuries_batch

def test_send_posts_rows_with_service_token(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    monkeypatch.setattr(inj, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
    rows = [{**row('1', 0), 'player_id': P1}]

    assert inj.send_injuries_batch(rows) is True

    post = received[-1]
    assert post['method'] == 'POST'
    assert post['path'] == '/injuries/batch'
    assert post['body'] == rows
    assert post['headers']['Authorization'] == 'Bearer service.jwt'


def test_send_nothing_skips_request(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setattr(inj, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)

    assert inj.send_injuries_batch([]) is True
    assert received == []


def test_send_failure_returns_false(monkeypatch, caplog):
    handler, _ = make_capture_handler(status=500)
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    with run_server(handler) as url:
        monkeypatch.setattr(inj, 'SOB_API_URL', url)
        monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
        assert inj.send_injuries_batch([row('1', 0)]) is False
    assert 'injuries batch' in caplog.text


def test_send_without_service_key_returns_false(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.delenv('STATS_SERVICE_KEY', raising=False)
    monkeypatch.setattr(inj, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)

    assert inj.send_injuries_batch([row('1', 0)]) is False
    assert received == []


# update_injuries

def test_update_chains_fetch_resolve_send(monkeypatch):
    fetched = [row('1', 4569609)]
    resolved = [{**fetched[0], 'player_id': P1}]
    calls = []
    monkeypatch.setattr(inj, 'get_injuries', lambda: calls.append('get') or fetched)
    monkeypatch.setattr(inj, 'resolve_injuries', lambda rows: calls.append(('resolve', rows)) or resolved)
    monkeypatch.setattr(inj, 'send_injuries_batch', lambda rows: calls.append(('send', rows)) or True)

    assert inj.update_injuries() is True

    assert calls == ['get', ('resolve', fetched), ('send', resolved)]


def test_update_reports_send_failure(monkeypatch):
    monkeypatch.setattr(inj, 'get_injuries', lambda: [row('1', 4569609)])
    monkeypatch.setattr(inj, 'resolve_injuries', lambda rows: rows)
    monkeypatch.setattr(inj, 'send_injuries_batch', lambda rows: False)

    assert inj.update_injuries() is False


def test_update_end_to_end_with_fakes(monkeypatch, db, token_server):
    """Real resolve + send, fake ESPN fetch and DB: the POSTed body carries our UUIDs only."""
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    monkeypatch.setattr(inj, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
    monkeypatch.setattr(inj, 'get_injuries', lambda: [row('1', 4569609), row('2', 555)])

    inj.update_injuries()

    batch = [r for r in received if r['path'] == '/injuries/batch']
    assert len(batch) == 1
    assert batch[0]['body'] == [{**row('1', 4569609), 'player_id': P1}]


def test_update_propagates_fetch_error(monkeypatch):
    def boom():
        raise RuntimeError('espn down')
    sent = []
    monkeypatch.setattr(inj, 'get_injuries', boom)
    monkeypatch.setattr(inj, 'send_injuries_batch', lambda rows: sent.extend(rows) or True)

    with pytest.raises(RuntimeError):
        inj.update_injuries()
    assert sent == []


@pytest.mark.skipif(not os.getenv('ESPN_LIVE'), reason='set ESPN_LIVE=1 to hit ESPN and the real database')
def test_live_resolve_against_db():
    rows = inj.resolve_injuries(inj.get_injuries())
    assert rows
    assert all(set(r) == ROW_KEYS for r in rows)
    assert all(isinstance(r['player_id'], str) and uuid.UUID(r['player_id']) for r in rows)

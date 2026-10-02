"""The pipeline's batch POSTs must carry a SERVICE token from /service-auth/token, never a static user token."""
import hashlib
import hmac
import pytest
import pipeline.service
import pipeline.thirdpartyfantasy as tpf

KEY = 'test-service-key'


@pytest.fixture
def api(monkeypatch, token_server):
    """Points the pipeline at a fake API. Yields the list of requests it received."""
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', KEY)
    monkeypatch.setattr(tpf, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
    return received


def assert_signed_token_request(request):
    assert request['path'] == '/service-auth/token'
    timestamp = request['body']['timestamp']
    expected = hmac.new(KEY.encode(), str(timestamp).encode(), hashlib.sha256).hexdigest()
    assert request['body']['signature'] == expected


@pytest.mark.parametrize('send, path', [
    (tpf.send_rosters_batch, '/fantasy/rosters/batch'),
    (tpf.send_standings_batch, '/fantasy/teams/standings/batch'),
])
def test_batch_uses_service_token(api, send, path):
    assert send([{'x': 1}])

    token_request, batch_request = api
    assert_signed_token_request(token_request)
    assert batch_request['path'] == path
    assert batch_request['headers']['Authorization'] == 'Bearer service.jwt'


def test_missing_key_sends_nothing(api, monkeypatch):
    monkeypatch.delenv('STATS_SERVICE_KEY')

    assert not tpf.send_rosters_batch([{'x': 1}])
    assert api == []

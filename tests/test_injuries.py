import os
import pytest
import python.espn_fetch_clean as espn
from python.espn_fetch_clean import get_injuries, get_id_from_link, INJURY_URL

INJURY_KEYS = {'injury_id', 'espn_player_id', 'status', 'shortNews', 'longNews', 'source'}


def injury(injury_id, player_id, status='Questionable', source='RotoWire'):
    """One entry of team['injuries'], trimmed to the fields get_injuries reads (shape taken from the live API)."""
    return {
        'id': injury_id,
        'status': status,
        'shortComment': f'short {injury_id}',
        'longComment': f'long {injury_id}',
        'date': '2026-11-11T02:09Z',
        'athlete': {
            'displayName': f'Player {player_id}',
            'links': [
                {'rel': ['playercard', 'desktop', 'athlete'],
                 'href': f'https://www.espn.com/nfl/player/_/id/{player_id}/some-name'},
                {'rel': ['stats', 'desktop', 'athlete'],
                 'href': f'https://www.espn.com/nfl/player/stats/_/id/{player_id}/some-name'},
            ],
            'notes': {'items': [{'id': injury_id, 'type': 'news', 'source': source}]},
        },
    }


def payload(*teams):
    """teams: (team_id, [injury, ...]) pairs, wrapped in the top-level response."""
    return {
        'timestamp': '2026-11-11T02:10Z',
        'status': 'success',
        'season': {'year': 2026, 'type': 2},
        'injuries': [{'id': tid, 'displayName': f'Team {tid}', 'injuries': inj} for tid, inj in teams],
    }


class FakeResponse:
    def __init__(self, status_code, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


@pytest.fixture
def fake_get(monkeypatch):
    """Patch httpx.get inside espn_fetch_clean. Call with (status, body); returns the list of requested URLs."""
    calls = []

    def install(status, body=None):
        def get(url, *args, **kwargs):
            calls.append(url)
            return FakeResponse(status, body)
        monkeypatch.setattr(espn.httpx, 'get', get)
        return calls
    return install


# get_id_from_link

def test_id_from_playercard_link():
    assert get_id_from_link('https://www.espn.com/nfl/player/_/id/4569609/evan-hull') == 4569609


def test_id_from_link_ignores_digits_in_slug():
    # first number in the URL is the id; a slug like "a-j-brown-2" mustn't win
    assert get_id_from_link('https://www.espn.com/nfl/player/_/id/4047646/a-j-brown-2') == 4047646


# get_injuries

def test_hits_injury_url(fake_get):
    calls = fake_get(200, payload())
    get_injuries()
    assert calls == [INJURY_URL]


def test_empty_league_returns_empty(fake_get):
    fake_get(200, payload())
    assert get_injuries() == []


def test_single_injury_maps_fields(fake_get):
    fake_get(200, payload(('22', [injury('647090', 4569609, status='Out', source='RotoWire')])))
    assert get_injuries() == [{
        'injury_id': '647090',
        'espn_player_id': 4569609,
        'status': 'Out',
        'shortNews': 'short 647090',
        'longNews': 'long 647090',
        'source': 'RotoWire',
    }]


def test_flattens_every_injury_on_every_team(fake_get):
    fake_get(200, payload(
        ('22', [injury('1', 100), injury('2', 200)]),
        ('1', [injury('3', 300)]),
        ('2', []),
    ))
    rows = get_injuries()
    assert [r['injury_id'] for r in rows] == ['1', '2', '3']
    assert [r['espn_player_id'] for r in rows] == [100, 200, 300]
    assert all(set(r) == INJURY_KEYS for r in rows)


def test_player_id_comes_from_first_link(fake_get):
    inj = injury('1', 100)
    inj['athlete']['links'][1]['href'] = 'https://www.espn.com/nfl/player/stats/_/id/999/other'
    fake_get(200, payload(('22', [inj])))
    assert get_injuries()[0]['espn_player_id'] == 100


@pytest.mark.parametrize('status', [404, 500, 503])
def test_non_200_raises_and_logs(fake_get, caplog, status):
    fake_get(status)
    with pytest.raises(Exception):
        get_injuries()
    assert str(status) in caplog.text


@pytest.mark.skipif(not os.getenv('ESPN_LIVE'), reason='set ESPN_LIVE=1 to hit the real injuries endpoint')
def test_live_endpoint():
    rows = get_injuries()
    assert rows
    assert all(set(r) == INJURY_KEYS for r in rows)
    assert all(isinstance(r['espn_player_id'], int) for r in rows)

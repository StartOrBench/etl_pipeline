"""Scoreboard poller tests. Everything runs from the saved ESPN fixtures; only test_fetching_live hits ESPN."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx
import pytest
import pipeline.nfl_scoreboard as sb
import pipeline.service

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'nfl'
STATS_URL = 'https://site.web.api.espn.com/apis/site/v2/sports/football/nfl/summary?event={}'
ROW_KEYS = {'gameid', 'season', 'week', 'game_datetime', 'game_state', 'game_status', 'period', 'gameclock',
            'home_team', 'home_score', 'away_team', 'away_score'}
# an hour after the Thursday game in the fixtures kicked off; the next kickoff is Sunday
GAME_NIGHT = datetime(2026, 10, 2, 1, 15, tzinfo=timezone.utc)


def scoreboard(n: int) -> dict:
    with open(FIXTURES / f'scoreboard-{n}.json') as f:
        return json.load(f)


@pytest.mark.skipif(not os.getenv('ESPN_LIVE'), reason='set ESPN_LIVE=1 to hit ESPN')
def test_fetching_live():
    live = sb.fetch_scoreboard()
    stats_r = httpx.get(STATS_URL.format(live['events'][0]['id']))
    assert stats_r.status_code == 200


def test_scoreboard_one_game_diff():
    game_data = sb.fetch_scoreboard_diff(scoreboard(1), scoreboard(2))

    assert len(game_data) == 1
    assert all(set(row) == ROW_KEYS for row in game_data)
    assert (game_data[0]['home_team'], game_data[0]['home_score'], game_data[0]['away_score']) == ('CLE', 21, 16)


def test_scoreboard_two_game_diff():
    assert len(sb.fetch_scoreboard_diff(scoreboard(2), scoreboard(4))) == 2


def test_scoreboard_three_game_seperated_ids_diff():
    assert len(sb.fetch_scoreboard_diff(scoreboard(2), scoreboard(5))) == 3


def test_game_row_uses_our_team_codes():
    rows = [sb.game_row(event) for event in scoreboard(1)['events']]
    teams = {row['home_team'] for row in rows} | {row['away_team'] for row in rows}

    assert 'WAS' in teams and 'WSH' not in teams                      # the fixtures have ESPN's WSH


def test_should_keep_polling():
    assert sb.should_keep_polling(scoreboard(2), GAME_NIGHT)          # game 0 is live
    assert not sb.should_keep_polling(scoreboard(3), GAME_NIGHT)      # game 0 is final, next kickoff is days away
    sunday = datetime(2026, 10, 4, 13, 20, tzinfo=timezone.utc)
    assert sb.should_keep_polling(scoreboard(3), sunday)              # 10 minutes before the 13:30 kickoff


class Run:
    """Drives update_nfl_scoreboard with fixtures instead of ESPN, recording every send and sleep."""

    def __init__(self, polls, send_results=()):
        self.polls = list(polls)
        self.send_results = list(send_results)
        self.sent, self.sleeps = [], 0
        self.clock = GAME_NIGHT

    def fetch(self):
        poll = self.polls.pop(0)
        if isinstance(poll, Exception):
            raise poll
        return scoreboard(poll)

    def send(self, rows):
        self.sent.append(rows)
        return self.send_results.pop(0) if self.send_results else True

    def sleep(self, _):
        self.sleeps += 1

    def __call__(self):
        sb.update_nfl_scoreboard(fetch=self.fetch, send=self.send, sleep=self.sleep, now=lambda: self.clock)
        return self


def test_loop_seeds_then_sends_changes_until_final():
    run = Run([1, 2, 3])()

    assert len(run.sent[0]) == 16                                     # first poll seeds every game
    assert [row['gameclock'] for row in run.sent[1]] == ['8:45']      # then only the live game
    final = {row['gameid']: row for row in run.sent[2]}['401872964']
    assert final['game_state'] == 'post' and (final['home_score'], final['away_score']) == (27, 24)
    assert run.polls == [] and run.sleeps == 2                        # exits right after the final, no sleep


def test_loop_resends_after_failed_send():
    run = Run([1, 2, 2, 3], send_results=[True, False])()

    assert run.sent[1] == run.sent[2]                                 # the failed batch is in the next diff


def test_loop_does_not_exit_until_final_is_delivered():
    run = Run([1, 3, 3], send_results=[True, False])()

    assert run.sent[1] == run.sent[2] and run.polls == []


def test_loop_survives_fetch_error():
    run = Run([1, httpx.ConnectError('down'), 2, 3])()

    assert len(run.sent) == 3


def test_loop_stops_at_max_runtime():
    run = Run([2] * 5)
    run.sleep = lambda _: setattr(run, 'clock', run.clock + sb.MAX_RUNTIME / 4)
    run()

    assert len(run.polls) == 1                                        # 4 polls fit in MAX_RUNTIME


def test_send_scoreboard_batch(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setenv('STATS_SERVICE_KEY', 'test-service-key')
    monkeypatch.setattr(sb, 'SOB_API_URL', url)
    monkeypatch.setattr(pipeline.service, 'SOB_API_URL', url)
    rows = sb.fetch_scoreboard_diff(scoreboard(1), scoreboard(2))

    assert sb.send_scoreboard_batch(rows)

    token_request, batch_request = received
    assert token_request['path'] == '/service-auth/token'
    assert batch_request['path'] == '/nfl/scoreboard/batch'
    assert batch_request['headers']['Authorization'] == 'Bearer service.jwt'
    assert batch_request['body'] == rows


def test_send_nothing_skips_request(monkeypatch, token_server):
    url, received = token_server
    monkeypatch.setattr(sb, 'SOB_API_URL', url)

    assert sb.send_scoreboard_batch([])
    assert received == []

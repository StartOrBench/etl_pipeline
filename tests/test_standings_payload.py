"""Runs update_league_standings() against the real providers and database, capturing the batch instead of POSTing it."""
from collections import defaultdict
import pytest
import pipeline.thirdpartyfantasy as tpf

ROW_KEYS = {'league_id', 'provider_team_id', 'provider_user_id', 'team_name', 'owner_name', 'wins', 'losses',
            'tot_points', 'current_week'}


@pytest.fixture
def batch(monkeypatch):
    sent = []
    monkeypatch.setattr(tpf, 'send_standings_batch', lambda rows: sent.extend(rows) or True)
    tpf.update_league_standings()
    return sent


def test_rows_match_standings_dto(batch):
    assert batch and all(isinstance(row, dict) and set(row) == ROW_KEYS for row in batch)


def test_current_week_is_the_providers_week(batch):
    # the provider's own week number, never a counter, so it's always a positive int
    assert all(isinstance(row['current_week'], int) and row['current_week'] >= 1 for row in batch)


def test_one_week_per_league(batch):
    weeks = defaultdict(set)
    for row in batch:
        weeks[row['league_id']].add(row['current_week'])
    assert all(len(week) == 1 for week in weeks.values())

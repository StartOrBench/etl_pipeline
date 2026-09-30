"""Runs update_rosters() against the real providers and database, capturing the batch instead of POSTing it."""
import uuid
import pytest
import python.db
import pipeline.thirdpartyfantasy as tpf

ROW_KEYS = {'roster_id', 'player_id', 'def_id', 'is_starter'}


@pytest.fixture
def batch(monkeypatch):
    sent = []
    monkeypatch.setattr(tpf, 'send_rosters_batch', lambda rows: sent.extend(rows) or True)
    tpf.update_rosters()
    return sent


def test_rows_match_insert_columns(batch):
    assert batch and all(isinstance(row, dict) and set(row) == ROW_KEYS for row in batch)


def test_exactly_one_of_player_or_defense(batch):
    assert all((row['player_id'] is None) != (row['def_id'] is None) for row in batch)


def test_ids_are_uuid_strings(batch):
    for row in batch:
        for value in (row['roster_id'], row['player_id'] or row['def_id']):
            assert isinstance(value, str) and uuid.UUID(value)


def test_roster_ids_exist(batch):
    conn = python.db.connect()
    with conn:
        with conn.cursor() as cur:
            cur.execute('select user_team_id from fantasy_team_info')
            known = {str(row[0]) for row in cur.fetchall()}
    assert {row['roster_id'] for row in batch} <= known


def test_roster_rows_stringifies_and_skips_unknown_teams():
    roster, player = uuid.uuid4(), uuid.uuid4()
    rows = [{'provider_team_id': 3, 'player_id': player, 'def_id': None, 'is_starter': True},
            {'provider_team_id': 99, 'player_id': uuid.uuid4(), 'def_id': None, 'is_starter': False}]
    assert tpf.roster_rows({3: roster}, rows) == [
        {'roster_id': str(roster), 'player_id': str(player), 'def_id': None, 'is_starter': True}]

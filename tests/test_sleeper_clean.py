import json
from pathlib import Path
import pandas as pd
import pytest
from python.sleeper_clean import clean_sleeper_league

SLEEPER_JSON = Path(__file__).resolve().parent / 'fixtures' / 'sleeper'
LEAGUE_ID = '1319076337654202368'
ROSTERS = SLEEPER_JSON / f'league_{LEAGUE_ID}_rosters_response.json'
TEAM_INFO = SLEEPER_JSON / f'league_{LEAGUE_ID}_team_info.json'

ROSTER_KEYS = {'external_id', 'provider_team_id', 'provider_user_id', 'player_id', 'is_starter'}
TEAM_INFO_KEYS = {'provider_user_id', 'provider_team_id', 'display_name', 'fpts', 'wins', 'losses', 'team_name'}


def load(path):
    with open(path) as f:
        return json.load(f)


def stringify(records):
    """pd.read_json parses Sleeper's string ids into ints; compare values without that dtype noise."""
    return [{k: str(v) for k, v in row.items()} for row in records]


def test_clean_sleeper_league_returns_records():
    rosters, team_info = clean_sleeper_league(load(ROSTERS), load(TEAM_INFO))

    assert rosters and all(isinstance(row, dict) for row in rosters)
    assert team_info and all(isinstance(row, dict) for row in team_info)
    assert all(row.keys() == ROSTER_KEYS for row in rosters)
    assert all(row.keys() == TEAM_INFO_KEYS for row in team_info)


def test_clean_sleeper_league_accepts_dataframes():
    from_lists = clean_sleeper_league(load(ROSTERS), load(TEAM_INFO))
    from_dfs = clean_sleeper_league(pd.read_json(ROSTERS), pd.read_json(TEAM_INFO))

    assert stringify(from_dfs[0]) == stringify(from_lists[0])
    assert stringify(from_dfs[1]) == stringify(from_lists[1])


def test_output_is_json_serializable():
    rosters, team_info = clean_sleeper_league(load(ROSTERS), load(TEAM_INFO))
    json.dumps(rosters)
    json.dumps(team_info)


def test_bad_input_returns_empty():
    assert clean_sleeper_league(pd.DataFrame(), pd.DataFrame()) == ([], [])


def test_does_not_write_files(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError('cleaners must not write files')

    monkeypatch.setattr(pd.DataFrame, 'to_csv', fail)

    rosters, team_info = clean_sleeper_league(load(ROSTERS), load(TEAM_INFO))

    assert rosters and team_info

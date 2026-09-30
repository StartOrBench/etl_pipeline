"""
The Sleeper account import moved to the Java API (POST /import, thirdparty/SleeperClient). What's left here is
the cleaning the daily standings job still does in Python.
"""
from pipeline import thirdpartyfantasy


def test_team_rows_skips_unowned_teams():
    owned = {'provider_team_id': 1, 'provider_user_id': '1', 'display_name': 'a', 'team_name': 'A',
             'wins': 1, 'losses': 0, 'fpts': 100}
    unowned = {**owned, 'provider_team_id': 2, 'provider_user_id': None, 'display_name': None, 'team_name': None}

    assert [row['provider_team_id'] for row in thirdpartyfantasy.team_rows([owned, unowned])] == [1]

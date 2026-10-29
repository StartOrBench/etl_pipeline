"""Imported leagues' matchups: provider rows to games, and which finished games still need sending. No network or DB."""
from decimal import Decimal
from uuid import UUID
import pipeline.fantasy_matchups as fm

T = {i: UUID(int=i) for i in range(1, 6)}       # provider team id -> our user_team_id
LEAGUE = 665


def sleeper_row(roster_id, matchup_id, points=0.0):
    return {'roster_id': roster_id, 'matchup_id': matchup_id, 'points': points}


def test_result():
    assert fm.result(120.5, 99.0) == 'H'
    assert fm.result(80, 99.1) == 'A'
    assert fm.result(100, 100) == 'T'
    assert fm.result(100, None) is None


def test_sleeper_pairs_rosters_by_matchup_id_with_the_lower_roster_id_home():
    rows = [sleeper_row(4, 1, 90.2), sleeper_row(2, 2, 101.0), sleeper_row(1, 1, 110.4), sleeper_row(3, 2, 99.9)]

    games = fm.sleeper_games(rows, 7, T, final=True)

    assert [(g['home'], g['away']) for g in games] == [(T[1], T[4]), (T[2], T[3])]
    assert games[0] == {'week': 7, 'home': T[1], 'away': T[4], 'home_points': 110.4, 'away_points': 90.2,
                        'final': True}


def test_sleeper_bye_no_game_and_unknown_rosters():
    rows = [sleeper_row(1, 1), sleeper_row(2, None), sleeper_row(3, 2), sleeper_row(99, 2)]

    games = fm.sleeper_games(rows, 8, T, final=False)

    # roster 1 is alone under its matchup_id (a bye); roster 2 has no game; roster 99 isn't one of our teams
    assert [(g['home'], g['away'], g['away_points']) for g in games] == [(T[1], None, None), (T[3], None, None)]


def espn_entry(week, home, away, winner='UNDECIDED', tier='NONE', home_pts=0.0, away_pts=0.0):
    entry = {'matchupPeriodId': week, 'winner': winner, 'playoffTierType': tier,
             'home': {'teamId': home, 'totalPoints': home_pts}}
    if away:
        entry['away'] = {'teamId': away, 'totalPoints': away_pts}
    return entry


def test_espn_keeps_home_and_away_and_skips_playoffs():
    schedule = [espn_entry(1, 2, 3, 'HOME', home_pts=140.96, away_pts=130.32),
                espn_entry(8, 3, 1),
                espn_entry(9, 5, None),
                espn_entry(15, 1, 2, tier='WINNERS_BRACKET')]

    games = fm.espn_games(schedule, T)

    assert [(g['week'], g['home'], g['away'], g['final']) for g in games] == [
        (1, T[2], T[3], True), (8, T[3], T[1], False), (9, T[5], None, False)]
    assert games[0]['home_points'] == 140.96


def test_espn_skips_games_with_unknown_teams():
    assert fm.espn_games([espn_entry(1, 2, 42)], T) == []


def test_pairing_rows_send_uuids_as_strings():
    games = fm.sleeper_games([sleeper_row(1, 1), sleeper_row(2, 1), sleeper_row(3, 2)], 5, T, final=False)

    assert fm.pairing_rows(LEAGUE, 2026, games) == [
        {'league_id': LEAGUE, 'season': 2026, 'week': 5, 'home': str(T[1]), 'away': str(T[2])},
        {'league_id': LEAGUE, 'season': 2026, 'week': 5, 'home': str(T[3]), 'away': None}]


def game(week, home, away, home_points, away_points, final):
    return {'week': week, 'home': home, 'away': away, 'home_points': home_points, 'away_points': away_points,
            'final': final}


def test_final_updates_send_only_finished_games_that_changed():
    games = [game(6, T[1], T[2], 120.5, 99.0, True),      # stored already, same numbers
             game(7, T[1], T[3], 88.4, 102.1, True),      # finished, not stored final yet
             game(8, T[1], T[4], 12.0, 3.5, False),       # in progress: the live job's
             game(9, T[1], T[5], 0, 0, True)]             # not stored at all
    stored = {(LEAGUE, 6, T[1]): (41, Decimal('120.50'), Decimal('99.00'), 'H'),
              (LEAGUE, 7, T[1]): (42, Decimal('80.00'), Decimal('95.00'), 'P'),
              (LEAGUE, 8, T[1]): (43, None, None, 'P')}

    assert fm.final_updates(LEAGUE, games, stored) == [
        {'matchup_id': 42, 'home_points': 88.4, 'away_points': 102.1, 'result': 'A'}]


def test_final_updates_resend_a_stat_correction():
    stored = {(LEAGUE, 6, T[1]): (41, Decimal('120.50'), Decimal('99.00'), 'H')}

    updates = fm.final_updates(LEAGUE, [game(6, T[1], T[2], 120.5, 121.0, True)], stored)

    assert updates == [{'matchup_id': 41, 'home_points': 120.5, 'away_points': 121.0, 'result': 'A'}]


def test_final_updates_bye_keeps_the_stored_result():
    stored = {(LEAGUE, 9, T[5]): (44, None, None, 'P')}

    updates = fm.final_updates(LEAGUE, [game(9, T[5], None, 101.2, None, True)], stored)

    assert updates == [{'matchup_id': 44, 'home_points': 101.2, 'away_points': None, 'result': 'P'}]

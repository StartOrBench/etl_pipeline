"""Imported leagues' matchups: provider rows to games, and which finished games still need sending. No network or DB."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID
import httpx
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


def test_espn_prefers_the_live_total():
    entry = espn_entry(8, 2, 3, home_pts=10.0, away_pts=4.0)
    entry['home']['totalPointsLive'] = 61.38

    assert [(g['home_points'], g['away_points']) for g in fm.espn_games([entry], T)] == [(61.38, 4.0)]


# --- live points ---

STORED_WEEK_8 = {(LEAGUE, 8, T[1]): (43, None, None, 'P'), (LEAGUE, 8, T[3]): (44, Decimal('10.00'), None, 'P')}


def live(home, away, home_points, away_points):
    return LEAGUE, game(8, home, away, home_points, away_points, False)


def test_live_updates_send_points_that_moved_and_skip_unstored_games():
    games = [live(T[1], T[2], 12.5, 3.0), live(T[3], None, 10.0, None), live(T[4], T[5], 1.0, 2.0)]

    assert fm.live_updates(games, STORED_WEEK_8) == {
        (LEAGUE, 8, T[1]): {'matchup_id': 43, 'home_points': 12.5, 'away_points': 3.0}}


GAME_NIGHT = datetime(2026, 10, 29, 23, 0, tzinfo=timezone.utc)


def board(state):
    return {'events': [{'status': {'type': {'state': state}}, 'date': '2026-10-30T00:15Z'}]}


class LiveRun:
    """Drives update_matchup_scores with fake polls and scoreboard states, recording every send and sleep."""

    def __init__(self, polls, states, send_results=()):
        self.polls, self.states, self.send_results = list(polls), list(states), list(send_results)
        self.sent, self.sleeps = [], 0
        self.stored = dict(STORED_WEEK_8)

    def fetch(self):
        poll = self.polls.pop(0)
        if isinstance(poll, Exception):
            raise poll
        return poll

    def fetch_sb(self):
        return board(self.states.pop(0) if len(self.states) > 1 else self.states[0])

    def send(self, rows):
        self.sent.append(rows)
        return self.send_results.pop(0) if self.send_results else True

    def sleep(self, _):
        self.sleeps += 1

    def __call__(self):
        fm.update_matchup_scores(fetch=self.fetch, fetch_sb=self.fetch_sb, send=self.send, sleep=self.sleep,
                                 now=lambda: GAME_NIGHT, stored=self.stored)
        return self


def test_loop_sends_only_changes_until_no_game_is_on():
    run = LiveRun([[live(T[1], T[2], 5.0, 0.0)], [live(T[1], T[2], 5.0, 0.0)], [live(T[1], T[2], 9.5, 7.0)]],
                  ['in', 'in', 'post'])()

    assert [[(r['home_points'], r['away_points']) for r in rows] for rows in run.sent] == [[(5.0, 0.0)], [(9.5, 7.0)]]
    assert run.polls == [] and run.stored[(LEAGUE, 8, T[1])] == (43, 9.5, 7.0, 'P')


def test_loop_resends_after_a_failed_send_before_stopping():
    run = LiveRun([[live(T[1], T[2], 5.0, 0.0)], [live(T[1], T[2], 5.0, 0.0)]], ['post'], send_results=[False])()

    assert len(run.sent) == 2 and run.polls == []                     # failed batch retried, then the board ends it


def test_loop_survives_fetch_errors():
    run = LiveRun([httpx.ConnectError('down'), [live(T[1], T[2], 5.0, 0.0)]], ['post'])()

    assert len(run.sent) == 1 and run.sleeps == 1


# --- projected totals ---

def test_projection_updates_send_only_changed_sides():
    rows = [(41, Decimal('118.20'), Decimal('109.90'), Decimal('118.20'), Decimal('100.00')),   # away moved
            (42, Decimal('95.00'), Decimal('90.00'), Decimal('95.00'), Decimal('90.00')),       # unchanged
            (43, None, None, None, None),                                                       # no projections
            (44, Decimal('80.5'), None, None, None)]                                            # bye / unprojected away

    assert fm.projection_updates(rows) == [
        {'matchup_id': 41, 'home_projected': None, 'away_projected': 109.9},
        {'matchup_id': 44, 'home_projected': 80.5, 'away_projected': None}]

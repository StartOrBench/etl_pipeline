import httpx
import jsondiff
import json

SCOREBOARD_URL = 'https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard'
GAME_ID = 0
STATS_URL = f'https://site.web.api.espn.com/apis/site/v2/sports/football/nfl/summary?event={GAME_ID}'

def test_fetching_live():
    sb_r = httpx.get(SCOREBOARD_URL)
    assert sb_r.status_code == 200

    GAME_ID = sb_r.json()['events'][0]['id']
    STATS_URL = f'https://site.web.api.espn.com/apis/site/v2/sports/football/nfl/summary?event={GAME_ID}'

    stats_r = httpx.get(STATS_URL)
    assert stats_r.status_code == 200

def test_json_diff():
    with open('tests/fixtures/nfl/scoreboard-1.json') as f1, open('tests/fixtures/nfl/scoreboard-2.json') as f2:
        diff = jsondiff.diff(json.load(f1), json.load(f2), syntax='symmetric', dump=True)

    with open('tests/fixtures/nfl/scoreboard-midgame-diff.json', 'w') as out:
        out.write(diff)

    assert len(diff) > 0

    with open('tests/fixtures/nfl/scoreboard-2.json') as f1, open('tests/fixtures/nfl/scoreboard-3.json') as f2:
        diff = jsondiff.diff(json.load(f1), json.load(f2), syntax='symmetric', dump=True)

    with open('tests/fixtures/nfl/scoreboard-end-diff.json', 'w') as out:
        out.write(diff)

    assert len(diff) > 0

def test_scoreboard_one_game_diff():
    with (open('tests/fixtures/nfl/scoreboard-2.json') as new_fetch,
          open('tests/fixtures/nfl/scoreboard-midgame-diff.json') as diff_fetch):
        new = json.load(new_fetch)["events"]
        diff = json.load(diff_fetch)["events"]

    live_games = {int(k): v for k, v in diff.items() if len(v) > 1}
    game_data = []
    for arr_pos in live_games.keys():
        game_data.append({
            'gameid': new[arr_pos]["id"],
            'season': new[arr_pos]['season']['year'],
            'week': new[arr_pos]['week']['number'],
            'game_state': new[arr_pos]['status']['type']['state'],
            'game_status': new[arr_pos]['status']['type']['name'],
            'period': new[arr_pos]['status']['period'],
            'gameclock': new[arr_pos]['status']['displayClock'],
            'home_score': new[arr_pos]['competitions'][0]['competitors'][0]['score'],
            'away_score': new[arr_pos]['competitions'][0]['competitors'][1]['score']
        })

    assert len(game_data) == 1

def test_scoreboard_two_game_diff():
    with (open('tests/fixtures/nfl/scoreboard-4.json') as new_fetch,
          open('tests/fixtures/nfl/scoreboard-2games-diff.json') as diff_fetch):
        new = json.load(new_fetch)["events"]
        diff = json.load(diff_fetch)["events"]

    live_games = {int(k): v for k, v in diff.items() if len(v) > 1}
    game_data = []
    for arr_pos in live_games.keys():
        game_data.append({
            'gameid': new[arr_pos]["id"],
            'season': new[arr_pos]['season']['year'],
            'week': new[arr_pos]['week']['number'],
            'game_state': new[arr_pos]['status']['type']['state'],
            'game_status': new[arr_pos]['status']['type']['name'],
            'period': new[arr_pos]['status']['period'],
            'gameclock': new[arr_pos]['status']['displayClock'],
            'home_score': new[arr_pos]['competitions'][0]['competitors'][0]['score'],
            'away_score': new[arr_pos]['competitions'][0]['competitors'][1]['score']
        })

    assert len(game_data) == 2

def test_scoreboard_three_game_seperated_ids_diff():
    with (open('tests/fixtures/nfl/scoreboard-5.json') as new_fetch,
          open('tests/fixtures/nfl/scoreboard-3games-diff.json') as diff_fetch):
        new = json.load(new_fetch)["events"]
        diff = json.load(diff_fetch)["events"]

    live_games = {int(k): v for k, v in diff.items() if len(v) > 1}
    game_data = []
    for arr_pos in live_games.keys():
        game_data.append({
            'gameid': new[arr_pos]["id"],
            'season': new[arr_pos]['season']['year'],
            'week': new[arr_pos]['week']['number'],
            'game_state': new[arr_pos]['status']['type']['state'],
            'game_status': new[arr_pos]['status']['type']['name'],
            'period': new[arr_pos]['status']['period'],
            'gameclock': new[arr_pos]['status']['displayClock'],
            'home_score': new[arr_pos]['competitions'][0]['competitors'][0]['score'],
            'away_score': new[arr_pos]['competitions'][0]['competitors'][1]['score']
        })

    assert len(game_data) == 3
import pandas as pd
import json
import logging

logger = logging.getLogger(__name__)

def to_records(df: pd.DataFrame) -> list[dict]:
    """Round-trip through to_json so NaN/pd.NA become None and numpy scalars become plain Python types."""
    return json.loads(df.to_json(orient='records'))


def clean_sleeper_league(df: pd.DataFrame | list, df2: pd.DataFrame | list) -> tuple[list[dict], list[dict]]:
    """
    Accepts a league's rosters response and users response (raw JSON or DataFrames).
    :return: (roster rows, team info rows)
    """
    if not isinstance(df, pd.DataFrame):
        df = pd.DataFrame(df)
    if not isinstance(df2, pd.DataFrame):
        df2 = pd.DataFrame(df2)
    try:
        metadata = ((df[['owner_id', 'roster_id', 'settings']].rename(columns={'owner_id':'provider_user_id', 'roster_id': 'provider_team_id'}))
                    .set_index(['provider_user_id', 'provider_team_id']))
        metadata = metadata['settings'].apply(pd.Series)
        metadata = metadata[['fpts', 'wins', 'losses']]


        names = df2[['user_id', 'display_name', 'metadata']].rename(columns={'user_id':'provider_user_id'}).set_index(['provider_user_id', 'display_name'])
        names = names['metadata'].apply(pd.Series)
        names = names[['team_name']].reset_index(drop=False)
        names['team_name'] = names['team_name'].fillna("Team " + names['display_name'])
        names = names.set_index(['provider_user_id', 'display_name'])

        metadata = pd.merge(metadata, names, left_index=True, right_index=True, how='left')

        df = df[['league_id', 'roster_id', 'owner_id', 'players', 'starters']]
        df = df.rename(columns={'owner_id':'provider_user_id', 'league_id':'external_id', 'roster_id': 'provider_team_id'})
        df = df.explode('players').rename(columns={'players':'player_id'})
        df['is_starter'] = df.apply(
            lambda row: row['player_id'] in row['starters'], axis=1
        )
        df = df.drop(columns=['starters']).reset_index(drop=True)

    except Exception as e:
        logger.error(f'Error altering sleeper_league_data dataframe: {e}. Returning no rows.')
        return [], []

    # reset_index() turns (provider_user_id, provider_team_id, ...) back into columns
    return to_records(df), to_records(metadata.reset_index())

def resolve_sleeper_players(cur, roster_rows: list[dict]) -> list[dict]:
    """
    Maps cleaned Sleeper roster rows onto our ids: numeric Sleeper player ids through nfl_player_id_link,
    team abbreviations (Sleeper's defenses, e.g. 'DAL') through nfl_defenses. Rows that match neither
    (empty roster slots, players we don't track) are dropped.
    :return: rows of external_id, provider_team_id, player_id, def_id, is_starter
    """
    sleeper_ids = sorted({int(row['player_id']) for row in roster_rows if str(row['player_id']).isdigit()})
    cur.execute("""
        SELECT l.sleeper_id, l.player_id FROM nfl_player_id_link l
        INNER JOIN nfl_player_info p ON l.player_id = p.player_id
        WHERE l.sleeper_id = ANY(%s)
    """, (sleeper_ids,))
    players = dict(cur.fetchall())

    cur.execute('SELECT team_abbr, def_id FROM nfl_defenses')
    defenses = dict(cur.fetchall())

    resolved = []
    for row in roster_rows:
        sleeper_id = str(row['player_id'])
        if sleeper_id.isdigit():
            player_id, def_id = players.get(int(sleeper_id)), None
        else:
            player_id, def_id = None, defenses.get(sleeper_id)
        if player_id is None and def_id is None:
            continue
        resolved.append({
            'external_id': row['external_id'],
            'provider_team_id': row['provider_team_id'],
            'player_id': player_id,
            'def_id': def_id,
            'is_starter': row['is_starter'],
        })
    return resolved


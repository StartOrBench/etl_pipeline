import pandas as pd
import json
import logging

logger = logging.getLogger(__name__)

def to_records(df: pd.DataFrame) -> list[dict]:
    """Round-trip through to_json so NaN/pd.NA become None and numpy scalars become plain Python types."""
    return json.loads(df.to_json(orient='records'))

def to_pandas(data) -> pd.DataFrame:
    """Accepts a pandas DataFrame, a polars DataFrame (what nflreadpy returns) or raw JSON rows."""
    if isinstance(data, pd.DataFrame):
        return data
    if hasattr(data, 'to_dicts'):
        return pd.DataFrame(data.to_dicts())
    return pd.DataFrame(data)

def select_table_columns(df: pd.DataFrame, columns: list[str], table: str) -> pd.DataFrame:
    """Keeps exactly the table's columns in table order: extras dropped, missing ones added as None."""
    if not columns:
        raise ValueError(f'no columns found for {table}')
    extra = sorted(set(df.columns) - set(columns))
    missing = [col for col in columns if col not in df.columns]
    if extra:
        logger.info(f'{table}: dropping columns not in the table: {extra}')
    if missing:
        logger.warning(f'{table}: columns missing from source, sent as null: {missing}')
    df = df.assign(**{col: None for col in missing})
    return df[columns]

def pre_link(columns: list[str]) -> list[str]:
    """Team frames keep nflverse's team abbreviation where team_id goes; link_team_ids swaps it."""
    return ['team' if col == 'team_id' else col for col in columns]


def clean_nfl_player_weekly_stats(data: pd.DataFrame | list, columns: dict[str, str]) -> list[dict]:
    df = to_pandas(data)
    try:
        int_cols = ['season', 'week', 'completions', 'attempts', 'passing_yards', 'passing_tds', 'passing_interceptions',
                 'sacks_suffered', 'sack_yards_lost', 'sack_fumbles', 'sack_fumbles_lost', 'passing_air_yards',
                 'passing_yards_after_catch', 'passing_first_downs', 'passing_2pt_conversions',
                 'carries', 'rushing_yards', 'rushing_tds', 'rushing_fumbles', 'rushing_fumbles_lost', 'rushing_first_downs',
                 'rushing_2pt_conversions', 'receptions', 'targets', 'receiving_yards', 'receiving_tds',
                 'receiving_fumbles', 'receiving_fumbles_lost', 'receiving_air_yards', 'receiving_yards_after_catch',
                 'receiving_first_downs', 'receiving_2pt_conversions', 'special_teams_tds',
                 'def_tackles_solo', 'def_tackles_with_assist', 'def_tackle_assists', 'def_tackles_for_loss',
                 'def_tackles_for_loss_yards', 'def_fumbles_forced', 'def_sack_yards', 'def_qb_hits', 'def_interceptions',
                 'def_interception_yards', 'def_pass_defended', 'def_tds', 'def_fumbles', 'def_safeties', 'misc_yards',
                 'fumble_recovery_own', 'fumble_recovery_yards_own', 'fumble_recovery_opp', 'fumble_recovery_yards_opp',
                 'fumble_recovery_tds', 'penalties', 'penalty_yards', 'punt_returns', 'punt_return_yards',
                 'kickoff_returns', 'kickoff_return_yards', 'fg_made', 'fg_att', 'fg_missed', 'fg_blocked', 'fg_long',
                 'fg_made_0_19', 'fg_made_20_29', 'fg_made_30_39', 'fg_made_40_49', 'fg_made_50_59', 'fg_made_60_',
                 'fg_missed_0_19', 'fg_missed_20_29', 'fg_missed_30_39', 'fg_missed_40_49', 'fg_missed_50_59', 'fg_missed_60_',
                 'fg_made_distance', 'fg_missed_distance', 'fg_blocked_distance', 'pat_made', 'pat_att', 'pat_missed', 'pat_blocked',
                 'passing_10', 'passing_16', 'passing_20', 'passing_40', 'rushing_10', 'rushing_12', 'rushing_20', 'rushing_40',
                 'receiving_10', 'receiving_16', 'receiving_20', 'receiving_40', 'fumbles_forced_by_opp', 'fumbles_not_forced',
                 'fumbles_out_of_bounds', 'fumbles_total', 'fumbles_lost_total', 'pt_att', 'pt_blocked', 'pt_long', 'pt_yards',
                 'pt_inside_20', 'pt_out_of_bounds', 'pt_downed', 'pt_touchback', 'pt_fair_caught', 'pt_returned',
                 'pt_return_yards', 'pt_return_tds', 'pt_net_yards']
        df[int_cols] = df[int_cols].fillna(0).astype(int)

        float_cols = ['passing_epa', 'passing_cpoe', 'pacr', 'rushing_epa', 'receiving_epa', 'racr', 'target_share',
                 'air_yards_share', 'wopr', 'def_sacks', 'fg_pct', 'pat_pct', 'fantasy_points', 'fantasy_points_ppr']
        df[float_cols] = df[float_cols].astype(float).round(2)
        df = select_table_columns(df, list(columns), 'nfl_player_weekly_stats')

    except Exception as e:
        logger.error(f'Error altering weekly player stats dataframe: {e}. Returning no rows.')
        return []

    logger.info('Player weekly stats cleaned.')
    return to_records(df)

def clean_nfl_player_season_stats(data: pd.DataFrame | list, columns: dict[str, str]) -> list[dict]:
    df = to_pandas(data)
    try:
        df = df.rename(columns={'recent_team': 'team'})
        int_cols = ['season', 'games', 'completions', 'attempts', 'passing_yards', 'passing_tds', 'passing_interceptions',
                    'sacks_suffered', 'sack_yards_lost', 'sack_fumbles', 'sack_fumbles_lost', 'passing_air_yards',
                    'passing_yards_after_catch', 'passing_first_downs', 'passing_2pt_conversions',
                    'carries', 'rushing_yards', 'rushing_tds', 'rushing_fumbles', 'rushing_fumbles_lost', 'rushing_first_downs',
                    'rushing_2pt_conversions', 'receptions', 'targets', 'receiving_yards', 'receiving_tds',
                    'receiving_fumbles', 'receiving_fumbles_lost', 'receiving_air_yards', 'receiving_yards_after_catch',
                    'receiving_first_downs', 'receiving_2pt_conversions', 'special_teams_tds',
                    'def_tackles_solo', 'def_tackles_with_assist', 'def_tackle_assists', 'def_tackles_for_loss',
                    'def_tackles_for_loss_yards', 'def_fumbles_forced', 'def_qb_hits', 'def_interceptions',
                    'def_interception_yards', 'def_pass_defended', 'def_tds', 'def_fumbles', 'def_safeties', 'misc_yards',
                    'fumble_recovery_own', 'fumble_recovery_yards_own', 'fumble_recovery_opp', 'fumble_recovery_yards_opp',
                    'fumble_recovery_tds', 'penalties', 'penalty_yards', 'punt_returns', 'punt_return_yards',
                    'kickoff_returns', 'kickoff_return_yards', 'fg_made', 'fg_att', 'fg_missed', 'fg_blocked', 'fg_long',
                    'fg_made_0_19', 'fg_made_20_29', 'fg_made_30_39', 'fg_made_40_49', 'fg_made_50_59', 'fg_made_60_',
                    'fg_missed_0_19', 'fg_missed_20_29', 'fg_missed_30_39', 'fg_missed_40_49', 'fg_missed_50_59', 'fg_missed_60_',
                    'fg_made_distance', 'fg_missed_distance', 'def_sack_yards', 'fg_blocked_distance', 'pat_made', 'pat_att', 'pat_missed', 'pat_blocked',
                    'passing_10', 'passing_16', 'passing_20', 'passing_40', 'rushing_10', 'rushing_12', 'rushing_20', 'rushing_40',
                    'receiving_10', 'receiving_16', 'receiving_20', 'receiving_40', 'fumbles_forced_by_opp', 'fumbles_not_forced',
                    'fumbles_out_of_bounds', 'fumbles_total', 'fumbles_lost_total', 'pt_att', 'pt_blocked', 'pt_long', 'pt_yards',
                    'pt_inside_20', 'pt_out_of_bounds', 'pt_downed', 'pt_touchback', 'pt_fair_caught', 'pt_returned',
                    'pt_return_yards', 'pt_return_tds', 'pt_net_yards']
        df[int_cols] = df[int_cols].fillna(0).astype(int)

        float_cols = ['passing_epa', 'passing_cpoe', 'pacr', 'rushing_epa', 'receiving_epa', 'racr', 'target_share',
                      'air_yards_share', 'wopr', 'def_sacks', 'fg_pct', 'pat_pct', 'fantasy_points',
                      'fantasy_points_ppr']
        df[float_cols] = df[float_cols].astype(float).round(2)
        df = select_table_columns(df, list(columns), 'nfl_player_seasonal_stats')

    except Exception as e:
        logger.error(f'Error altering player seasonal stats dataframe: {e}. Returning no rows.')
        return []

    logger.info('Player season stats cleaned.')
    return to_records(df)

def clean_nfl_team_weekly_stats(data: pd.DataFrame | list, columns: dict[str, str]) -> list[dict]:
    df = to_pandas(data)
    try:
        int_cols = ['season', 'week', 'completions', 'attempts', 'passing_yards', 'passing_tds', 'passing_interceptions',
                 'sacks_suffered', 'sack_yards_lost', 'sack_fumbles', 'sack_fumbles_lost', 'passing_air_yards',
                 'passing_yards_after_catch', 'passing_first_downs', 'passing_2pt_conversions',
                 'carries', 'rushing_yards', 'rushing_tds', 'rushing_fumbles', 'rushing_fumbles_lost', 'rushing_first_downs',
                 'rushing_2pt_conversions', 'receptions', 'targets', 'receiving_yards', 'receiving_tds',
                 'receiving_fumbles', 'receiving_fumbles_lost', 'receiving_air_yards', 'receiving_yards_after_catch',
                 'receiving_first_downs', 'receiving_2pt_conversions', 'special_teams_tds', 'def_sack_yards', 'timeouts', 'fg_long',
                 'passing_10', 'passing_16', 'passing_20', 'passing_40', 'rushing_10', 'rushing_12', 'rushing_20', 'rushing_40',
                 'receiving_10', 'receiving_16', 'receiving_20', 'receiving_40', 'fumbles_forced_by_opp', 'fumbles_not_forced',
                 'fumbles_out_of_bounds', 'fumbles_total', 'fumbles_lost_total', 'pt_att', 'pt_blocked', 'pt_long', 'pt_yards',
                 'pt_inside_20', 'pt_out_of_bounds', 'pt_downed', 'pt_touchback', 'pt_fair_caught', 'pt_returned',
                 'pt_return_yards', 'pt_return_tds', 'pt_net_yards']
        df[int_cols] = df[int_cols].fillna(0).astype(int)

        float_cols = ['passing_epa', 'passing_cpoe', 'rushing_epa', 'receiving_epa','def_sacks','fg_pct', 'pat_pct']
        df[float_cols] = df[float_cols].astype(float).round(2)
        df = select_table_columns(df, pre_link(list(columns)), 'nfl_team_weekly_stats')

    except Exception as e:
        logger.error(f'Error altering weekly team stats dataframe: {e}. Returning no rows.')
        return []

    logger.info('Team weekly stats cleaned.')
    return to_records(df)

def clean_nfl_team_seasonal_stats(data: pd.DataFrame | list, columns: dict[str, str]) -> list[dict]:
    df = to_pandas(data)
    try:
        int_cols = ['season', 'completions', 'attempts', 'passing_yards', 'passing_tds', 'passing_interceptions',
                 'sacks_suffered', 'sack_yards_lost', 'sack_fumbles', 'sack_fumbles_lost', 'passing_air_yards',
                 'passing_yards_after_catch', 'passing_first_downs', 'passing_2pt_conversions',
                 'carries', 'rushing_yards', 'rushing_tds', 'rushing_fumbles', 'rushing_fumbles_lost', 'rushing_first_downs',
                 'rushing_2pt_conversions', 'receptions', 'targets', 'receiving_yards', 'receiving_tds',
                 'receiving_fumbles', 'receiving_fumbles_lost', 'receiving_air_yards', 'receiving_yards_after_catch',
                 'receiving_first_downs', 'receiving_2pt_conversions', 'special_teams_tds', 'def_sack_yards', 'timeouts',
                 'passing_10', 'passing_16', 'passing_20', 'passing_40', 'rushing_10', 'rushing_12', 'rushing_20', 'rushing_40',
                 'receiving_10', 'receiving_16', 'receiving_20', 'receiving_40', 'fumbles_forced_by_opp', 'fumbles_not_forced',
                 'fumbles_out_of_bounds', 'fumbles_total', 'fumbles_lost_total', 'fg_long', 'pt_att', 'pt_blocked', 'pt_long', 'pt_yards',
                 'pt_inside_20', 'pt_out_of_bounds', 'pt_downed', 'pt_touchback', 'pt_fair_caught', 'pt_returned',
                 'pt_return_yards', 'pt_return_tds', 'pt_net_yards']
        df[int_cols] = df[int_cols].fillna(0).astype(int)

        float_cols = ['passing_epa', 'passing_cpoe', 'rushing_epa', 'receiving_epa','def_sacks', 'fg_pct', 'pat_pct']
        df[float_cols] = df[float_cols].astype(float).round(2)
        df = select_table_columns(df, pre_link(list(columns)), 'nfl_team_seasonal_stats')

    except Exception as e:
        logger.error(f'Error altering seasonal team stats dataframe: {e}. Returning no rows.')
        return []

    logger.info('Team seasonal stats cleaned.')
    return to_records(df)

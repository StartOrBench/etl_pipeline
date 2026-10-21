import pandas as pd
import json
import logging

logger = logging.getLogger(__name__)

INT_TYPES = ('smallint', 'integer', 'bigint')
TEAM_CODES = {'LA': 'LAR'}
TEAM_CODE_COLUMNS = ('team', 'opponent_team')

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

def cast_to_schema(df: pd.DataFrame, columns: dict[str, str]) -> pd.DataFrame:
    """Casts integer and numeric columns by their table type; nulls stay null."""
    casts = {}
    for col, data_type in columns.items():
        if col not in df.columns:
            continue
        if data_type in INT_TYPES:
            casts[col] = pd.to_numeric(df[col]).round().astype('Int64')
        elif data_type == 'numeric':
            casts[col] = pd.to_numeric(df[col]).astype(float).round(2)
    return df.assign(**casts)

def normalize_team_codes(df: pd.DataFrame) -> pd.DataFrame:
    """Renames nflverse team codes to our team_key in the team columns."""
    return df.assign(**{col: df[col].replace(TEAM_CODES) for col in TEAM_CODE_COLUMNS if col in df.columns})

def clean_table_rows(df: pd.DataFrame, columns: dict[str, str], table: str, names: list[str] | None = None) -> list[dict]:
    """Selects the table's columns (or names, for team frames) and casts them by the table's types."""
    try:
        df = normalize_team_codes(df)
        df = select_table_columns(df, names or list(columns), table)
        df = cast_to_schema(df, columns)
    except Exception as e:
        logger.error(f'Error cleaning {table} rows: {e}. Returning no rows.')
        return []

    logger.info(f'{table} rows cleaned.')
    return to_records(df)


def clean_nfl_player_weekly_stats(data: pd.DataFrame | list, columns: dict[str, str]) -> list[dict]:
    return clean_table_rows(to_pandas(data), columns, 'nfl_player_weekly_stats')

def clean_nfl_player_season_stats(data: pd.DataFrame | list, columns: dict[str, str]) -> list[dict]:
    df = to_pandas(data).rename(columns={'recent_team': 'team'})
    return clean_table_rows(df, columns, 'nfl_player_seasonal_stats')

def clean_nfl_team_weekly_stats(data: pd.DataFrame | list, columns: dict[str, str]) -> list[dict]:
    return clean_table_rows(to_pandas(data), columns, 'nfl_team_weekly_stats', pre_link(list(columns)))

def clean_nfl_team_seasonal_stats(data: pd.DataFrame | list, columns: dict[str, str]) -> list[dict]:
    return clean_table_rows(to_pandas(data), columns, 'nfl_team_seasonal_stats', pre_link(list(columns)))

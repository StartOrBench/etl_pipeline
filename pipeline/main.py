"""
Main runner for data sources->API->DB pipeline
"""

import argparse
import logging
import os
import sys
from pathlib import Path
from dotenv import load_dotenv

from pipeline import thirdpartyfantasy, nfl_scoreboard, nfl_final_stats, nfl_boxscores, nfl_players, schedule, \
    settlement, fantasy_matchups, injuries
import python.db

load_dotenv()
DB_HOST = os.getenv('PGHOST')
DB_PORT = int(os.getenv('PGPORT')) if os.getenv('PGPORT') else None
DB_USER = os.getenv('PGUSER')
DB_PASSWORD = os.getenv('PGPASSWORD')
TARGET_DB = os.getenv('PGDATABASE')

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s %(message)s',
    handlers=[
        logging.FileHandler(Path(__file__).resolve().parent / 'pipeline.log'),
        logging.StreamHandler()
    ]
)

logger = logging.getLogger(__name__)
# any constant works; it only has to be the same for every scoreboard run
SCOREBOARD_LOCK_ID = 7_301_001
BOXSCORES_LOCK_ID = 7_301_002
MATCHUP_SCORES_LOCK_ID = 7_301_004
# the settle_week lock is SETTLE_LOCK_ID (7_301_003) in pipeline/settlement.py

def run_scoreboard():
    """Runs the scoreboard poller unless another run already holds the lock, so overlapping cron runs don't
    interleave their writes. The lock is released when the connection closes."""
    with python.db.connect() as conn:
        if not conn.execute('select pg_try_advisory_lock(%s)', (SCOREBOARD_LOCK_ID,)).fetchone()[0]:
            logger.info('Another scoreboard run is in progress; exiting.')
            return
        conn.commit()
        nfl_scoreboard.update_nfl_scoreboard()

def run_boxscores():
    """Runs the box score poller unless another run already holds the lock, same as run_scoreboard."""
    with python.db.connect() as conn:
        if not conn.execute('select pg_try_advisory_lock(%s)', (BOXSCORES_LOCK_ID,)).fetchone()[0]:
            logger.info('Another boxscores run is in progress; exiting.')
            return
        conn.commit()
        nfl_boxscores.update_nfl_boxscores()

def run_matchup_scores():
    """Runs the live matchup points poller unless another run already holds the lock, same as run_scoreboard."""
    with python.db.connect() as conn:
        if not conn.execute('select pg_try_advisory_lock(%s)', (MATCHUP_SCORES_LOCK_ID,)).fetchone()[0]:
            logger.info('Another matchup_scores run is in progress; exiting.')
            return
        conn.commit()
        fantasy_matchups.update_matchup_scores()

def parse_seasons(value: str) -> list[int]:
    """'2020-2026' or '2024,2025' -> list of seasons."""
    if '-' in value:
        start, end = (int(part) for part in value.split('-'))
        return list(range(start, end + 1))
    return [int(part) for part in value.split(',')]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("process", choices=["standings", "rosters", "scoreboard", "boxscores", "final_stats",
                                            "settle_week", "schedule", "matchups", "matchup_scores", "players", "injuries"])
    parser.add_argument("--backfill", type=parse_seasons, metavar="SEASONS",
                        help="final_stats only: one-off team stats backfill for these seasons, e.g. 2020-2026")
    parser.add_argument("--team", default="LAR", help="team_key to backfill (default LAR)")
    parser.add_argument("--install", action="store_true",
                        help="schedule only: replace the etl_pipeline block in this user's crontab")
    parser.add_argument("--out", help="schedule only: write the crontab block to this file instead")
    parser.add_argument("--tz", help="schedule only: the other machine's time zone, e.g. UTC (default: this one's)")
    parser.add_argument("--repo-dir", help="schedule only: the repo's path on the other machine")
    args = parser.parse_args()

    if args.process == "standings":
        thirdpartyfantasy.update_league_standings()
    elif args.process == "rosters":
        thirdpartyfantasy.update_rosters()
    elif args.process == "scoreboard":
        run_scoreboard()
    elif args.process == "boxscores":
        run_boxscores()
    elif args.process == "final_stats" and args.backfill:
        nfl_final_stats.backfill_team_stats(args.backfill, args.team)
    elif args.process == "final_stats":
        nfl_final_stats.update_final_stats()
    elif args.process == "settle_week":
        # unlike the other jobs, a problem here must reach cron as a non-zero exit status
        sys.exit(settlement.settle_week())
    elif args.process == "matchups":
        fantasy_matchups.update_matchups()
    elif args.process == "matchup_scores":
        run_matchup_scores()
    elif args.process == "players":
        nfl_players.update_players()
    elif args.process == "schedule":
        schedule.update_schedule(args.install, args.out, args.tz, args.repo_dir)
    elif args.process == "injuries":
        injuries.update_injuries()
    else:
        print(f"{args.process} Not yet implemented")

if __name__ == "__main__":
    main()
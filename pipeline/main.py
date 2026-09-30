"""
Main runner for data sources->API->DB pipeline
"""

import argparse
import logging
import os
from pathlib import Path
from dotenv import load_dotenv

from pipeline import thirdpartyfantasy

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

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("process", choices=["standings", "rosters"])
    args = parser.parse_args()

    if args.process == "standings":
        thirdpartyfantasy.update_league_standings()
    elif args.process == "rosters":
        thirdpartyfantasy.update_rosters()
    else:
        print(f"{args.process} Not yet implemented")

if __name__ == "__main__":
    main()
"""
Builds the etl_pipeline crontab: the fixed daily/weekly jobs, plus a scoreboard, box score and matchup points start
before each upcoming kickoff in nfl_scoreboard. It reinstalls itself every morning after the scoreboard run, so flex and
playoff kickoffs get scheduled once that run stores them.
"""
import logging
import shlex
import subprocess
from datetime import datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

import python.db

logger = logging.getLogger(__name__)

ET = ZoneInfo('America/New_York')
REPO_DIR = Path(__file__).resolve().parent.parent
KICKOFF_LEAD = timedelta(minutes=10)
# pollers started before each kickoff; each holds an advisory lock, so overlapping starts exit
KICKOFF_JOBS = ('scoreboard', 'boxscores', 'matchup_scores')
BEGIN = '# BEGIN etl_pipeline (managed by `python -m pipeline.main schedule --install`)'
END = '# END etl_pipeline'
# (job, ET time, day of week, months)
FIXED_JOBS = (
    ('players', time(5, 30), '2', '1,2,8-12'),  # Tuesday, before final_stats; from August so rookies are draftable
    ('final_stats', time(6), '*', '1,2,9-12'),
    ('scoreboard', time(7), '*', '*'),          # stores this week's games and kickoff times
    ('schedule --install', time(7, 10), '*', '*'),
    ('rosters', time(8), '*', '*'),
    ('matchups', time(8, 15), '2', '*'),        # Tuesday: last week's final scores; import loads new leagues' pairings
    ('standings', time(8), '2', '*'),
    ('settle_week', time(9), '2', '*'),         # Tuesday, after final_stats (6) and standings (8)
    ('settle_week', time(9), '3', '*'),         # Wednesday retry for a week whose stats came in late
)
# (job, UTC time): pinned to UTC so the local crontab matches Railway's cron, which has no DST
UTC_JOBS = (
    ('injuries', time(16, 50)),     # after 1 PM inactives
    ('injuries', time(19, 50)),     # after 4 PM inactives
    ('injuries', time(23, 50)),     # after practice reports and night-game inactives
)

def upcoming_kickoffs() -> list[tuple[datetime, str]]:
    """Each upcoming kickoff time with the games starting then."""
    with python.db.connect() as conn:
        return conn.execute("""select game_datetime, string_agg(away_team || ' @ ' || home_team, ', ' order by gameid)
                               from nfl_scoreboard where game_state = 'pre' and game_datetime > now()
                               group by game_datetime order by game_datetime""").fetchall()

def is_time_set(kickoff: datetime) -> bool:
    """ESPN stores a game whose kickoff isn't set yet (flex weeks, playoffs) at midnight ET."""
    return kickoff.astimezone(ET).time() != time(0)

def command(job: str, repo_dir: Path) -> str:
    repo = shlex.quote(str(repo_dir))
    return f'cd {repo} && .venv/bin/python -m pipeline.main {job} >> pipeline/cron.log 2>&1'

def cron_line(when: datetime, job: str, repo_dir: Path, dow: str = '*', months: str | None = None) -> str:
    """One crontab line at `when`'s minute and hour; a dated line when no months are given."""
    day, month = ('*', months) if months else (when.day, when.month)
    return f'{when.minute} {when.hour} {day} {month} {dow} {command(job, repo_dir)}'

def build_crontab(kickoffs: list[tuple[datetime, str]], now: datetime, tz: tzinfo | None, repo_dir: Path) -> str:
    """The managed block, with times in `tz` (None for this machine's time zone, which is what cron uses)."""
    lines = [BEGIN]
    for job, et_time, dow, months in FIXED_JOBS:
        when = datetime.combine(now.astimezone(ET).date(), et_time, ET).astimezone(tz)
        lines.append(cron_line(when, job, repo_dir, dow, months))
    for job, utc_time in UTC_JOBS:
        when = datetime.combine(now.astimezone(timezone.utc).date(), utc_time, timezone.utc).astimezone(tz)
        lines.append(cron_line(when, job, repo_dir, months='*'))
    for kickoff, games in kickoffs:
        start = kickoff - KICKOFF_LEAD
        if start <= now or not is_time_set(kickoff):
            continue
        lines.append(f'# {kickoff.astimezone(ET):%a %b %-d %-I:%M %p} ET: {games}')
        lines += [cron_line(start.astimezone(tz), job, repo_dir) for job in KICKOFF_JOBS]
    lines.append(END)
    return '\n'.join(lines) + '\n'

def merge(existing: str, block: str) -> str:
    """Replaces the managed block in a crontab, keeping every other line, or appends it if there isn't one."""
    lines = existing.splitlines(keepends=True)
    if BEGIN in (line.rstrip('\n') for line in lines):
        start = next(i for i, line in enumerate(lines) if line.rstrip('\n') == BEGIN)
        end = next(i for i, line in enumerate(lines) if line.rstrip('\n') == END)
        return ''.join(lines[:start]) + block + ''.join(lines[end + 1:])
    if existing and not existing.endswith('\n'):
        existing += '\n'
    return existing + block

def install(block: str) -> None:
    """Writes the block into this user's crontab."""
    current = subprocess.run(['crontab', '-l'], capture_output=True, text=True)
    existing = current.stdout if current.returncode == 0 else ''     # no crontab yet
    subprocess.run(['crontab', '-'], input=merge(existing, block), text=True, check=True)

def update_schedule(install_it: bool = False, out: str | None = None, tz: str | None = None,
                    repo_dir: str | None = None) -> str:
    """
    Builds the block and installs it, writes it to `out`, or prints it. `tz` and `repo_dir` are for writing a
    crontab for another machine; they default to this one.
    """
    kickoffs = upcoming_kickoffs()
    tbd = [games for kickoff, games in kickoffs if not is_time_set(kickoff)]
    if tbd:
        logger.info(f'Not scheduled yet, no kickoff time: {"; ".join(tbd)}')
    block = build_crontab(kickoffs, datetime.now(timezone.utc), ZoneInfo(tz) if tz else None,
                          Path(repo_dir) if repo_dir else REPO_DIR)
    if install_it:
        install(block)
        logger.info(f'Installed the crontab with {block.count(" ET: ")} kickoff times.')
    elif out:
        Path(out).write_text(block)
        logger.info(f'Wrote the crontab to {out}.')
    else:
        print(block, end='')
    return block

"""Crontab builder tests. Everything runs from made-up kickoffs; nothing touches the database or the real crontab."""
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import pipeline.schedule as schedule

REPO = Path('/srv/etl_pipeline')
DENVER, UTC = ZoneInfo('America/Denver'), ZoneInfo('UTC')
MONDAY = datetime(2026, 10, 26, 17, 0, tzinfo=timezone.utc)                 # 1 PM EDT
SUNDAY_1PM = datetime(2026, 11, 1, 18, 0, tzinfo=timezone.utc)              # 1 PM EST, after DST ends
FLEX = datetime(2026, 12, 27, 5, 0, tzinfo=timezone.utc)                    # midnight EST, time not set


def lines_for(block: str, job: str) -> list[str]:
    return [line for line in block.splitlines() if line.endswith(f'main {job} >> pipeline/cron.log 2>&1')]


def test_pollers_start_ten_minutes_before_kickoff():
    block = schedule.build_crontab([(SUNDAY_1PM, 'BAL @ BUF')], MONDAY, DENVER, REPO)

    assert lines_for(block, 'scoreboard')[-1].startswith('50 10 1 11 * cd /srv/etl_pipeline && ')
    assert lines_for(block, 'boxscores')[0].startswith('50 10 1 11 * ')
    assert '# Sun Nov 1 1:00 PM ET: BAL @ BUF' in block


def test_skips_kickoffs_without_a_time_and_ones_already_started():
    started = datetime(2026, 10, 26, 17, 5, tzinfo=timezone.utc)
    block = schedule.build_crontab([(started, 'DAL @ PHI'), (FLEX, 'TB @ ATL')], MONDAY, DENVER, REPO)

    assert lines_for(block, 'boxscores') == []
    assert ' ET: ' not in block


def test_fixed_jobs_follow_eastern_time_across_dst():
    before = schedule.build_crontab([], MONDAY, UTC, REPO)
    after = schedule.build_crontab([], datetime(2026, 11, 10, 17, tzinfo=timezone.utc), UTC, REPO)

    assert lines_for(before, 'rosters')[0].startswith('0 12 * * * ')
    assert lines_for(after, 'rosters')[0].startswith('0 13 * * * ')
    assert lines_for(after, 'standings')[0].startswith('0 13 * * 2 ')
    assert lines_for(after, 'final_stats')[0].startswith('0 11 * 1,2,9-12 * ')
    assert lines_for(after, 'schedule --install')[0].startswith('10 12 * * * ')


def test_merge_replaces_only_the_managed_block():
    old = schedule.build_crontab([(SUNDAY_1PM, 'BAL @ BUF')], MONDAY, DENVER, REPO)
    new = schedule.build_crontab([], MONDAY, DENVER, REPO)
    existing = f'MAILTO=me\n{old}0 0 * * * backup.sh\n'

    merged = schedule.merge(existing, new)

    assert merged == f'MAILTO=me\n{new}0 0 * * * backup.sh\n'
    assert schedule.merge(merged, new) == merged


def test_merge_appends_when_there_is_no_block():
    block = schedule.build_crontab([], MONDAY, DENVER, REPO)

    assert schedule.merge('', block) == block
    assert schedule.merge('0 0 * * * backup.sh', block) == f'0 0 * * * backup.sh\n{block}'

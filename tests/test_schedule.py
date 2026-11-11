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
    assert lines_for(block, 'matchup_scores')[0].startswith('50 10 1 11 * ')
    assert '# Sun Nov 1 1:00 PM ET: BAL @ BUF' in block


def test_skips_kickoffs_without_a_time_and_ones_already_started():
    started = datetime(2026, 10, 26, 17, 5, tzinfo=timezone.utc)
    block = schedule.build_crontab([(started, 'DAL @ PHI'), (FLEX, 'TB @ ATL')], MONDAY, DENVER, REPO)

    assert lines_for(block, 'boxscores') == []
    assert lines_for(block, 'matchup_scores') == []
    assert ' ET: ' not in block


def test_fixed_jobs_follow_eastern_time_across_dst():
    before = schedule.build_crontab([], MONDAY, UTC, REPO)
    after = schedule.build_crontab([], datetime(2026, 11, 10, 17, tzinfo=timezone.utc), UTC, REPO)

    assert lines_for(before, 'rosters')[0].startswith('0 12 * * * ')
    assert lines_for(after, 'rosters')[0].startswith('0 13 * * * ')
    assert lines_for(after, 'matchups')[0].startswith('15 13 * * 2 ')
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


# ---- settle_week (change 0c4j8) ----

def fixed_times(block: str, job: str) -> list[tuple[str, str, str]]:
    """(minute, hour, day of week) of every fixed line for the job."""
    return [(f[0], f[1], f[4]) for f in (line.split() for line in lines_for(block, job))]


def test_settle_runs_tuesday_and_wednesday_after_final_stats_and_standings():
    eastern = schedule.build_crontab([], MONDAY, ZoneInfo('America/New_York'), REPO)

    assert fixed_times(eastern, 'settle_week') == [('0', '9', '2'), ('0', '9', '3')]
    standings = int(fixed_times(eastern, 'standings')[0][1])
    final_stats = int(fixed_times(eastern, 'final_stats')[0][1])
    assert final_stats < standings < 9
    # nothing else writes between the standings update and the settle
    assert [job for job, *_ in schedule.FIXED_JOBS if job == 'settle_week'] == ['settle_week', 'settle_week']


def test_settle_follows_eastern_time_across_the_november_dst_change():
    before = schedule.build_crontab([], MONDAY, UTC, REPO)                                  # EDT: 9 AM = 13:00 UTC
    after = schedule.build_crontab([], datetime(2026, 11, 10, 17, tzinfo=timezone.utc), UTC, REPO)   # EST: 14:00 UTC

    assert fixed_times(before, 'settle_week') == [('0', '13', '2'), ('0', '13', '3')]
    assert fixed_times(after, 'settle_week') == [('0', '14', '2'), ('0', '14', '3')]


def test_regenerating_the_block_is_idempotent_with_no_duplicate_lines():
    first = schedule.build_crontab([(SUNDAY_1PM, 'BAL @ BUF')], MONDAY, UTC, REPO)
    second = schedule.build_crontab([(SUNDAY_1PM, 'BAL @ BUF')], MONDAY, UTC, REPO)
    lines = [line for line in first.splitlines() if not line.startswith('#')]

    assert first == second
    assert len(lines) == len(set(lines))
    assert schedule.merge(first, second) == first


def test_the_committed_crontab_has_each_settle_line_exactly_once():
    committed = (Path(__file__).resolve().parents[1] / 'deploy' / 'etl_crontab').read_text()
    lines = [line for line in committed.splitlines() if not line.startswith('#')]

    assert len(lines) == len(set(lines))
    assert sorted(f[4] for f in (l.split() for l in lines_for(committed, 'settle_week'))) == ['2', '3']
    for line in lines_for(committed, 'settle_week'):
        assert line.split()[1] in ('13', '14')                      # 9 AM ET as UTC, either side of the DST change



# ---- injuries ----

def test_injuries_run_75_minutes_before_kickoff():
    block = schedule.build_crontab([(SUNDAY_1PM, 'BAL @ BUF')], MONDAY, DENVER, REPO)

    assert [l for l in lines_for(block, 'injuries') if ' 1 11 * ' in l] == \
        ['45 9 1 11 * cd /srv/etl_pipeline && .venv/bin/python -m pipeline.main injuries >> pipeline/cron.log 2>&1']


def test_injuries_skipped_once_its_lead_has_passed_but_pollers_still_start():
    now = SUNDAY_1PM.replace(hour=17, minute=0)                                     # 1 hour before kickoff
    block = schedule.build_crontab([(SUNDAY_1PM, 'BAL @ BUF')], now, UTC, REPO)

    assert [l for l in lines_for(block, 'injuries') if ' 1 11 * ' in l] == []
    assert lines_for(block, 'boxscores')[0].startswith('50 17 1 11 * ')


def test_injuries_run_tuesday_to_saturday_at_5pm_eastern_across_dst():
    before = schedule.build_crontab([], MONDAY, UTC, REPO)                                  # EDT: 21:00 UTC
    after = schedule.build_crontab([], datetime(2026, 11, 10, 17, tzinfo=timezone.utc), UTC, REPO)   # EST: 22:00 UTC

    assert fixed_times(before, 'injuries') == [('0', '21', '2-6')]
    assert fixed_times(after, 'injuries') == [('0', '22', '2-6')]

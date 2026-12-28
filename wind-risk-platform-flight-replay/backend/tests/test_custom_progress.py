from datetime import datetime, timedelta, timezone

import pytest

from server_wrf_10min.custom_progress import Estimate, JobProgress


CYCLE = datetime(2026, 12, 27, 6, tzinfo=timezone.utc)
SMALL = {'west': 118., 'south': 30., 'east': 120., 'north': 32.}
LARGE = {'west': 118., 'south': 30., 'east': 121.05, 'north': 32.65}


def job(bounds=SMALL, start=250, hours=6):
    begin = CYCLE + timedelta(minutes=start)
    return dict(bounds=bounds, cycle=CYCLE.isoformat(), start_time=begin.isoformat(),
                end_time=(begin + timedelta(hours=hours)).isoformat())


@pytest.mark.parametrize('start, hours, measured', [(250, 11, 368), (500, 15, 497)])
def test_uses_actual_simulation_hours_and_production_baseline(start, hours, measured):
    estimate = Estimate(job(start=start))
    assert estimate.native_frames == hours * 6 + 1
    assert estimate.total_frames == 37
    assert abs(estimate.duration - measured) < 25
    assert Estimate(job(LARGE, start=start)).duration > estimate.duration


def test_integrating_uses_stable_frame_times_and_export_uses_requested_subrange(tmp_path):
    monitor = JobProgress(job(), 0.)
    monitor.advance(dict(stage='integrating', monotonic=10.), 15.)
    monitor.advance(dict(stage='waiting_gpu', monotonic=11.), 15.)
    assert monitor.stage == 'integrating'  # Old event cannot rewind a newer stage.
    work = tmp_path / 'scratch-fixture'
    raw = work / 'output' / 'wrfout'
    raw.mkdir(parents=True)

    for minute in range(0, 271, 10):
        stamp = (CYCLE + timedelta(minutes=minute)).strftime('%Y-%m-%d_%H-%M-%S')
        (raw / ('wrfout_d02_' + stamp)).write_bytes(b'netcdf')
    (raw / 'wrfout_d02_2026-12-28_06-00-00').write_bytes(b'not this run')

    first = monitor.snapshot(tmp_path, 100., CYCLE)
    second = monitor.snapshot(tmp_path, 105., CYCLE + timedelta(seconds=5))
    assert first['completed_frames'] == 0  # The writer might still have the file open.
    assert second['completed_frames'] == 3  # 24 spin-up frames precede the 3 request frames.
    assert len(monitor.raw_minutes) == 28
    assert first['remaining_seconds'] > second['remaining_seconds'] > 0
    assert second['estimated_completion_at'] == (CYCLE + timedelta(seconds=5 + second['remaining_seconds'])).isoformat()
    assert second['observed_at'].endswith('+00:00')

    monitor.advance(dict(stage='exporting', monotonic=300.), 300.)
    product = work / 'product' / CYCLE.strftime('%Y%m%d%H')
    product.mkdir(parents=True)
    for minute in range(250, 611, 10):
        (product / ('wrf_d02_2026122706_m{:05}.npz'.format(minute))).write_bytes(b'npz')
    exporting = monitor.snapshot(tmp_path, 309., CYCLE)
    at_end = monitor.snapshot(tmp_path, 314., CYCLE)
    assert exporting['completed_frames'] == 3
    assert at_end['completed_frames'] == 37
    assert second['percent'] < exporting['percent'] <= at_end['percent'] < 100.


def test_gpu_wait_keeps_only_compute_duration_until_run_can_resume(tmp_path):
    monitor = JobProgress(job(), 0.)
    monitor.advance(dict(stage='waiting_gpu', monotonic=70.), 72.)
    waiting = monitor.snapshot(tmp_path, 72., CYCLE)
    later = monitor.snapshot(tmp_path, 520., CYCLE + timedelta(seconds=448))
    assert waiting['estimated_completion_at'] is None
    assert later['remaining_seconds'] == waiting['remaining_seconds'] > 0
    assert later['percent'] == waiting['percent']
    monitor.advance(dict(stage='integrating', monotonic=523.), 524.)
    assert monitor.snapshot(tmp_path, 524., CYCLE)['estimated_completion_at'] is not None

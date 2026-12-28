from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3

import pytest

from server_wrf_10min import native_retention as retention

NOW = datetime(2026, 12, 27, 18, tzinfo=timezone.utc).timestamp()
OLD = NOW - 5 * retention.DAY


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, dict):
        path.write_text(json.dumps(value), encoding='utf8')
    else:
        path.write_bytes(value)
    return path


def age(path):
    for child in [*path.rglob('*'), path]:
        os.utime(child, (OLD, OLD))


def catalogue(folder, style, cycles):
    minutes = range(0, 2881, 10) if style == 'm' else range(60, 2881, 60)
    return write(folder / 'index.json', dict(forecast_duration_minutes=2880, files=[
        dict(cycle=cycle, forecast_minutes=minute,
             path=('%s/wrf_d02_%s_m%05d.npz' % (cycle, cycle, minute) if style == 'm'
                   else '%s/wrf_d02_%s_f%03d.npz' % (cycle, cycle, minute // 60)))
        for cycle in cycles for minute in minutes
    ]))


def raw(folder, cycle):
    directory = folder / cycle
    start = retention.time_cycle(cycle)
    for minute in range(0, 2881, 10):
        at = (start + timedelta(minutes=minute)).strftime('%Y-%m-%d_%H:%M:%S')
        # Windows lacks colon-containing file names, so only production on Linux
        # can write this exact layout.
        write(directory / ('wrfout_d02_' + at), b'wind')
    return directory


def gpu(folder, cycle):
    path = folder / cycle
    write(path / 'gpu_run.json', dict(cycle=cycle, hours=48, native_frames=289))
    write(path / 'input-20261120-c1r-gpu-48h' / 'wrfinput_d02', b'data')
    write(path / 'gfs_hpbl' / 'f000.nc', b'data')
    age(path)
    return path


@pytest.fixture
def setup(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    cache = base / 'wind-platform-api/shared/primary/forecast/20261201T072346595316Z'
    cache.mkdir(parents=True)
    db = cache.parents[1] / 'routes.sqlite3'
    with closing(sqlite3.connect(str(db))) as con, con:
        con.execute('CREATE TABLE routes(cycle TEXT)')
        con.execute("INSERT INTO routes VALUES ('2026-12-01 06:00 UTC')")
    for path in ('operations/custom_downscale/jobs', 'operations/gpu_wrf_runs', 'wrf_output_10min',
                 'data/gdex_gfs_0p25_global'):
        (base / path).mkdir(parents=True)
    write(base / 'operations/custom_downscale/submit.lock', b'')
    catalogue(base / 'data/wrf_platform_cache_10min', 'm', ('2026120100', '2026122600', '2026122700'))
    catalogue(base / 'data/wrf_platform_cache', 'f', ('2026120100', '2026122600', '2026122700'))
    lock_paths = set()

    @contextmanager
    def locks(path, _create):
        yield path.name not in lock_paths

    monkeypatch.setattr(retention, 'lock', locks)
    monkeypatch.setattr(retention, 'active_inodes', lambda _: set())
    return base, cache, lock_paths


def test_dry_run_applies_only_owned_old_paths_and_preserves_publication(setup):
    base, cache, locks = setup
    store = base / 'data/wrf_platform_cache_10min'
    old_gpu = gpu(base / 'operations/gpu_wrf_runs', '2026120100')
    saved_gpu = gpu(base / 'operations/gpu_wrf_runs', '2026120106')
    fresh_gpu = gpu(base / 'operations/gpu_wrf_runs', '2026122612')
    unknown = gpu(base / 'operations/gpu_wrf_runs', '2026120200')
    write(unknown / 'unrelated.txt', b'keep')
    age(unknown)
    indexed = write(store / '2026120100/wrf_d02_2026120100_m00000.npz', b'published')
    retired = write(store / '2026120200/wrf_d02_2026120200_m00000.npz', b'retired')
    temporary = write(store / ('index.json.' + 'a' * 32 + '.tmp'), b'interrupted')
    age(store)
    expected = (store / 'index.json').read_bytes()

    results = retention.sweep(base, cache, now=NOW)
    assert results['removed'] == 0 and results['candidates'] == 3
    assert all(path.exists() for path in (old_gpu, retired, temporary))
    results = retention.sweep(base, cache, now=NOW, apply=True)
    assert results['removed'] == 3
    assert not any(path.exists() for path in (old_gpu, retired, temporary))
    assert all(path.exists() for path in (indexed, saved_gpu, fresh_gpu, unknown))
    assert (store / 'index.json').read_bytes() == expected
    assert retention.sweep(base, cache, now=NOW, apply=True)['removed'] == 0


def test_running_custom_job_open_file_recent_write_and_route_lease_keep_batches(setup, monkeypatch):
    base, cache, locks = setup
    work = base / 'operations/gpu_wrf_runs'
    active = gpu(work, '2026120300')
    locked = gpu(work, '2026120306')
    open_path = gpu(work, '2026120312')
    recent = gpu(work, '2026120318')
    os.utime(recent / 'gfs_hpbl/f000.nc', (NOW - 50, NOW - 50))
    job_id = 'c' * 32
    write(base / 'operations/custom_downscale/jobs' / job_id / 'status.json',
          dict(job_id=job_id, status='running', cycle='2026120300'))
    locks.add('wrf-2026120306.lock')
    opened = retention.identity((open_path / 'gfs_hpbl/f000.nc').stat())
    monkeypatch.setattr(retention, 'active_inodes', lambda wanted: {opened} & wanted)
    result = retention.sweep(base, cache, apply=True, now=NOW)
    assert result['removed'] == 0
    assert all(folder.is_dir() for folder in (active, locked, open_path, recent))


def test_complete_old_forcing_can_retire_independently_of_pending_batches(setup):
    base, cache, _ = setup
    folder = base / 'data/gdex_gfs_0p25_global/20261201'
    for cycle in ('2026120100', '2026120106'):
        for hour in range(49):
            write(folder / ('gfs.0p25.%s.f%03d.grib2' % (cycle, hour)), b'forcing')
    incomplete = write(folder / 'gfs.0p25.2026120112.f002.grib2', b'partial')
    partial = write(folder / 'gfs.0p25.2026120112.f003.grib2.tmp', b'staged')
    age(folder)
    result = retention.sweep(base, cache, now=NOW, apply=True)
    assert result['categories']['forcing_gfs']['removed'] == 1
    assert result['categories']['temporary']['removed'] == 1
    assert incomplete.exists() and not partial.exists()
    assert (folder / 'gfs.0p25.2026120106.f048.grib2').exists()
    assert not (folder / 'gfs.0p25.2026120100.f048.grib2').exists()


@pytest.mark.skipif(os.name == 'nt', reason='Native output names include UTC timestamps containing colons')
def test_raw_requires_complete_native_output_and_keeps_recent_batches(setup):
    base, cache, _ = setup
    folder = base / 'wrf_output_10min'
    complete = raw(folder, '2026120100')
    missing = raw(folder, '2026120106')
    next(missing.iterdir()).unlink()
    newest = raw(folder, '2026122700')
    age(folder)
    result = retention.sweep(base, cache, now=NOW, apply=True)
    assert result['categories']['raw_wrf']['removed'] == 1
    assert not complete.exists() and missing.exists() and newest.exists()


@pytest.mark.parametrize('invalid', ['database', 'index'])
def test_database_and_index_errors_prevent_cleanup(setup, invalid):
    base, cache, _ = setup
    old = gpu(base / 'operations/gpu_wrf_runs', '2026120100')
    if invalid == 'database':
        (cache.parents[1] / 'routes.sqlite3').unlink()
    else:
        write(base / 'data/wrf_platform_cache/index.json', {})
    with pytest.raises((FileNotFoundError, KeyError)):
        retention.sweep(base, cache, now=NOW, apply=True)
    assert old.exists()

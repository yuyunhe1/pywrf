"""Production policy on synthetic fixtures only, no Docker or real forecast writes."""
import os

import pytest
from app import forecast_retention as retention
from app.server_retention import sweep_server
from test_forecast_retention import NOW, age, dirs, publish, raw_batch, save, snapshot, write


@pytest.fixture
def server(dirs, monkeypatch):
    cache, raw, _, _, database = dirs
    monkeypatch.setenv('PLATFORM_NODE_ROLE', 'server')
    monkeypatch.setenv('PLATFORM_SERVER_RETENTION', '1')
    monkeypatch.delenv('FORECAST_CACHE_CLEANUP')
    cache.mkdir(exist_ok=True)
    gfs = cache.parent / 'gfs'
    (gfs / 'hourly').mkdir(parents=True)
    return cache, raw, gfs, database


def filename(cycle):
    return f'gfs_{cycle[:8]}_{cycle[8:]}z_f036_china_windcheck.grib2'


def test_server_keeps_raw_index_saved_active_and_unexpired_snapshots(server):
    cache, raw, _, _ = server
    retired, saved, indexed, live, current = '2026120100', '2026120200', '2026120300', '2026120400', '2026121200'
    publish(raw, indexed)
    raw_paths = {c:raw_batch(raw, c) for c in (retired, saved, indexed, live, current)}
    snapshots = {c:snapshot(cache, p, c) for c, p in raw_paths.items()}
    save(saved)
    assert retention.server_enabled() and not retention._enabled()
    with retention.pin('wrf', live):
        age(cache); age(raw)
        before = (raw / 'index.json').read_bytes()
        preview = sweep_server(*server, now=NOW)
        assert preview['candidates'] == 2 and preview['removed_bytes'] == 0
        assert all(p.exists() for p in snapshots[retired])
        report = sweep_server(*server, now=NOW, apply=True)
        assert report['retired'] == 1 and report['skipped'] == 1
    assert (raw / 'index.json').read_bytes() == before and all(p.exists() for p in raw_paths.values())
    assert not any(p.exists() for p in snapshots[retired])
    assert all(p.exists() for c in (saved, live, indexed, current) for p in snapshots[c])
    assert sweep_server(*server, now=NOW, apply=True)['retired'] == 1


def test_server_gfs_protects_saved_two_latest_and_imports(server):
    _, _, gfs, _ = server
    old, saved, prev, last = '2026120100', '2026120200', '2026120300', '2026120400'
    for cycle in (old, saved, prev, last):
        folder = gfs / 'hourly' / cycle
        write(folder / '.v2-hourly', cycle.encode())
        write(folder / filename(cycle))
    save(saved, 'gfs')
    flat = write(gfs / filename(old))
    meta = write(gfs / (filename(old) + '.meta.json'))
    unowned = write(gfs / 'hourly' / '2026110100' / filename('2026110100'))
    foreign = write(gfs / 'gfs_20261102_00z_f036_other.grib2')
    abandoned = write(gfs / '.gfs-download-mjym5gah' / 'batch' / (filename(old) + '.tmp'))
    malformed = write(gfs / '.gfs-download-jkt6plxz' / 'keep.txt')
    fresh = write(gfs / '.gfs-download-aabbccdd' / filename(old))
    age(gfs)
    os.utime(fresh, (NOW, NOW))
    preview = sweep_server(*server, now=NOW)
    assert preview['planned_staging'] == 4 and abandoned.is_file()
    report = sweep_server(*server, now=NOW, apply=True)
    assert report['temporary_bytes'] == 4 and report['retired'] == 1
    assert not any(p.exists() for p in (abandoned, flat, meta, gfs / 'hourly' / old))
    assert all(p.is_file() for p in (foreign, unowned, fresh, malformed))
    assert all((gfs / 'hourly' / c / filename(c)).exists() for c in (saved, prev, last))
    assert sweep_server(*server, now=NOW, apply=True)['removed_bytes'] == 0


def test_server_rejects_unknown_layout_and_stops_on_missing_database(server):
    cache, _, gfs, db = server
    path = write(gfs / '.gfs-download-aabbccdd' / filename('2026120100'))
    age(gfs)
    sentinel = cache / '.no-gfs-mirror'
    sentinel.mkdir()
    with pytest.raises(ValueError):
        sweep_server(*server, now=NOW, apply=True)
    sentinel.rmdir()
    with pytest.raises(FileNotFoundError):
        sweep_server(*server[:-1], db.with_suffix('.missing'), now=NOW, apply=True)
    assert path.is_file()

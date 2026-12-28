"""Daily maintenance entry point, run inside the current production API container."""
from contextlib import contextmanager
from pathlib import Path
import argparse
import json
import os
import re
import time

from . import forecast_retention as retention


@contextmanager
def download_lock():
    """Serialize the external GFS download process and server file retirement."""
    import fcntl
    root = retention._directory(Path('/cache'))
    fd = os.open(root / '.gfs-maintenance.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a+b') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        yield


def _identity(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns


def _staging(gfs, cutoff, apply):
    """Retire abandoned publisher staging only after the download lock is held."""
    planned = removed = 0
    for name, folder, info in retention._entries(gfs):
        if (not re.fullmatch(r'\.gfs-download-[a-z0-9_]{8}', name) or not retention._plain(info, True)
                or info.st_mtime >= cutoff):
            continue
        rows = list(retention._entries(folder))
        batch = folder / 'batch'
        if any(path == batch and retention._plain(st, True) and st.st_mtime < cutoff for _, path, st in rows):
            rows = [item for item in rows if item[1] != batch] + list(retention._entries(batch))
        files = []
        for filename, path, st in rows:
            if not retention._plain(st) or st.st_mtime >= cutoff:
                break
            stem = filename.removesuffix('.tmp').removesuffix('.meta.json')
            if path == batch / '.v2-hourly':
                if not re.fullmatch(r'\d{10}', path.read_text()):
                    break
            elif not retention._GFS.fullmatch(stem) or not stem.endswith('_china_windcheck.grib2'):
                break
            # Windows scandir may omit the inode. Capture it with lstat on both
            # sides; reading a marker can legitimately change its access time.
            current = path.lstat()
            if not retention._plain(current) or (current.st_size, current.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
                break
            files.append((path, current))
        else:
            planned += sum(st.st_size for _, st in files)
            if not apply:
                continue
            retention._directory(folder)
            if batch.exists():
                retention._directory(batch)
            if any(_identity(path.lstat()) != _identity(st) for path, st in files):
                continue
            for path, st in files:
                path.unlink()
                removed += st.st_size
            if batch.exists():
                batch.rmdir()
            folder.rmdir()
    return planned, removed


def sweep_server(cache, wrf, gfs, database, *, apply=False, now=None):
    now = time.time() if now is None else now
    hourly = gfs / 'hourly'
    for path in (cache, wrf, gfs, hourly, database.parent):
        retention._directory(path)
    if not retention._plain(database.lstat()):
        raise ValueError('Invalid route database')
    # This container is the source, not a local GFS mirror. Never touch an
    # unexpected mirror or attempt to update the read-only native WRF index.
    mirror = cache / '.no-gfs-mirror'
    if os.path.lexists(mirror):
        raise ValueError('Unexpected mirror directory on server')
    report = retention.sweep(cache, wrf, mirror, hourly, database, apply=apply, server=True, now=now)
    planned, removed = _staging(gfs, now - 86400, apply)
    report['planned_staging'] = planned
    report['temporary_bytes'] += removed
    report['removed_bytes'] += removed
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    from .forecast_store import store_dir
    from .route_storage import DB_PATH
    from .gfs_provider import managed_data_dir
    from .wrf_cache_provider import cache_dir
    if (not retention.server_enabled() or store_dir() != Path('/cache') or cache_dir() != Path('/wrf')
            or DB_PATH != Path('/state/routes.sqlite3') or managed_data_dir() != Path('/gfs/hourly')):
        raise RuntimeError('Not the managed server API layout')
    if args.apply:
        with download_lock():
            report = sweep_server(Path('/cache'), Path('/wrf'), Path('/gfs'), DB_PATH, apply=True)
    else:
        report = sweep_server(Path('/cache'), Path('/wrf'), Path('/gfs'), DB_PATH)
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    main()

"""Retire expired on-demand forecast jobs from the production Linux host."""

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time


ROOT = Path('/root/pyWRF-automation/operations/custom_downscale')
RETENTION_SECONDS = 86400
JOB_ID = re.compile(r'[0-9a-f]{32}')
FORCING_NAME = re.compile(r'gfs\.0p25\.\d{10}\.f\d{3}\.grib2')
FRAME_PATH = re.compile(r'(\d{10})/wrf_d02_\1_m\d{5}\.npz')
JOB_FILES = {
    'status.json', 'config.json', 'worker.log', 'gpu.log', 'blh.jsonl',
    'namelist.input', 'namelist.wps', 'receipt.json', 'runner-progress.json',
}


@contextmanager
def _submit_lock(root):
    import fcntl

    fd = os.open(str(root / 'submit.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a+b') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError('Invalid custom queue lock')
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _read(path, limit):
    # Inventory must not refresh the read timestamp used to protect products.
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NOATIME', 0)
    fd = os.open(str(path), flags)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('Unexpected custom forecast metadata file')
        return json.loads(stream.read(limit + 1))


def _files(folder, device):
    rows = {}
    for path in folder.iterdir():
        info = path.lstat()
        if info.st_dev != device or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError('Unexpected link, special file or device')
        rows[path.name] = info
    return rows


def _inventory_product(product, job_id, device):
    top = _files(product, device)
    index_file = product / 'index.json'
    index = _read(index_file, 2 * 1024 * 1024)
    rows = index['files']
    count = index['forecast_duration_minutes'] // 10 + 1
    if index['job_id'] != job_id or count not in (37, 73, 145) or len(rows) != count:
        raise ValueError('Unconfirmed custom forecast publication')
    frames = {}
    cycles = set()
    for row in rows:
        match = FRAME_PATH.fullmatch(row['path'])
        if not match or row['path'] in frames:
            raise ValueError('Invalid custom forecast frame path')
        cycles.add(match[1])
        frames[row['path']] = row['size_bytes']
    if len(cycles) != 1 or set(top) != {'index.json', *cycles}:
        raise ValueError('Unknown custom forecast product entries')
    cycle = next(iter(cycles))
    files = _files(product / cycle, device)
    if len(files) != count:
        raise ValueError('Unexpected custom forecast frames')
    for name, info in files.items():
        if not stat.S_ISREG(info.st_mode) or frames.get(cycle + '/' + name) != info.st_size:
            raise ValueError('Incomplete custom forecast product')
    return {index_file: top['index.json'], **{product / cycle / k: v for k, v in files.items()}}


def _expired(folder, cutoff):
    device = folder.lstat().st_dev
    rows = _files(folder, device)
    state = _read(folder / 'status.json', 32 * 1024)
    status = state['status']
    if state['job_id'] != folder.name or status != state['stage'] or status not in ('failed', 'completed'):
        return 'not_terminal', {}
    ended = datetime.fromisoformat(state['updated_at'])
    if ended.utcoffset() is None:
        raise ValueError('Custom job update timestamp has no offset')
    if ended.timestamp() >= cutoff or any(info.st_mtime >= cutoff for info in rows.values()):
        return 'recent', {}
    files = {}
    for name, info in rows.items():
        path = folder / name
        if name in JOB_FILES and stat.S_ISREG(info.st_mode):
            files[path] = info
        elif name == 'forcing' and stat.S_ISDIR(info.st_mode):
            # A terminal worker normally deletes these pinned inputs itself.
            for source, st in _files(path, device).items():
                if not FORCING_NAME.fullmatch(source) or not stat.S_ISREG(st.st_mode):
                    raise ValueError('Unknown forcing file')
                files[path / source] = st
        elif name == 'product' and status == 'completed' and stat.S_ISDIR(info.st_mode):
            product_files = _inventory_product(path, folder.name, device)
            if any(st.st_atime >= cutoff or st.st_mtime >= cutoff for st in product_files.values()):
                return 'recent_reader', {}
            files.update(product_files)
        else:
            raise ValueError('Unknown custom job entry')
    if not {'status.json', 'config.json'} <= rows.keys() or (status == 'completed' and 'product' not in rows):
        raise ValueError('Incomplete custom job')
    if any(info.st_mtime >= cutoff for info in files.values()):
        return 'recent', {}
    return None, files


def _open_jobs(jobs, candidates):
    """Check process descriptors, including actual SFTP frame reads."""
    found = set()
    prefix = str(jobs) + '/'
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            for descriptor in (process / 'fd').iterdir():
                try:
                    target = os.readlink(str(descriptor))
                except FileNotFoundError:
                    continue
                if target.startswith(prefix):
                    job_id = target[len(prefix):].split('/', 1)[0]
                    if job_id in candidates:
                        found.add(job_id)
        except (FileNotFoundError, PermissionError):
            # Processes can terminate. Root can inspect the forecast worker
            # and the root-owned SFTP service; unrelated processes may deny it.
            continue
    return found


def sweep(root=ROOT, *, apply=False, now=None):
    root = Path(root)
    jobs = root / 'jobs'
    report = dict(candidates=0, candidate_bytes=0, removed=0, removed_bytes=0, skipped=Counter())
    if not jobs.exists():
        return report
    if jobs.resolve(strict=True) != jobs.absolute() or not jobs.is_dir():
        raise ValueError('Invalid custom forecast jobs directory')
    device = jobs.stat().st_dev
    cutoff = (time.time() if now is None else now) - RETENTION_SECONDS
    folders = {}
    try:
        with _submit_lock(root):
            for folder in sorted(jobs.iterdir()):
                info = folder.lstat()
                if not JOB_ID.fullmatch(folder.name) or info.st_dev != device or not stat.S_ISDIR(info.st_mode):
                    report['skipped']['unknown'] += 1
                    continue
                try:
                    reason, files = _expired(folder, cutoff)
                except (OSError, ValueError, KeyError, AttributeError, TypeError):
                    report['skipped']['invalid_or_unknown'] += 1
                    continue
                if reason:
                    report['skipped'][reason] += 1
                else:
                    folders[folder.name] = (folder, files)
            if not folders:
                return report
            readers = _open_jobs(jobs, folders)
            for job_id, (folder, files) in folders.items():
                if job_id in readers:
                    report['skipped']['open_reader'] += 1
                    continue
                # Forcing may be hard-linked to the production GFS source.
                size = sum(info.st_size for info in files.values() if info.st_nlink == 1)
                report['candidates'] += 1
                report['candidate_bytes'] += size
                if apply:
                    try:
                        reason, current = _expired(folder, cutoff)
                        if reason or files != current:
                            report['skipped']['changed'] += 1
                            continue
                        shutil.rmtree(str(folder))
                    except (OSError, ValueError, KeyError, AttributeError, TypeError):
                        report['skipped']['changed'] += 1
                        continue
                    report['removed'] += 1
                    report['removed_bytes'] += size
    except BlockingIOError:
        report['skipped']['busy'] += 1
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(sweep(apply=args.apply)))


if __name__ == '__main__':
    main()

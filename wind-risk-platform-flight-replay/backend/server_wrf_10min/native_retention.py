"""Retire older native production data without modifying the publication indices."""
import argparse
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time

BASE = Path('/root/pyWRF-automation')
DAY = 86400
HOURS = 48
CYCLE = re.compile(r'\d{10}')
RAW = re.compile(r'wrfout_d02_(\d{4}-\d\d-\d\d_\d\d:\d\d:\d\d)')
FORCING = re.compile(r'gfs\.0p25\.(\d{10})\.f(\d{3})\.grib2(\.tmp)?')
NPZ = re.compile(r'wrf_d02_(\d{10})_(m\d{5}|f\d{3})\.npz(?:\.[0-9a-f]{32}\.tmp)?')
CACHE_TEMP = re.compile(r'index\.json\.[0-9a-f]{32}\.tmp')


def time_cycle(cycle):
    if not CYCLE.fullmatch(cycle):
        raise ValueError('Bad forecast batch')
    return datetime.strptime(cycle, '%Y%m%d%H').replace(tzinfo=timezone.utc)


def label(value):
    if CYCLE.fullmatch(value):
        time_cycle(value)
        return value
    if value.endswith(' UTC'):
        result = datetime.strptime(value, '%Y-%m-%d %H:%M UTC').replace(tzinfo=timezone.utc)
    else:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.utcoffset() != timedelta(0) or result.minute or result.second or result.microsecond:
        raise ValueError('Expected forecast batch in UTC')
    return result.strftime('%Y%m%d%H')


def directory(path):
    return stat.S_ISDIR(path.lstat().st_mode) and path.resolve(strict=True) == path


def files(path):
    if not directory(path):
        raise ValueError('Unexpected directory type: ' + path.name)
    return tuple(path.iterdir())


def metadata(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > 16 * 1024 ** 2:
        raise ValueError('Unexpected metadata: ' + path.name)
    return json.loads(path.read_text(encoding='utf-8'))


def read_index(root, style):
    path = root / 'index.json'
    payload = metadata(path)
    rows = payload['files']
    if not isinstance(rows, list) or payload['forecast_duration_minutes'] != HOURS * 60:
        raise ValueError('Unexpected native catalogue')
    groups = defaultdict(set)
    for row in rows:
        cycle = label(row['cycle'])
        minute = row['forecast_minutes']
        if type(minute) is not int or not 0 <= minute <= HOURS * 60:
            raise ValueError('Invalid published forecast time')
        if style == 'm':
            name = 'm%05d' % minute
            valid = minute % 10 == 0
        else:
            name = 'f%03d' % (minute // 60)
            valid = minute > 0 and minute % 60 == 0
        if not valid or row['path'] != '%s/wrf_d02_%s_%s.npz' % (cycle, cycle, name):
            raise ValueError('Invalid published forecast path')
        groups[cycle].add(minute)
    return groups


def saved_cycles(path):
    if not stat.S_ISREG(path.lstat().st_mode) or path.resolve(strict=True) != path:
        raise ValueError('Saved-route database unavailable')
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)
    try:
        return {label(value) for (value,) in db.execute('SELECT DISTINCT cycle FROM routes') if value}
    finally:
        db.close()


def custom_cycles(path):
    active = set()
    for folder in files(path):
        if not re.fullmatch(r'[0-9a-f]{32}', folder.name):
            continue
        if not directory(folder):
            raise ValueError('Unexpected custom job directory')
        try:
            row = metadata(folder / 'status.json')
        except FileNotFoundError:
            continue  # Submit is locked; a terminal job may just have expired.
        if row['job_id'] != folder.name or row['status'] not in {'queued', 'running', 'completed', 'failed'}:
            raise ValueError('Bad custom job status')
        if row['status'] in {'queued', 'running'}:
            active.add(label(row['cycle']))
    return active


def receipt(path, cycle):
    info = metadata(path)
    return (label(info['cycle']) == cycle and info['hours'] == HOURS
            and info['native_frames'] == HOURS * 6 + 1)


def raw_layout(root, cycle, *, partial=False):
    begin = time_cycle(cycle)
    expected = {begin + timedelta(minutes=minute) for minute in range(0, HOURS * 60 + 1, 10)}
    present, entries = set(), files(root)
    for path in entries:
        if path.name == 'gpu_run.json' and receipt(path, cycle):
            continue
        match = RAW.fullmatch(path.name)
        if not match:
            raise ValueError('Unrecognized native output')
        point = datetime.strptime(match[1], '%Y-%m-%d_%H:%M:%S').replace(tzinfo=timezone.utc)
        if point not in expected:
            raise ValueError('Native output belongs to another forecast')
        present.add(point)
    if not partial and present != expected:
        raise ValueError('Incomplete native output')
    return entries, (root,)


def gpu_layout(root, cycle):
    if not receipt(root / 'gpu_run.json', cycle):
        raise ValueError('Missing GPU completion receipt')
    simple = re.compile(r'gpu_run\.json|gpu(?:-previous-[0-9a-f]{8})?\.log|namelist\.input|blh\.jsonl')
    case = re.compile(r'blh_d0[12]\.npz|namelist\.input|wrfbdy_d01|wrfinput_d0[12]')
    leaf, dirs = [], [root]
    for path in files(root):
        if simple.fullmatch(path.name):
            leaf.append(path)
        elif path.name == 'gfs_hpbl' or re.fullmatch(r'input-[0-9A-Za-z_-]+-48h', path.name):
            pattern = re.compile(r'f\d{3}\.nc') if path.name == 'gfs_hpbl' else case
            dirs.append(path)
            for member in files(path):
                if not pattern.fullmatch(member.name):
                    raise ValueError('Unrecognized GPU intermediate')
                leaf.append(member)
        else:
            raise ValueError('Unrecognized GPU work path')
    return leaf, dirs


def npz_layout(root, cycle, style):
    entries = files(root)
    for path in entries:
        match = NPZ.fullmatch(path.name)
        if not match or match[1] != cycle or not match[2].startswith(style):
            raise ValueError('Unrecognized cached WRF file')
        value = int(match[2][1:])
        if (style == 'm' and (value % 10 or value > HOURS * 60)) or (style == 'f' and not 1 <= value <= HOURS):
            raise ValueError('Bad cached WRF time')
    return entries, (root,)


@dataclass
class Candidate:
    kind: str
    path: Path
    cycles: set
    leaf: dict
    dirs: dict

    @property
    def bytes(self):
        return sum(allocated_bytes(row) for row in self.leaf.values())


def allocated_bytes(info):
    return info.st_blocks * 512 if hasattr(info, 'st_blocks') else info.st_size


def snapshot(path, stamp, is_dir=False):
    info = path.lstat()
    check = stat.S_ISDIR if is_dir else stat.S_ISREG
    if not check(info.st_mode) or info.st_mtime >= stamp - DAY or (not is_dir and info.st_nlink != 1):
        raise ValueError('File is recent, linked, or has an unexpected type')
    return info


def make_candidate(kind, path, cycles, leaf, dirs, now):
    if any(time_cycle(cycle).timestamp() > now - 3 * DAY for cycle in cycles):
        return None
    return Candidate(kind, path, cycles,
                     {item: snapshot(item, now) for item in leaf},
                     {item: snapshot(item, now, True) for item in dirs})


def active_inodes(wanted):
    """Catch open files, current directories and memory mappings, by device and inode."""
    if not wanted:
        return set()
    found = set()
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            targets = [proc / 'cwd', *list((proc / 'fd').iterdir())]
        except FileNotFoundError:
            continue
        for target in targets:
            try:
                info = target.stat()
                key = info.st_dev, info.st_ino
                if key in wanted:
                    found.add(key)
            except FileNotFoundError:
                continue
        try:
            with (proc / 'maps').open(encoding='utf-8', errors='replace') as stream:
                for line in stream:
                    fields = line.split(None, 5)
                    if fields[4] == '0':
                        continue
                    major, minor = fields[3].split(':')
                    key = os.makedev(int(major, 16), int(minor, 16)), int(fields[4])
                    if key in wanted:
                        found.add(key)
        except FileNotFoundError:
            continue
    return found


@contextmanager
def lock(path, create):
    import fcntl
    flags = os.O_WRONLY | os.O_CREAT if create else os.O_RDONLY
    try:
        handle = os.open(str(path), flags | os.O_NOFOLLOW, 0o600)
    except FileNotFoundError:
        yield not create
        return
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise ValueError('Invalid forecast lock')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(handle)


def candidates(base, now, indexes, protected, report):
    raw = base / 'wrf_output_10min'
    gpu = base / 'operations/gpu_wrf_runs'
    forcing = base / 'data/gdex_gfs_0p25_global'
    kinds = ((raw, 'raw_wrf'), (gpu, 'gpu_work'), (forcing, 'forcing_gfs'),
             *((root, style) for root, style, _ in indexes))
    for root, kind in kinds:
        for path in files(root):
            try:
                cycle = path.name
                staging = re.fullmatch(r'\.staging-(\d{10})-[0-9a-f]{32}', cycle)
                export = re.fullmatch(r'\.staging-[0-9a-f]{32}', cycle)
                if kind == 'raw_wrf' and (CYCLE.fullmatch(cycle) or staging):
                    if staging:
                        cycle = staging[1]
                    if cycle in protected:
                        continue
                    leaf, dirs = raw_layout(path, cycle, partial=bool(staging))
                    expected = set(range(0, HOURS * 60 + 1, 10))
                    if not staging and indexes[0][2].get(cycle) != expected and not (path / 'gpu_run.json').is_file():
                        continue
                    item = make_candidate(kind, path, {cycle}, leaf, dirs, now)
                elif kind == 'gpu_work' and CYCLE.fullmatch(cycle) and cycle not in protected:
                    if (path.lstat().st_mtime >= now - DAY or not (path / 'gpu_run.json').exists()):
                        continue
                    leaf, dirs = gpu_layout(path, cycle)
                    item = make_candidate(kind, path, {cycle}, leaf, dirs, now)
                elif kind == 'forcing_gfs' and re.fullmatch(r'\d{8}', cycle):
                    members = defaultdict(list)
                    complete, temporary = defaultdict(set), []
                    for member in files(path):
                        match = FORCING.fullmatch(member.name)
                        if not match or not match[1].startswith(cycle) or int(match[2]) > HOURS:
                            raise ValueError('Unrecognized GFS input')
                        batch = match[1]
                        if batch in protected:
                            continue
                        if match[3]:
                            temporary.append((batch, member))
                        else:
                            members[batch].append(member)
                            complete[batch].add(int(match[2]))
                    for batch, entries in members.items():
                        if complete[batch] != set(range(HOURS + 1)):
                            continue
                        try:
                            item = make_candidate(kind, path, {batch}, entries, (), now)
                        except (OSError, ValueError):
                            report['skipped'] += 1
                            continue
                        if item:
                            yield item
                    for batch, member in temporary:
                        try:
                            item = make_candidate('temporary', member, {batch}, (member,), (), now)
                        except (OSError, ValueError):
                            report['skipped'] += 1
                            continue
                        if item:
                            yield item
                    continue
                elif kind in ('m', 'f'):
                    if CACHE_TEMP.fullmatch(cycle):
                        item = make_candidate('temporary', path, set(), (path,), (), now)
                    elif export and kind == 'm':
                        leaves, directories, cycles = [], [path], set()
                        for batch in files(path):
                            if not CYCLE.fullmatch(batch.name) or batch.name in protected:
                                raise ValueError('Unrecognized export staging directory')
                            entries, dirs = npz_layout(batch, batch.name, kind)
                            leaves.extend(entries)
                            directories.extend(dirs)
                            cycles.add(batch.name)
                        item = make_candidate('temporary', path, cycles, leaves, directories, now)
                    elif CYCLE.fullmatch(cycle) and cycle not in protected:
                        published = next(rows for folder, _, rows in indexes if folder == root)
                        leaf, dirs = npz_layout(path, cycle, kind)
                        if cycle in published:
                            for member in leaf:
                                if member.name.endswith('.tmp'):
                                    temp = make_candidate('temporary', member, {cycle}, (member,), (), now)
                                    if temp:
                                        yield temp
                            continue
                        item = make_candidate('retired_wrf_npz', path, {cycle}, leaf, dirs, now)
                    else:
                        continue
                else:
                    continue
                if item is not None:
                    yield item
            except (OSError, ValueError, KeyError, TypeError):
                report['skipped'] += 1


def signature(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_mtime_ns, info.st_size


def identity(info):
    return info.st_dev, info.st_ino


def sweep(base, cache, *, apply=False, now=None):
    now = time.time() if now is None else now
    database = base / 'wind-platform-api/shared/primary/routes.sqlite3'
    custom = base / 'operations/custom_downscale'
    leases = cache / 'leases'
    allowed_parent = base / 'wind-platform-api/shared/primary/forecast'
    if not (directory(base) and directory(cache) and cache.parent == allowed_parent
            and re.fullmatch(r'\d{8}T\d{12}Z', cache.name)):
        raise ValueError('Unexpected active forecast cache path')
    report = dict(apply=apply, candidates=0, removed=0, skipped=0, planned_bytes=0, removed_bytes=0, categories={})
    with lock(custom / 'submit.lock', False) as safe:
        if not safe:
            return dict(report, deferred='custom forecast submission in progress')
        protected = saved_cycles(database) | custom_cycles(custom / 'jobs')
        indexes = [(base / 'data/wrf_platform_cache_10min', 'm'), (base / 'data/wrf_platform_cache', 'f')]
        indexes = [(root, style, read_index(root, style)) for root, style in indexes]
        native = indexes[0][2]
        complete = set(range(0, HOURS * 60 + 1, 10))
        protected |= set(sorted(cycle for cycle, times in native.items() if times == complete)[-2:])
        batch_list = list(candidates(base, now, indexes, protected, report))
    watched = {identity(st) for item in batch_list for st in (*item.leaf.values(), *item.dirs.values())}
    opened = active_inodes(watched)
    if apply:
        leases.mkdir(exist_ok=True)
    if leases.exists() and not directory(leases):
        raise ValueError('Unexpected forecast leases directory')
    for item in batch_list:
        try:
            with ExitStack() as stack:
                if not stack.enter_context(lock(custom / 'submit.lock', False)):
                    report['skipped'] += 1
                    continue
                if item.cycles & (saved_cycles(database) | custom_cycles(custom / 'jobs')):
                    report['skipped'] += 1
                    continue
                if not all(stack.enter_context(lock(leases / ('wrf-' + cycle + '.lock'), apply))
                           for cycle in sorted(item.cycles)):
                    report['skipped'] += 1
                    continue
                if item.kind == 'retired_wrf_npz' and any(
                        item.cycles & read_index(root, style).keys() for root, style, _ in indexes):
                    report['skipped'] += 1
                    continue
                if any(identity(st) in opened for st in (*item.leaf.values(), *item.dirs.values())):
                    report['skipped'] += 1
                    continue
                curr = [(path, snapshot(path, now, is_dir), old)
                        for is_dir, entries in ((True, item.dirs), (False, item.leaf)) for path, old in entries.items()]
                if any(signature(new) != signature(old) for _, new, old in curr):
                    report['skipped'] += 1
                    continue
                result = report['categories'].setdefault(item.kind, dict(candidates=0, removed=0, planned_bytes=0, removed_bytes=0))
                for totals in (report, result):
                    totals['candidates'] += 1
                    totals['planned_bytes'] += item.bytes
                if apply:
                    for path, info in item.leaf.items():
                        path.unlink()
                        for totals in (report, result):
                            totals['removed_bytes'] += allocated_bytes(info)
                    for path in sorted(item.dirs, key=lambda candidate: len(candidate.parts), reverse=True):
                        path.rmdir()
                    if item.kind == 'forcing_gfs' and not files(item.path):
                        item.path.rmdir()
                    for totals in (report, result):
                        totals['removed'] += 1
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            report['skipped'] += 1
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', required=True, type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        if not sys.platform.startswith('linux'):
            raise ValueError('Production cleanup must run on the Linux host')
        result = sweep(BASE, args.cache, apply=args.apply)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        print(json.dumps(dict(apply=args.apply, error=str(exc))))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())

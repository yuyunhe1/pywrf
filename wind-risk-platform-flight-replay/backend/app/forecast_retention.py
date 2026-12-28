"""V3 forecast leases and cache retention. Local and server schedules are separate.

Run `python -m app.forecast_retention` for a read-only local inventory. A
sweep never edits history or the native WRF publication index.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing, ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from threading import Event, RLock, Thread
import time
from weakref import WeakValueDictionary
from uuid import uuid4

from .wrf_native_schema import validate_index

_LOG = logging.getLogger('uvicorn.error')
_DATA = Path(__file__).resolve().parents[2] / 'data'
_DIGEST = re.compile('[a-f0-9]{64}')
_FIELDS = {'grid.json', 'u.npy', 'v.npy', 'lats.npy', 'lons.npy', 'terrain.npy'}
_FRAME = re.compile(r'wrf_d02_(\d{10})_m(\d{5})\.npz')
_GFS = re.compile(r'(?:\d{4}_)?gfs_(\d{8})_(\d{2})z_f(\d{3})_[\w-]+\.grib2')
_LOCK = RLock()
_LEASES = WeakValueDictionary()
_stop = Event()
_worker = None
_state = {'enabled': False, 'running': False}


@lru_cache(maxsize=2048)
def _cycle(value):
    fmt = '%Y%m%d%H' if re.fullmatch(r'\d{10}', value) else '%Y-%m-%d %H:%M UTC'
    return datetime.strptime(value, fmt).strftime('%Y%m%d%H')


def _enabled():
    return (os.getenv('FORECAST_CACHE_CLEANUP') == '1' and os.getenv('PLATFORM_NODE_ROLE', 'local') == 'local'
            and os.getenv('PLATFORM_CLUSTER', 'primary') == 'primary')


def server_enabled():
    # The Linux reader and its spawned planners pin the same physical products.
    # Only the host timer starts a server sweep; never the local hourly thread.
    return (os.getenv('PLATFORM_NODE_ROLE') == 'server' and os.getenv('PLATFORM_CLUSTER') == 'primary'
            and os.getenv('PLATFORM_SERVER_RETENTION') == '1')


def _plain(info, directory=False):
    return ((stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode) and
            not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _directory(path):
    if not _plain(path.lstat(), True) or path.resolve(strict=True) != path.absolute():
        raise ValueError('缓存路径包含链接或重定向')
    return path


def _try_lock(path, exclusive):
    """Pin one byte per live process. A sweeper must take the entire range.

    Windows byte-range locks may extend past EOF. On POSIX use shared flock.
    Closing the handle (also on process exit) releases the lock.
    """
    if os.path.lexists(path) and not _plain(path.lstat()):
        raise ValueError('缓存锁路径无效')
    stream = path.open('a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0 if exclusive else os.getpid() % 0x7fffffff)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 0x7fffffff if exclusive else 1)
        else:
            import fcntl
            fcntl.flock(stream, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        return stream
    except (BlockingIOError, PermissionError):
        stream.close()
        return None
    except Exception:
        stream.close()
        raise


def pin(source, cycle):
    """Call before taking the first snapshot. Product lifetime covers lazy reads."""
    if not cycle or not (_enabled() or server_enabled()) or source not in ('wrf', 'gfs'):
        return None
    from .forecast_store import store_dir
    root = store_dir()
    name = f'{source}-{_cycle(cycle)}'
    key = (root, name)
    with _LOCK:
        existing = _LEASES.get(key)
        if existing is not None:
            return existing
        folder = root / 'leases'
        folder.mkdir(parents=True, exist_ok=True)
        _directory(folder)
        lease = _try_lock(folder / (name+'.lock'), False)
        if lease is None:
            raise OSError('该历史预报批次正在释放，请稍后重试')
        (folder / (name+'.used')).touch()
        _LEASES[key] = lease
        return lease


def _saved(path):
    # Never create or migrate a database to make a cleanup decision.
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+'?mode=ro', uri=True, timeout=1)) as db:
        columns = {r[1] for r in db.execute('PRAGMA table_info(routes)')}
        query = 'SELECT DISTINCT source, cycle FROM routes' if 'source' in columns else "SELECT 'wrf',cycle FROM routes"
        return {(source or 'wrf', _cycle(cycle)) for source, cycle in db.execute(query) if cycle}


def _read(path):
    with path.open(encoding='utf8') as f:
        return json.load(f)


def _catalog(raw):
    path = raw / 'index.json'
    if not _plain(path.lstat()):
        raise ValueError('缺少有效的原生 WRF 索引')
    index = _read(path)
    published = {('wrf', _cycle(c)) for c in validate_index(index)}
    # Do not allow an index which names files from another batch to cause deletion.
    for row in index['files']:
        if row['path'].split('/')[0] != _cycle(row['cycle']):
            raise ValueError('WRF 索引与批次目录不一致')
    return published, max(2880, int(index.get('forecast_duration_minutes', 2880)))


@dataclass
class Batch:
    files: list = field(default_factory=list)
    fields: list = field(default_factory=list)
    gfs: list = field(default_factory=list)
    raw: Path | None = None
    newest: float = 0.
    size: int = 0
    raw_size: int = 0

    def add(self, path, info):
        self.files.append((path, info.st_mtime_ns, info.st_size))
        self.newest = max(self.newest, info.st_mtime)
        self.size += info.st_size


def _entries(folder):
    if not folder.exists():
        return
    _directory(folder)
    with os.scandir(folder) as entries:
        for entry in entries:
            if _stop.is_set():
                raise InterruptedError('stopping')
            yield entry.name, folder / entry.name, entry.stat(follow_symlinks=False)


def _field_files(folder):
    if not _plain(folder.lstat(), True):
        return None
    with os.scandir(folder) as items:
        files = {f.name:f.stat(follow_symlinks=False) for f in items}
    if not (_FIELDS-{'terrain.npy'} <= files.keys() <= _FIELDS and all(_plain(s) for s in files.values())):
        return None
    return files


def _inventory(root, raw, now, horizon):
    from .forecast_store import STORE_SCHEMA
    batches = defaultdict(Batch)
    owners, fields = defaultdict(set), set()
    # Manifests are authoritative for planning. Map-only and prewarmed products
    # can have just a source reference or just a grid.json.
    for name, path, info in _entries(root / 'datasets'):
        if not _plain(info) or not re.fullmatch(r'(gfs_)?[0-9a-f]{24}\.json', name):
            continue
        doc = _read(path)
        if not doc.get('cycle') or doc.get('source') not in ('wrf', 'gfs') or path.stem != doc.get('dataset_id'):
            continue
        batch = doc['source'], _cycle(doc['cycle'])
        batches[batch].add(path, info)
        for item in doc['sources']:
            digest = item['sha256']
            owners[digest].add(batch)
            fields.add((digest, doc['derived_schema'], doc['level']))

    refs = defaultdict(list)
    for name, path, info in _entries(root / 'sources' / 'references'):
        if not _plain(info) or not re.fullmatch(r'[0-9a-f]{64}\.json', name):
            continue
        doc = _read(path)
        digest = doc['digest']
        filename = Path(doc['source'][1]).name
        wrf, gfs = _FRAME.fullmatch(filename), _GFS.fullmatch(filename)
        if wrf:
            owners[digest].add(('wrf', _cycle(wrf[1])))
        elif gfs:
            owners[digest].add(('gfs', _cycle(gfs[1]+gfs[2])))
        refs[digest].append((path, info))

    # Derive the common product names exactly as Product does, so a warm
    # sweep need not open tens of thousands of tiny grid.json files.
    known = {}
    for digest in owners:
        fields.add((digest, STORE_SCHEMA, '100m AGL'))
    for digest, schema, level in fields:
        if len(owners[digest]) == 1:
            batch, = owners[digest]
            key = hashlib.sha256(json.dumps([schema, batch[0], digest, level]).encode()).hexdigest()
            known[key] = batch
    for name, path, info in _entries(root / 'fields'):
        if not _DIGEST.fullmatch(name) or not _plain(info, True):
            continue
        files = _field_files(path)
        if not files:
            continue
        batch = known.get(name)
        if batch is None:
            meta = _read(path / 'grid.json')
            match = re.fullmatch(r'(WRF cache|GFS GRIB2): ([0-9a-f]{64})\.(npz|grib2)', meta.get('source',''))
            if not match or not meta.get('cycle'):
                continue
            batch = ('wrf' if match[3]=='npz' else 'gfs'), _cycle(meta['cycle'])
            owners[match[2]].add(batch)
            if len(owners[match[2]]) > 1:
                continue
        record = batches[batch]
        record.fields.append(path)
        record.newest = max(record.newest, info.st_mtime, *(f.st_mtime for f in files.values()))
        record.size += sum(f.st_size for f in files.values())
    for name, path, info in _entries(root / 'sources'):
        if not _plain(info) or not re.fullmatch(r'[a-f0-9]{64}\.(npz|grib2)', name):
            continue
        digest = path.stem
        if len(owners[digest]) != 1:  # orphaned or shared across batches
            continue
        batch, = owners[digest]
        if (path.suffix == '.npz') != (batch[0] == 'wrf'):
            continue
        batches[batch].add(path, info)
        for ref, ref_info in refs[digest]:
            batches[batch].add(ref, ref_info)

    # The local mirror is the only native directory in scope. Forecast age
    # alone cannot retire a still-published or recently downloaded batch.
    if raw is None:
        return batches  # Server WRF publication is mounted read-only.
    for name, path, info in _entries(raw):
        if not _plain(info, True) or not re.fullmatch(r'\d{10}', name):
            continue
        began = datetime.strptime(name, '%Y%m%d%H').replace(tzinfo=timezone.utc).timestamp()
        if began + horizon*60 >= now:
            continue
        files = _raw_files(path, horizon)
        if files:
            record = batches['wrf', name]
            record.raw = path
            record.raw_size = sum(f.st_size for f in files.values())
            record.newest = max(record.newest, info.st_mtime, *(f.st_mtime for f in files.values()))
    return batches


def _raw_files(path, horizon):
    if not _plain(path.lstat(), True):
        return None
    files = {}
    with os.scandir(path) as entries:
        for e in entries:
            match = _FRAME.fullmatch(e.name)
            info = e.stat(follow_symlinks=False)
            if (not match or match[1] != path.name or int(match[2]) % 10 or int(match[2]) > horizon
                    or not _plain(info)):
                return None  # partial write, unknown file, symlink or reparse point
            files[e.name] = info
    return files


def _gfs_files(mirror, managed, now, batches, *, server=False):
    """Inventory verified mirror objects and marker-owned downloader batches only."""
    groups, latest = defaultdict(list), set()
    for name, folder, info in _entries(mirror):
        if not _DIGEST.fullmatch(name) or not _plain(info, True):
            continue
        for filename, path, obj in _entries(folder):
            m = _GFS.fullmatch(filename)
            if m and _plain(obj):
                groups[_cycle(m[1]+m[2])].append((path, obj, int(m[3])))
    index = mirror / 'published.json'
    if index.exists():
        if not _plain(index.lstat()):
            raise ValueError('无效 GFS 镜像索引')
        published = _read(index)
        for cycle, names in published.items():
            if _cycle(cycle) != cycle or not isinstance(names, list):
                raise ValueError('无效 GFS 镜像索引')
            for relative in names:
                parent, filename = relative.split('/')
                m = _GFS.fullmatch(filename)
                if not _DIGEST.fullmatch(parent) or not m or m[1]+m[2] != cycle:
                    raise ValueError('GFS 镜像与批次不一致')
        if published:
            latest.add(('gfs', max(published)))
    owned = set()
    for name, folder, info in _entries(managed):
        if not re.fullmatch(r'\d{10}', name) or not _plain(info, True):
            continue
        marker = folder / '.v2-hourly'
        if not marker.exists() or not _plain(marker.lstat()) or marker.read_text() != name:
            continue
        objects = []
        for filename, path, obj in _entries(folder):
            if path == marker:
                continue
            m = _GFS.fullmatch(filename.removesuffix('.meta.json'))
            if not m or m[1]+m[2] != name or not _plain(obj):
                break
            objects.append((path, obj, int(m[3])))
        else:
            owned.add(name)
            groups[name].extend([*objects, (marker, marker.stat(), 0)])
    if server:
        # Old server releases wrote the China hourly series directly into /gfs.
        # Never walk arbitrary subfolders, nor consider imported GRIB files.
        for name, path, info in _entries(managed.parent):
            m = _GFS.fullmatch(name.removesuffix('.meta.json'))
            if (m and _plain(info) and name.endswith(('_china_windcheck.grib2', '_china_windcheck.grib2.meta.json'))):
                groups[_cycle(m[1]+m[2])].append((path, info, int(m[3])))
        latest.update(('gfs', key) for key in sorted(groups)[-2:])
        latest.update(('gfs', key) for key in sorted(owned)[-2:])
    elif owned:
        latest.add(('gfs', max(owned)))
    for name, rows in groups.items():
        stamp = datetime.strptime(name,'%Y%m%d%H').replace(tzinfo=timezone.utc).timestamp()
        if stamp + 3600*max(36, max(h for _,_,h in rows)) >= now:
            latest.add(('gfs', name))
            continue
        record = batches['gfs', name]
        for path, info, _ in rows:
            record.gfs.append((path, info.st_mtime_ns, info.st_size))
            record.newest = max(record.newest, info.st_mtime)
            record.raw_size += info.st_size
    return latest


def _withdraw_gfs(mirror, cycle):
    path = mirror/'published.json'
    if not path.exists():
        return
    published = _read(path)
    if cycle not in published:
        return
    if cycle == max(published):
        raise ValueError('保留最后可用的 GFS 镜像')
    del published[cycle]
    temp = mirror / (uuid4().hex+'.tmp')
    try:
        with temp.open('x', encoding='utf8') as f:
            json.dump(published, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _remove(path, report, category):
    try:
        info = path.lstat()
        if not _plain(info):
            raise ValueError('文件类型已改变')
        path.unlink()
        report[category] += info.st_size
        report['files_removed'] += 1
    except FileNotFoundError:
        pass


def _retire(record, key, root, raw, mirror, managed, horizon, cutoff, report):
    # Revalidate each parent and file before removing anything. Never follow
    # reference paths from manifests. Only fixed-format names from scandir.
    for parent in {p.parent for p,_,_ in record.files+record.gfs}:
        _directory(parent)
    for path, stamp, size in record.files+record.gfs:
        info = path.lstat()
        if not _plain(info) or (info.st_mtime_ns, info.st_size) != (stamp, size):
            raise ValueError('扫描后文件已改变')
    if record.raw:
        if record.raw != raw/key[1]:
            raise ValueError('WRF 目录不匹配')
        _directory(record.raw)
        raw_files = _raw_files(record.raw, horizon)
        if not raw_files or any(s.st_mtime >= cutoff for s in raw_files.values()):
            raise ValueError('WRF 批次已改变')
    if record.fields:
        _directory(root/'fields')
    for folder in record.fields:
        files = _field_files(folder)
        if not files or any(s.st_mtime >= cutoff for s in files.values()):
            raise ValueError('派生目录已改变')
        # Detach the whole product atomically. Even after a forced shutdown
        # the next reader can rebuild it; abandoned staging files are swept.
        staging = folder.with_name(folder.name+'-'+uuid4().hex)
        if folder.parent != root/'fields' or staging.parent != folder.parent or not _DIGEST.fullmatch(folder.name):
            raise ValueError('派生目录越界')
        folder.rename(staging)
        for name in files:
            _remove(staging/name, report, 'derived_bytes')
        staging.rmdir()
        _remove(folder.with_suffix('.lock'), report, 'derived_bytes')
    # Delete reference metadata last so an interrupted sweep can resume.
    for path, _, _ in sorted(record.files, key=lambda item:item[0].suffix=='.json'):
        _remove(path, report, 'derived_bytes')
    if record.raw:
        for name in raw_files:
            _remove(record.raw/name, report, 'wrf_bytes')
        record.raw.rmdir()
    if record.gfs:
        _withdraw_gfs(mirror, key[1])
        for path, _, _ in record.gfs:
            _remove(path, report, 'gfs_bytes')
        for folder in {path.parent for path,_,_ in record.gfs}:
            if (folder.parent in (mirror, managed) and not any(folder.iterdir())):
                folder.rmdir()


def _recent(folder, key, cutoff):
    path = folder / ('-'.join(key)+'.used')
    return path.exists() and path.stat().st_mtime >= cutoff


def sweep(root, raw, mirror, managed, database, *, apply=False, now=None, hours=24, server=False):
    """Inventory first, then recheck ownership and indices one batch at a time."""
    from . import wrf_cache_provider as wrf, gfs_provider as gfs, gfs_downloader
    now = time.time() if now is None else now
    cutoff = now - 3600*max(1,hours)
    for folder in (root, raw, mirror, managed):
        if folder.exists():
            _directory(folder)
    if len(set((root, raw, mirror, managed))) != 4:
        raise ValueError('缓存目录重叠')
    saved = _saved(database)
    published, horizon = _catalog(raw) if raw.exists() else (set(),2880)
    index_stat = (raw/'index.json').stat().st_mtime_ns if raw.exists() else None
    batches = _inventory(root, None if server else raw, now, horizon)
    published |= _gfs_files(mirror, managed, now, batches, server=server)
    if server:
        # Do not remove a still-valid cache, even if a raw file has rotated.
        for source, cycle in batches:
            stamp = datetime.strptime(cycle, '%Y%m%d%H').replace(tzinfo=timezone.utc).timestamp()
            if stamp + (horizon * 60 if source == 'wrf' else 36 * 3600) >= now:
                published.add((source, cycle))
    leases = root/'leases'
    if apply:
        leases.mkdir(parents=True, exist_ok=True)
        _directory(leases)
    report = dict(retention_hours=hours, saved_batches=len(saved), protected=0, candidates=0,
                  planned_derived=0, planned_wrf=0, planned_gfs=0, retired=0, skipped=0,
                  files_removed=0, derived_bytes=0, wrf_bytes=0, gfs_bytes=0, temporary_bytes=0)
    for key, record in sorted(batches.items()):
        if _stop.is_set():
            break
        if key in published or key in saved or record.newest >= cutoff or _recent(leases,key,cutoff):
            report['protected'] += 1
            continue
        report['candidates'] += 1
        report['planned_derived'] += record.size
        report['planned_'+key[0]] += record.raw_size
        if not apply:
            continue
        try:
            with ExitStack() as stack:
                if key[0]=='wrf':
                    if not wrf.SYNC_LOCK.acquire(blocking=False):
                        report['skipped'] += 1
                        continue
                    stack.callback(wrf.SYNC_LOCK.release)
                    if raw.exists() and (raw/'index.json').stat().st_mtime_ns != index_stat:
                        current, horizon = _catalog(raw)
                        published |= current
                        index_stat = (raw/'index.json').stat().st_mtime_ns
                        if horizon*60+datetime.strptime(key[1],'%Y%m%d%H').replace(tzinfo=timezone.utc).timestamp() >= now:
                            report['skipped'] += 1
                            continue
                elif record.gfs:
                    if gfs_downloader.status()['running']:
                        report['skipped'] += 1
                        continue
                    if mirror.exists():
                        guard = _try_lock(mirror/'.retention.lock', True)
                        if guard is None:
                            report['skipped'] += 1
                            continue
                        stack.enter_context(guard)
                held = _try_lock(leases/('-'.join(key)+'.lock'), True)
                if held is None:
                    report['skipped'] += 1
                    continue
                stack.enter_context(held)
                if key in published or key in _saved(database) or _recent(leases,key,cutoff):
                    report['skipped'] += 1
                    continue
                _retire(record,key,root,raw,mirror,managed,horizon,cutoff,report)
                report['retired'] += 1
        except (OSError, ValueError, sqlite3.Error) as exc:
            _LOG.warning('Cache retention deferred %s: %s', key, exc)
            report['skipped'] += 1
    if report['gfs_bytes']:
        if server:
            # The long-lived API invalidates its file list on the directory mtime.
            os.utime(managed, None)
        else:
            gfs.refresh_file_index()
    if apply and not _stop.is_set():
        _prune_temporary(root, None if server else raw, cutoff, report)
    report['removed_bytes'] = sum(report[k] for k in ('derived_bytes','wrf_bytes','gfs_bytes','temporary_bytes'))
    return report


def local_sweep(apply=False):
    from .forecast_store import store_dir
    from .route_storage import DB_PATH
    from .wrf_cache_provider import cache_dir
    from .gfs_provider import managed_data_dir
    root = _DATA/'forecast_derived'
    raw = _DATA/'wrf_platform_cache_10min'
    mirror = _DATA.parents[1]/'data/platform_gateway/gfs-hourly-mirror'
    managed = _DATA/'gfs_hourly'
    if (store_dir()!=root or cache_dir()!=raw or managed_data_dir()!=managed or
            Path(os.getenv('PLATFORM_GFS_MIRROR',mirror)).resolve()!=mirror or
            DB_PATH.resolve()!=_DATA.parent/'backend/routes.sqlite3'):
        raise ValueError('非标准平台数据目录，跳过自动清理')
    return sweep(root,raw,mirror,managed,DB_PATH,apply=apply,
                 hours=max(1,int(os.getenv('FORECAST_CACHE_RETENTION_HOURS','24'))))


def _prune_temporary(root, raw, cutoff, report):
    """Clean abandoned writes by exact producer names, never arbitrary trees."""
    from .wrf_cache_provider import SYNC_LOCK
    def remove(path):
        if path.lstat().st_mtime < cutoff:
            _remove(path, report, 'temporary_bytes')

    for folder in (root/'datasets', root/'sources', root/'sources/references'):
        for name, path, info in _entries(folder):
            if _plain(info) and re.fullmatch(r'[a-f0-9]{32}\.tmp',name):
                remove(path)
    # An interrupted decoder leaves a digest-UUID directory. For in-memory
    # transfers only numbered frames with known array names are eligible.
    for kind in ('fields','transports'):
        for name, path, info in _entries(root/kind):
            pattern = r'[a-f0-9]{64}-[a-f0-9]{32}' if kind=='fields' else r'[a-f0-9]{32}'
            if not _plain(info, True) or not re.fullmatch(pattern,name) or info.st_mtime>=cutoff:
                continue
            if kind=='transports':
                parts = list(_entries(path))
                if any(not n.isdigit() or not _plain(s,True) or s.st_mtime>=cutoff for n,_,s in parts):
                    continue
                folders = [p for _,p,_ in parts]
            else:
                folders = [path]
            entries = [entry for folder in folders for entry in _entries(folder)]
            if any(n not in _FIELDS or not _plain(s) or s.st_mtime>=cutoff for n,_,s in entries):
                continue
            for _,file,_ in entries:
                remove(file)
            for folder in folders:
                folder.rmdir()
            if kind=='transports':
                path.rmdir()
    if raw is not None and SYNC_LOCK.acquire(blocking=False):
        try:
            for name, path, info in _entries(raw):
                if _plain(info) and re.fullmatch(r'index\.[a-f0-9]{32}\.tmp',name):
                    remove(path)
                if _plain(info,True) and re.fullmatch(r'\d{10}',name):
                    for filename, file, obj in _entries(path):
                        if _plain(obj) and re.fullmatch(r'wrf_d02_'+name+r'_m\d{5}\.npz\.[a-f0-9]{32}\.part',filename):
                            remove(file)
        finally:
            SYNC_LOCK.release()


def status():
    with _LOCK:
        return _state.copy()


def _run():
    interval = max(300, int(os.getenv('FORECAST_CACHE_CLEANUP_INTERVAL_SECONDS','3600')))
    delay = 15
    while not _stop.wait(delay):
        began = time.monotonic()
        with _LOCK:
            _state.update(running=True, error=None)
        try:
            root = _DATA/'forecast_derived'
            root.mkdir(exist_ok=True)
            _directory(root)
            handle = _try_lock(root/'.cleanup.lock', True)
            if handle is None:
                continue
            with handle:
                report = local_sweep(apply=True)
                with _LOCK:
                    _state.update(last_run=datetime.now(timezone.utc).isoformat(), last_report=report,
                                  free_bytes=shutil.disk_usage(root).free)
                _LOG.info('Forecast retention: %s', report)
        except Exception as exc:
            if not _stop.is_set():
                _LOG.warning('Deferred platform cache cleanup: %s', exc)
                with _LOCK:
                    _state.update(error=type(exc).__name__)
        finally:
            with _LOCK:
                _state.update(running=False, duration_seconds=round(time.monotonic()-began,2))
                delay = min(interval,300) if _state['error'] or _state.get('last_report',{}).get('skipped') else interval


def start():
    global _worker
    if not _enabled():
        return
    with _LOCK:
        if _worker and _worker.is_alive():
            return
        _stop.clear()
        _state.update(enabled=True)
        _worker = Thread(target=_run, daemon=True, name='forecast-retention')
        _worker.start()


def shutdown():
    if _worker:
        _stop.set()
        _worker.join(timeout=3)


if __name__=='__main__':
    print(json.dumps(local_sweep(),indent=2))

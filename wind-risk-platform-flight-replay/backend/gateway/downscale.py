"""Submit custom WRF jobs on the forecast server and cache their viewed frames."""

from collections import Counter
from contextlib import asynccontextmanager, contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
from threading import BoundedSemaphore, Lock, RLock
import time
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
import paramiko
from starlette.concurrency import run_in_threadpool

from app.forecast_retention import _try_lock
from app.wrf_native_schema import validate_index
from server_wrf_10min.custom_inputs import HOURS, PLATFORM_BOUNDS, validate_request
from . import downscale_frames


ROOT = '/root/pyWRF-automation/operations/custom_downscale'
COMMAND = '/opt/miniconda3/envs/pywrf/bin/python3.7 ' + ROOT + '/current/custom_queue.py'
JOB_ID = re.compile(r'[a-f0-9]{32}')
CACHED_FILE = re.compile(r'index\.json|[a-f0-9]{64}\.npz|[a-f0-9]{32}\.part')
MAX_PAYLOAD = 1024
MAX_STATUS = 32 * 1024
MAX_INDEX = 512 * 1024
MAX_FRAME = 128 * 1024 ** 2
CACHE_TTL = 24 * 60 * 60
LOG = logging.getLogger('uvicorn.error')


def _job_id(value):
    if not JOB_ID.fullmatch(value):
        raise HTTPException(404, '找不到该自定义降尺度任务')
    return value


def _json_dict(data):
    obj = json.loads(data)
    if not isinstance(obj, dict):
        raise ValueError('Expected a JSON object')
    return obj


class SSHDownscale:
    """One host-verified SSH transport, with separate lanes for commands and downloads."""

    def __init__(self):
        self._client = None
        self._connection_lock = Lock()
        self._control = BoundedSemaphore(3)
        self._frames = BoundedSemaphore(2)

    def _connect(self):
        with self._connection_lock:
            transport = self._client.get_transport() if self._client else None
            if transport and transport.is_active():
                return self._client
            if self._client:
                self._client.close()
                self._client = None
            key = os.getenv('PLATFORM_SSH_KEY') or next((str(path) for path in (
                Path.home() / '.ssh' / 'pywrf_server_ed25519', Path.home() / '.ssh' / 'gdex_proxy_ed25519'
            ) if path.is_file()), None)
            if key is None:
                raise HTTPException(503, '未配置远程降尺度连接，请联系平台管理员')
            host = os.getenv('PLATFORM_SSH_HOST', '10.129.59.14')
            client = paramiko.SSHClient()
            try:
                client.load_system_host_keys(str(Path.home() / '.ssh' / 'known_hosts'))
                client.connect(host, username='root', key_filename=key, allow_agent=False, look_for_keys=False,
                               timeout=5, banner_timeout=5, auth_timeout=5)
                transport = client.get_transport()
                transport.channel_timeout = 6
                transport.set_keepalive(15)
            except FileNotFoundError as exc:
                client.close()
                raise HTTPException(503, '远程降尺度连接未完成主机登记，请联系平台管理员') from exc
            except BaseException:
                client.close()
                raise
            self._client = client
            return client

    def close(self):
        with self._connection_lock:
            if self._client:
                self._client.close()
                self._client = None

    @contextmanager
    def _session(self, slots):
        if not slots.acquire(timeout=0.5):
            raise HTTPException(429, '远程降尺度连接繁忙，请稍后重试')
        try:
            yield self._connect()
        except FileNotFoundError as exc:
            raise HTTPException(404, '找不到该任务的数据，任务可能已过期') from exc
        except (OSError, EOFError, paramiko.SSHException) as exc:
            raise HTTPException(503, '暂时无法连接远程降尺度服务，请稍后重试') from exc
        finally:
            slots.release()

    def command(self, action, payload=None):
        if action not in {'options', 'submit'}:
            raise ValueError('Unsupported downscaling command')
        with self._session(self._control) as client:
            stdin, stdout, _ = client.exec_command(COMMAND + ' ' + action, timeout=12)
            with stdout.channel:
                if payload is not None:
                    stdin.write(json.dumps(payload, allow_nan=False).encode())
                    stdin.flush()
                stdout.channel.shutdown_write()
                try:
                    data = stdout.read(MAX_STATUS + 1)
                    if len(data) > MAX_STATUS:
                        raise ValueError('Worker response too large')
                    response = _json_dict(data)
                except (UnicodeError, ValueError) as exc:
                    raise HTTPException(502, '远程降尺度服务返回异常') from exc
                if 'error' in response:
                    code, detail = response['error'], response.get('detail')
                    if code in (400, 409, 422, 429, 503) and isinstance(detail, str):
                        raise HTTPException(code, detail)
                    raise HTTPException(502, '远程降尺度服务返回异常')
                return response

    @contextmanager
    def _sftp(self, slots):
        with self._session(slots) as client, client.open_sftp() as sftp:
            sftp.get_channel().settimeout(12)
            yield sftp

    def read_json(self, job_id, relative_path, limit):
        remote_path = f'{ROOT}/jobs/{_job_id(job_id)}/{relative_path}'
        with self._sftp(self._control) as sftp, sftp.open(remote_path, 'rb') as stream:
            data = stream.read(limit + 1)
        try:
            if len(data) > limit:
                raise ValueError('Oversized worker metadata')
            return _json_dict(data)
        except (UnicodeError, ValueError) as exc:
            raise HTTPException(502, '远程降尺度任务的数据索引无效') from exc

    def download(self, job_id, row, staging):
        path = f"{ROOT}/jobs/{_job_id(job_id)}/product/{row['path']}"
        size, digest = row['size_bytes'], hashlib.sha256()
        received = 0
        with self._sftp(self._frames) as sftp, sftp.open(path, 'rb') as source, staging.open('xb') as target:
            if source.stat().st_size != size:
                raise HTTPException(502, '远程风场文件大小与索引不一致')
            source.prefetch(size, max_concurrent_requests=12)
            while received < size:
                chunk = source.read(min(256 * 1024, size - received))
                if not chunk:
                    break
                target.write(chunk)
                digest.update(chunk)
                received += len(chunk)
        if received != size or digest.hexdigest() != row['sha256']:
            raise HTTPException(502, '远程风场文件校验失败，请重新加载')


def _regular(path):
    # Junctions are directory reparse points on Windows and are not symlinks.
    return not (path.is_symlink() or getattr(path, 'is_junction', lambda: False)())


def _validate_index(job_id, index):
    try:
        batches = validate_index(index, complete=False)
        if index.get('job_id') != job_id or len(batches) != 1:
            raise ValueError('Expected products for exactly one job and cycle')
        duration = index['forecast_duration_minutes']
        minutes = next(iter(batches.values()))
        if type(duration) is not int or duration not in tuple(hours * 60 for hours in HOURS) or not minutes:
            raise ValueError('Wrong time horizon')
        if minutes != set(range(min(minutes), min(minutes) + duration + 1, 10)):
            raise ValueError('Missing native frame')
        for row in index['files']:
            if type(row['size_bytes']) is not int or not 0 < row['size_bytes'] <= MAX_FRAME:
                raise ValueError('Unexpected frame size')
        validate_request(dict(index['bounds'], hours=duration // 60), PLATFORM_BOUNDS)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, '远程自定义风场索引不完整') from exc
    return index


class DownscaleCache:
    """Private, expiring cache of viewed frames. Publish only verified bytes."""

    def __init__(self, state_dir, remote, reserve_bytes=None):
        self.root = Path(state_dir).resolve() / 'custom-downscale'
        self.remote = remote
        self.reserve = (max(0, int(os.getenv('FORECAST_DISK_RESERVE_GIB', '10'))) * 1024 ** 3
                        if reserve_bytes is None else reserve_bytes)
        self._lock = RLock()
        self._lanes = tuple(Lock() for _ in range(31))
        self._active = Counter()
        self._leases = {}
        self._reserved = 0

    def _job_lease(self, job_id, *, exclusive):
        locks = self.root / '.leases'
        locks.mkdir(exist_ok=True, parents=True)
        if not _regular(locks):
            raise OSError('Invalid custom downscale lease directory')
        path = locks / (job_id + '.lock')
        if not _regular(path):
            raise OSError('Invalid custom downscale lease path')
        return _try_lock(path, exclusive)

    @contextmanager
    def _job_folder(self, job_id):
        with self._lock:
            folder = self.root / _job_id(job_id)
            if not (_regular(self.root) and _regular(folder)):
                raise HTTPException(503, '自定义风场缓存目录不可用')
            if not self._active[job_id]:
                lease = self._job_lease(job_id, exclusive=False)
                if lease is None:
                    raise HTTPException(503, '自定义风场缓存正在清理，请稍后重试')
                self._leases[job_id] = lease
            self._active[job_id] += 1
        try:
            yield folder
        finally:
            with self._lock:
                try:
                    if folder.is_dir():
                        os.utime(folder, None)
                finally:
                    self._active[job_id] -= 1
                    if not self._active[job_id]:
                        del self._active[job_id]
                        self._leases.pop(job_id).close()

    def _jobs(self):
        if not self.root.is_dir() or not _regular(self.root):
            return []
        rows = []
        for item in self.root.iterdir():
            if JOB_ID.fullmatch(item.name) and not self._active[item.name] and _regular(item) and item.is_dir():
                try:
                    rows.append((item.stat().st_mtime, item))
                except FileNotFoundError:
                    continue
        return [item for _, item in sorted(rows)]

    def _remove(self, folder, *, remove_index, cutoff=None, apply=True):
        if self._active[folder.name] or not (_regular(self.root) and _regular(folder)):
            return None
        lease = self._job_lease(folder.name, exclusive=True) if apply else None
        if apply and lease is None:
            return None
        try:
            when = folder.stat()
            files = [p for p in folder.iterdir() if CACHED_FILE.fullmatch(p.name) and _regular(p) and p.is_file()]
            infos = [path.stat() for path in files]
            if cutoff is not None and any(info.st_mtime >= cutoff for info in [when, *infos]):
                return None
            if apply:
                for path in files:
                    if remove_index or path.name != 'index.json':
                        path.unlink(missing_ok=True)
                if remove_index and not any(folder.iterdir()):
                    folder.rmdir()
                elif not remove_index:
                    os.utime(folder, ns=(when.st_atime_ns, when.st_mtime_ns))
            return sum(info.st_size for info in infos)
        finally:
            if lease:
                lease.close()

    def prune(self, *, apply=True):
        with self._lock:
            cutoff = time.time() - CACHE_TTL
            report = dict(expired_jobs=0, bytes=0, skipped=0)
            for folder in self._jobs():
                try:
                    if folder.stat().st_mtime >= cutoff:
                        continue
                    size = self._remove(folder, remove_index=True, cutoff=cutoff, apply=apply)
                except FileNotFoundError:
                    continue
                except (OSError, ValueError):
                    LOG.warning('Could not prune custom downscale cache folder %s', folder.name, exc_info=True)
                    size = None
                if size is None:
                    report['skipped'] += 1
                else:
                    report['expired_jobs'] += 1
                    report['bytes'] += size
            return report

    @contextmanager
    def _disk_space(self, size):
        with self._lock:
            needed = self.reserve + size + self._reserved
            if shutil.disk_usage(self.root).free < needed:
                self.prune()
                for folder in self._jobs():
                    if shutil.disk_usage(self.root).free >= needed:
                        break
                    if time.time() - folder.stat().st_mtime > 5 * 60:
                        self._remove(folder, remove_index=False)
                if shutil.disk_usage(self.root).free < needed:
                    raise HTTPException(507, '本机缓存空间不足，暂时无法加载自定义风场')
            self._reserved += size
        try:
            yield
        finally:
            with self._lock:
                self._reserved -= size

    def _status(self, job_id):
        status = self.remote.read_json(job_id, 'status.json', MAX_STATUS)
        if status.get('job_id') != job_id or status.get('status') not in ('queued', 'running', 'completed', 'failed'):
            raise HTTPException(502, '远程降尺度任务状态无效')
        return status

    def status(self, job_id):
        return self._status(_job_id(job_id))

    def _manifest(self, job_id, folder):
        target = folder / 'index.json'
        with self._lanes[hash(job_id) % len(self._lanes)]:
            if _regular(target) and target.is_file():
                try:
                    return _validate_index(job_id, _json_dict(target.read_bytes()))
                except (ValueError, OSError, HTTPException):
                    target.unlink(missing_ok=True)
            status = self._status(job_id)
            if status['status'] != 'completed':
                raise HTTPException(409, '该任务尚无可查看的风场')
            index = _validate_index(job_id, self.remote.read_json(job_id, 'product/index.json', MAX_INDEX))
            encoded = json.dumps(index, ensure_ascii=False, allow_nan=False).encode()
            folder.mkdir(exist_ok=True, parents=True)
            staging = folder / (uuid4().hex + '.part')
            with self._disk_space(len(encoded)):
                try:
                    staging.write_bytes(encoded)
                    staging.replace(target)
                finally:
                    staging.unlink(missing_ok=True)
            return index

    def _frame(self, job_id, folder, row):
        digest = row['sha256']
        target = folder / (digest + '.npz')
        with self._lanes[hash((job_id, digest)) % len(self._lanes)]:
            if (_regular(target) and target.is_file() and target.stat().st_size == row['size_bytes']
                    and self._verify(target, digest)):
                return target
            staging = folder / (uuid4().hex + '.part')
            with self._disk_space(row['size_bytes']):
                try:
                    self.remote.download(job_id, row, staging)
                    staging.replace(target)
                finally:
                    staging.unlink(missing_ok=True)
            return target

    @staticmethod
    def _verify(path, digest):
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest() == digest

    def load_product(self, job_id, minute, valid_time):
        with self._job_folder(job_id) as folder:
            index = self._manifest(job_id, folder)
            if minute is None and valid_time is None:
                return index, None
            row = downscale_frames.frame_record(index, minute, valid_time)
            return index, self._frame(job_id, folder, row)


async def _request_payload(request):
    if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
        raise HTTPException(415, '请提交 JSON 格式的降尺度配置')
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_PAYLOAD:
            raise HTTPException(413, '降尺度配置内容过长')
        data.extend(chunk)
    try:
        return validate_request(json.loads(data), PLATFORM_BOUNDS)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise HTTPException(422, '降尺度配置格式无效') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def router(state_dir, *, remote=None, reserve_bytes=None):
    remote = remote if remote is not None else SSHDownscale()
    cache = DownscaleCache(state_dir, remote, reserve_bytes)

    @asynccontextmanager
    async def lifespan(_):
        try:
            yield
        finally:
            await run_in_threadpool(remote.close)

    api = APIRouter(lifespan=lifespan)

    @api.get('/api/downscale/options')
    async def options():
        result = await run_in_threadpool(remote.command, 'options')
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @api.post('/api/downscale/jobs', status_code=202)
    async def submit(request: Request):
        payload = await _request_payload(request)
        return await run_in_threadpool(remote.command, 'submit', payload)

    @api.get('/api/downscale/jobs/{job_id}')
    async def status(job_id: str):
        result = await run_in_threadpool(cache.status, job_id)
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    async def product(job_id, minute, valid_time):
        try:
            return await run_in_threadpool(cache.load_product, job_id, minute, valid_time)
        except OSError as exc:
            raise HTTPException(503, '暂时无法读取自定义风场缓存，请稍后重试') from exc

    api.include_router(downscale_frames.router(product, lease=cache._job_folder))
    return api

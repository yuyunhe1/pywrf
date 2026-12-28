from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
import os
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from app.wrf_native_schema import NATIVE_WRF_TIME_MODEL
from gateway.downscale import CACHE_TTL, COMMAND, ROOT, DownscaleCache, SSHDownscale, router


JOB = 'a' * 32
REGION = dict(west=117.4, south=31.6, east=118.4, north=32.5)
FRAME = b'known-wind-frame-bytes'
MODEL = NATIVE_WRF_TIME_MODEL
MARKER = '2026-12-27 06:00 UTC'


def _manifest():
    rows = []
    cycle = datetime(2026, 12, 27, 6, tzinfo=timezone.utc)
    for minute in range(40, 401, 10):
        valid = (cycle + timedelta(minutes=minute)).strftime('%Y-%m-%d %H:%M UTC')
        rows.append(dict(cycle=MARKER, valid_time=valid, forecast_minutes=minute, output_interval_seconds=600,
                         wind_time_model=MODEL, sha256=hashlib.sha256(FRAME).hexdigest(), size_bytes=len(FRAME),
                         path=f'2026122706/wrf_d02_2026122706_m{minute:05d}.npz'))
    return dict(job_id=JOB, levels=['100m AGL'], bounds=REGION, files=rows,
                forecast_duration_minutes=360, wind_time_model=MODEL, output_interval_seconds=600)


class FakeRemote:
    def __init__(self):
        self.commands = []
        self.transfers = []
        self.status = 'queued'
        self.index = _manifest()
        self.offline = False
        self.closed = False

    def command(self, action, payload=None):
        self.commands.append((action, payload))
        if action == 'options':
            return dict(cycle='2026-12-27T06:00:00Z', bounds=REGION, hours=[6, 12, 24])
        return dict(job_id=JOB, status=self.status)

    def read_json(self, job, filename, limit):
        if job != JOB:
            raise HTTPException(404, '任务不存在')
        if self.offline:
            raise HTTPException(503, '暂时无法连接远程服务')
        if filename == 'status.json':
            return dict(job_id=JOB, status=self.status)
        assert filename == 'product/index.json'
        return self.index

    def download(self, job, row, destination):
        self.transfers.append((job, row['forecast_minutes']))
        destination.write_bytes(FRAME)

    def close(self):
        self.closed = True


def test_validation_precedes_remote_submit_and_polling_survives_disconnect(tmp_path):
    remote = FakeRemote()
    app = FastAPI()
    app.include_router(router(tmp_path, remote=remote, reserve_bytes=0))
    with TestClient(app) as browser:
        selected = browser.get('/api/downscale/options')
        assert selected.status_code == 200 and selected.json()['hours'] == [6, 12, 24]
        assert remote.commands == [('options', None)]
        assert browser.post('/api/downscale/jobs', content='{}').status_code == 415
        assert browser.post('/api/downscale/jobs', json={'too_long': 'a' * 1024}).status_code == 413
        for fields in (dict(cores=256), dict(west=80), dict(hours=4), dict(east='118.4')):
            assert browser.post('/api/downscale/jobs', json={**REGION, 'hours': 6, **fields}).status_code == 422
        assert remote.commands == [('options', None)]
        response = browser.post('/api/downscale/jobs', json=dict(REGION, hours=6))
        assert response.status_code == 202 and response.json()['job_id'] == JOB
        assert remote.commands[-1] == ('submit', dict(REGION, hours=6))
        assert browser.get(f'/api/downscale/jobs/{JOB}/times').status_code == 409
        remote.offline = True
        assert browser.get(f'/api/downscale/jobs/{JOB}').status_code == 503
        remote.offline = False
        remote.status = 'completed'
        assert browser.get(f'/api/downscale/jobs/{JOB}').json()['status'] == 'completed'
        times = browser.get(f'/api/downscale/jobs/{JOB}/times').json()['valid_times']
        assert len(times) == 37 and times[0]['forecast_minutes'] == 40
        assert remote.transfers == []
    assert remote.closed


def test_cache_coalesces_downloads_and_rejects_incomplete_batches(tmp_path):
    remote = FakeRemote()
    remote.status = 'completed'
    store = DownscaleCache(tmp_path, remote, reserve_bytes=0)
    del remote.index['files'][5]
    with pytest.raises(HTTPException, match='不完整'):
        store.load_product(JOB, None, None)
    remote.index = _manifest()
    with ThreadPoolExecutor(max_workers=2) as pool:
        files = list(pool.map(lambda _: store.load_product(JOB, 40, None)[1], range(2)))
    assert remote.transfers == [(JOB, 40)]
    assert files[0] == files[1] and files[0].read_bytes() == FRAME
    files[0].write_bytes(b'!' * len(FRAME))
    assert store.load_product(JOB, 40, None)[1].read_bytes() == FRAME
    assert len(remote.transfers) == 2


def test_cache_prune_only_removes_owned_files_and_requires_headroom(tmp_path):
    remote = FakeRemote()
    remote.status = 'completed'
    store = DownscaleCache(tmp_path, remote, reserve_bytes=0)
    _, frame = store.load_product(JOB, 40, None)
    folder = frame.parent
    kept = folder / 'unrelated-data.json'
    kept.write_text('keep this', encoding='utf8')
    old = folder.stat().st_mtime - CACHE_TTL - 1
    for path in (folder, frame, folder / "index.json"):
        os.utime(path, (old, old))
    store.prune()
    assert kept.is_file() and not frame.exists() and not (folder / 'index.json').exists()

    store.reserve = 10 ** 30
    with pytest.raises(HTTPException) as exc:
        store.load_product(JOB, 40, None)
    assert exc.value.status_code == 507
    assert remote.transfers == [(JOB, 40)]


class _MemoryFile(BytesIO):
    def stat(self):
        return SimpleNamespace(st_size=len(self.getvalue()))

    def prefetch(self, *_args, **_kwargs):
        pass


def test_ssh_uses_fixed_command_and_rejects_corrupt_frame(tmp_path, monkeypatch):
    remote = SSHDownscale()
    written = BytesIO()

    class Channel:
        def __enter__(self):
            pass

        def __exit__(self, *_):
            pass

        def shutdown_write(self):
            pass

    def exec_command(command, timeout):
        assert command == COMMAND + ' submit'
        out = BytesIO(json.dumps({'job_id': JOB}).encode())
        out.channel = Channel()
        return written, out, BytesIO()

    @contextmanager
    def session(_slots):
        yield SimpleNamespace(exec_command=exec_command)

    monkeypatch.setattr(remote, '_session', session)
    assert remote.command('submit', dict(REGION, hours=6))['job_id'] == JOB
    assert json.loads(written.getvalue()) == dict(REGION, hours=6)
    with pytest.raises(ValueError, match='Unsupported'):
        remote.command('unknown')

    row = _manifest()['files'][0]

    @contextmanager
    def sftp(_slots):
        def open_remote(path, mode):
            assert path == f"{ROOT}/jobs/{JOB}/product/{row['path']}" and mode == 'rb'
            return _MemoryFile(b'!' * len(FRAME))
        yield SimpleNamespace(open=open_remote)

    monkeypatch.setattr(remote, '_sftp', sftp)
    with pytest.raises(HTTPException, match='文件校验失败'):
        remote.download(JOB, row, tmp_path / 'staging.part')


def test_standalone_cleanup_respects_job_lease(tmp_path):
    from pathlib import Path
    import subprocess
    import sys

    store = DownscaleCache(tmp_path, None, reserve_bytes=0)
    folder = store.root / JOB
    folder.mkdir(parents=True)
    frame = folder / ('a' * 64 + '.npz')
    frame.write_bytes(FRAME)
    old = folder.stat().st_mtime - CACHE_TTL - 1
    for path in (frame, folder):
        os.utime(path, (old, old))

    command = [sys.executable, '-c',
               'from gateway.downscale import DownscaleCache; import sys; '
               'print(DownscaleCache(sys.argv[1], None).prune())', str(tmp_path)]
    def standalone():
        return subprocess.check_output(command, cwd=Path(__file__).resolve().parents[1], text=True, timeout=10)

    with store._job_folder(JOB):
        assert "'skipped': 1" in standalone()
        assert frame.is_file()
    assert store.prune(apply=False)['expired_jobs'] == 0
    os.utime(folder, (old, old))
    assert store.prune(apply=False)['expired_jobs'] == 1
    assert frame.is_file()
    assert "'expired_jobs': 1" in standalone()
    assert not folder.exists()

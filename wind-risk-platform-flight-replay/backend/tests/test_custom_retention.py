from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
import time

import pytest

from server_wrf_10min import custom_retention as retention


@pytest.fixture
def queue(tmp_path, monkeypatch):
    root = tmp_path / 'downscale'
    (root / 'jobs').mkdir(parents=True)
    monkeypatch.setattr(retention, '_submit_lock', lambda root: nullcontext())
    monkeypatch.setattr(retention, '_open_jobs', lambda jobs, folders: set())
    if os.name == 'nt':
        # Reproduce the host's O_NOATIME reads on Windows, where the flag is absent.
        read = retention._read

        def noatime(path, limit):
            before = path.stat()
            try:
                return read(path, limit)
            finally:
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

        monkeypatch.setattr(retention, '_read', noatime)
    return root, time.time()


def make_job(root, job_id, status, timestamp):
    folder = root / 'jobs' / job_id
    folder.mkdir()
    state = dict(job_id=job_id, stage=status, status=status,
                 updated_at=datetime.fromtimestamp(timestamp, timezone.utc).isoformat())
    (folder / 'status.json').write_text(json.dumps(state), encoding='utf-8')
    (folder / 'config.json').write_text('{}', encoding='utf-8')
    if status == 'completed':
        cycle = '2026122706'
        product = folder / 'product'
        (product / cycle).mkdir(parents=True)
        rows = []
        for minute in range(0, 361, 10):
            name = '{}/wrf_d02_{}_m{:05}.npz'.format(cycle, cycle, minute)
            (product / name).write_bytes(b'forecast')
            rows.append(dict(path=name, size_bytes=8))
        (product / 'index.json').write_text(json.dumps(dict(
            files=rows, job_id=job_id, forecast_duration_minutes=360,
        )), encoding='utf-8')
    for path in folder.rglob('*'):
        os.utime(path, (timestamp, timestamp))
    return folder


def test_prunes_only_recognized_expired_terminal_jobs(queue, monkeypatch):
    root, now = queue
    old = now - 2 * retention.RETENTION_SECONDS
    removable = [make_job(root, 'a' * 32, 'completed', old), make_job(root, 'b' * 32, 'failed', old)]
    # A crash can leave the runner's last progress update in a terminal job.
    progress = removable[1] / 'runner-progress.json'
    progress.write_text('{}', encoding='utf-8')
    os.utime(progress, (old, old))
    active = [make_job(root, 'c' * 32, 'queued', old), make_job(root, 'd' * 32, 'running', old)]
    fresh = make_job(root, 'e' * 32, 'completed', now)
    unknown = make_job(root, 'f' * 32, 'failed', old)
    file = unknown / 'unrecognized.log'
    file.touch()
    os.utime(file, (old, old))
    opened = make_job(root, '1' * 32, 'completed', old)
    monkeypatch.setattr(retention, '_open_jobs', lambda jobs, folders: {opened.name})
    draft = retention.sweep(root, now=now)
    assert draft['candidates'] == 2 and draft['removed'] == 0
    assert draft['skipped'] == {'not_terminal': 2, 'recent': 1, 'invalid_or_unknown': 1, 'open_reader': 1}
    assert all(p.exists() for p in removable)
    applied = retention.sweep(root, now=now, apply=True)
    assert applied['removed'] == 2 and applied['removed_bytes'] > 8 * 37
    assert all(not p.exists() for p in removable)
    assert all(p.exists() for p in [*active, fresh, unknown, opened])


def test_expired_product_with_recent_reader_or_incomplete_manifest_is_preserved(queue):
    root, now = queue
    old = now - 2 * retention.RETENTION_SECONDS
    recent = make_job(root, 'a' * 32, 'completed', old)
    index = recent / 'product' / 'index.json'
    os.utime(index, (now, old))
    invalid = make_job(root, 'b' * 32, 'completed', old)
    for frame in (invalid / 'product').glob('*/*.npz'):
        frame.unlink()
        break
    os.utime(next((invalid / 'product').glob('*/')), (old, old))
    result = retention.sweep(root, now=now, apply=True)
    assert result['skipped'] == {'recent_reader': 1, 'invalid_or_unknown': 1}
    assert recent.exists() and invalid.exists()


def test_busy_submit_lock_defers_sweep(queue, monkeypatch):
    root, now = queue

    def busy(_root):
        raise BlockingIOError

    monkeypatch.setattr(retention, '_submit_lock', busy)
    assert retention.sweep(root, now=now, apply=True)['skipped'] == {'busy': 1}

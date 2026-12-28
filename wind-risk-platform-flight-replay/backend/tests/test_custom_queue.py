from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from server_wrf_10min.custom_inputs import Forcing, PLATFORM_BOUNDS


SERVER = Path(__file__).resolve().parents[1] / "server_wrf_10min"
CYCLE = datetime(2026, 12, 27, 6, tzinfo=timezone.utc)
START = CYCLE + timedelta(hours=4, minutes=10)
REQUEST = dict(west=118.0, south=30.0, east=120.0, north=32.0, hours=6)


@pytest.fixture
def queue(tmp_path, monkeypatch):
    # The server entry point imports adjacent modules directly.
    monkeypatch.syspath_prepend(str(SERVER))
    import custom_queue

    root = tmp_path / "downscale"
    jobs = root / "jobs"
    jobs.mkdir(parents=True)
    gfs = tmp_path / "gfs"
    gfs.mkdir()
    files = []
    for hour in range(12):
        path = gfs / ("gfs.0p25.2026122706.f%03d.grib2" % hour)
        path.write_bytes(("frame %d" % hour).encode())
        files.append(path)
    monkeypatch.setattr(custom_queue, "ROOT", root)
    monkeypatch.setattr(custom_queue, "JOBS", jobs)
    monkeypatch.setattr(custom_queue, "GFS", gfs)
    monkeypatch.setattr(custom_queue.shutil, "disk_usage", lambda path: SimpleNamespace(free=200 * 1024**3))

    # Local tests also run on Windows. Use a real mutex with the Linux lock's
    # acquire semantics to exercise concurrent queue decisions in Python.
    locks = {name: threading.Lock() for name in ["submit.lock", "worker.lock"]}

    @contextmanager
    def mutex(name, wait=True):
        lock = locks[name]
        if not lock.acquire(blocking=wait):
            raise BlockingIOError
        try:
            yield
        finally:
            lock.release()

    monkeypatch.setattr(custom_queue, "lock", mutex)

    def select(path, hours, **kwargs):
        assert path == gfs
        return Forcing(CYCLE, START, START + timedelta(hours=hours), 11, tuple(files),
                       PLATFORM_BOUNDS, PLATFORM_BOUNDS)

    monkeypatch.setattr(custom_queue, "select_forcing", select)
    return custom_queue


def test_submit_pins_input_and_deduplicates_concurrent_requests(queue):
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = list(pool.map(queue.submit, [REQUEST] * 4))
    assert len({job["job_id"] for job in jobs}) == 1
    job = jobs[0]
    folder = queue.JOBS / job["job_id"]
    assert queue.read(folder / "status.json") == job
    assert job["stage"] == job["status"] == "queued"
    assert job["cycle"] == CYCLE.isoformat()
    assert job["start_time"] == START.isoformat()
    assert job["end_time"] == (START + timedelta(hours=6)).isoformat()
    assert job["progress"]["estimated_duration_seconds"] > 0
    assert job["progress"]["estimated_completion_at"] is None
    assert job["progress"]["remaining_seconds"] is None
    assert job["progress"]["total_frames"] == 37
    config = queue.read(folder / "config.json")
    assert config["bounds"] == {k: REQUEST[k] for k in PLATFORM_BOUNDS}
    assert config["forcing_bounds"] == PLATFORM_BOUNDS
    source = next(queue.GFS.iterdir())
    snapshot = folder / "forcing" / source.name
    assert snapshot.samefile(source)
    content = source.read_bytes()
    source.unlink()
    assert snapshot.read_bytes() == content


def test_submit_bounds_queue_and_disk_usage(queue, monkeypatch):
    with pytest.raises(ValueError, match="300 km"):
        queue.submit(dict(REQUEST, east=125))
    for i in range(queue.LIMIT):
        assert queue.submit(dict(REQUEST, east=120.0 - i * 0.1))["status"] == "queued"
    assert queue.submit(dict(REQUEST, east=119))["error"] == 429
    assert queue.submit(REQUEST)["status"] == "queued"
    queue.status(queue.JOBS / queue.submit(REQUEST)["job_id"], "failed")
    monkeypatch.setattr(queue.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    assert queue.submit(dict(REQUEST, east=119))["error"] == 503
    assert len(list(queue.statuses())) == queue.LIMIT


def test_failed_snapshot_leaves_no_visible_or_partial_task(queue, monkeypatch):
    existing_link = os.link
    calls = []

    def failing_link(source, target):
        calls.append(source)
        if len(calls) == 2:
            raise OSError("simulated forcing rotation")
        existing_link(source, target)

    monkeypatch.setattr(queue.os, "link", failing_link)
    with pytest.raises(OSError, match="rotation"):
        queue.submit(REQUEST)
    assert list(queue.statuses()) == []
    assert list(queue.JOBS.iterdir()) == []


def test_restarting_worker_releases_abandoned_scratch_and_leaves_retention_to_timer(queue, monkeypatch):
    interrupted, expired = (
        queue.JOBS / queue.submit(dict(REQUEST, east=east))["job_id"] for east in (119, 119.1)
    )
    for folder in (interrupted, expired):
        (folder / "scratch-fixture").mkdir()
    (expired / "product").mkdir()
    (expired / "product/index.json").write_text("{}")
    queue.status(interrupted, "integrating")
    queue.status(expired, "failed")
    old = time.time() - 86401
    os.utime(expired / "status.json", (old, old))
    stopped = []
    monkeypatch.setattr(queue, "stop_own_container", stopped.append)

    def idle(_):
        raise StopIteration

    monkeypatch.setattr(queue.time, "sleep", idle)
    with pytest.raises(StopIteration):
        queue.worker()
    assert stopped == [interrupted]
    assert queue.read(interrupted / "status.json")["status"] == "failed"
    assert not (interrupted / "forcing").exists()
    assert not (interrupted / "scratch-fixture").exists()
    assert (expired / "product/index.json").is_file()


def test_execute_releases_forcing_in_success_and_failure_paths(queue, monkeypatch):
    job = queue.submit(REQUEST)
    folder = queue.JOBS / job["job_id"]

    def success(job_dir, log):
        assert queue.read(folder / "status.json")["status"] == "running"
        assert job_dir == folder
        (folder / "product").mkdir()
        (folder / "product/index.json").write_text("{}")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(queue, "launch", success)
    queue.execute(job)
    completed = queue.read(folder / "status.json")
    assert completed["status"] == "completed"
    assert completed["progress"]["percent"] == 100
    assert completed["progress"]["completed_frames"] == 37
    assert completed["progress"]["estimated_completion_at"] is None
    assert (folder / "product/index.json").is_file()
    assert not (folder / "forcing").exists()

    job = queue.submit(dict(REQUEST, east=119.1))
    folder = queue.JOBS / job["job_id"]

    def failure(job_dir, log):
        queue.status(folder, "meteorology")
        raise subprocess.CalledProcessError(1, str(job_dir))

    monkeypatch.setattr(queue, "launch", failure)
    queue.execute(job)
    failure = queue.read(folder / "status.json")
    assert failure["status"] == failure["stage"] == "failed"
    assert "气象输入" in failure["detail"]
    assert failure["progress"]["estimated_completion_at"] is None
    assert not (folder / "forcing").exists()


def test_worker_polls_child_events_and_progress_write_failure_does_not_stop_runner(queue, monkeypatch):
    job = queue.submit(REQUEST)
    folder = queue.JOBS / job['job_id']
    queue.status(folder, 'preparing')
    clock = [100.]
    observed = []

    class Runner:
        args = ['fixture']
        returncode = 0

        def wait(self, timeout):
            assert timeout <= queue.HEARTBEAT_SECONDS
            current = queue.read(folder / 'status.json')
            observed.append(current['stage'])
            if len(observed) == 1:
                clock[0] += 1.
                queue.write_json(folder / queue.RUNNER_EVENT, dict(stage='integrating', monotonic=clock[0]))
                raise subprocess.TimeoutExpired(self.args, timeout)
            assert current['progress']['estimated_completion_at'] is not None
            return 0

    original_status = queue.status
    failed = []

    def status(folder, stage, detail='', progress=None):
        if stage == 'integrating' and not failed:
            failed.append(stage)
            raise OSError('temporary status write failure')
        original_status(folder, stage, detail, progress)

    monkeypatch.setattr(queue, 'status', status)
    monkeypatch.setattr(queue.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(queue.subprocess, 'Popen', lambda *a, **kw: Runner())
    queue.launch(folder, None)
    assert failed == ['integrating']
    assert observed == ['preparing', 'preparing']
    assert queue.read(folder / 'status.json')['stage'] == 'integrating'

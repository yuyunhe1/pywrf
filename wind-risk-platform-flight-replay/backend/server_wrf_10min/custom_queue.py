"""Private SSH entry points and single durable worker for on-demand forecasts."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
from uuid import uuid4

if __package__:
    from .custom_inputs import COORDINATES, HOURS, PLATFORM_BOUNDS, select_forcing, validate_request
    from .custom_progress import Estimate, HEARTBEAT_SECONDS, JobProgress, RUNNER_EVENT, STAGES
else:
    from custom_inputs import COORDINATES, HOURS, PLATFORM_BOUNDS, select_forcing, validate_request
    from custom_progress import Estimate, HEARTBEAT_SECONDS, JobProgress, RUNNER_EVENT, STAGES

BASE = Path('/root/pyWRF-automation')
ROOT = BASE / 'operations/custom_downscale'
JOBS = ROOT / 'jobs'
GFS = BASE / 'data/gdex_gfs_0p25_global'
JOB_ID = re.compile('[0-9a-f]{32}')
PENDING = ('queued', 'running')
LIMIT = 3


def now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, payload):
    temp = path.with_name('.' + path.name + uuid4().hex)
    try:
        with temp.open('x') as stream:
            json.dump(payload, stream, ensure_ascii=True, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temp), str(path))
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def read(path):
    return json.loads(path.read_text())


@contextmanager
def lock(name, wait=True):
    import fcntl
    with (ROOT / name).open('a') as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


def ensure_worker():
    try:
        with lock('worker.lock', wait=False):
            raise RuntimeError('Worker is not available')
    except BlockingIOError:
        return


def statuses():
    for directory in JOBS.iterdir():
        if not JOB_ID.fullmatch(directory.name) or directory.is_symlink():
            continue
        path = directory / 'status.json'
        try:
            yield read(path)
        except FileNotFoundError:
            # The daily retention process can retire a terminal job while the
            # queue is being read. It never retires pending jobs.
            continue


def options():
    available = {}
    for hours in HOURS:
        try:
            available[hours] = select_forcing(GFS, hours, queue_margin_minutes=0)
        except ValueError:
            pass
    if not available:
        return dict(error=503, detail='服务器尚无覆盖未来 6 小时的完整 GFS 数据，请稍后重试。')
    first = available[min(available)]
    return dict(bounds=first.bounds, cycle=first.cycle.isoformat(), hours=list(available),
                cycles={h: f.cycle.isoformat() for h, f in available.items()})


def terminal_progress(job, stage):
    try:
        estimate = Estimate(job)
        previous = job.get('progress') or {}
        complete = stage == 'completed'
        return estimate.summary(datetime.now(timezone.utc), percent=100. if complete else previous.get('percent', 0.),
                                remaining=0. if complete else None,
                                frames=estimate.total_frames if complete else previous.get('completed_frames', 0.))
    except Exception:
        # Progress is optional metadata. A valid forecast can still publish.
        traceback.print_exc()
        return None


def submit(payload):
    request = validate_request(payload, PLATFORM_BOUNDS)
    bounds = {name: request[name] for name in COORDINATES}
    hours = request['hours']
    forcing = select_forcing(GFS, hours, request=request, queue_margin_minutes=0)
    cycle = forcing.cycle.isoformat()
    start = forcing.start_time.isoformat()
    with lock('submit.lock'):
        existing = list(statuses())
        for job in existing:
            if (job['status'] != 'failed' and job['bounds'] == bounds and job['hours'] == hours
                    and job['cycle'] == cycle and job['start_time'] == start):
                return job
        if sum(j['status'] in PENDING for j in existing) >= LIMIT:
            return dict(error=429, detail='降尺度队列已满，请稍后再提交。')
        if shutil.disk_usage(ROOT).free < 100 * 1024 ** 3:
            return dict(error=503, detail='服务器降尺度空间暂时不足，请稍后再试。')
        job_id = uuid4().hex
        job = dict(job_id=job_id, status='queued', stage='queued', detail='', bounds=bounds,
                   hours=hours, cycle=cycle, start_time=start, end_time=forcing.end_time.isoformat(), created_at=now())
        progress = terminal_progress(job, 'queued')
        if progress is not None:
            job['progress'] = progress
        folder = JOBS / job_id
        folder.mkdir(mode=0o700)
        try:
            # Retain only this run's hourly files; daily production rotation cannot
            # invalidate an active task. WPS reads these links without modifying them.
            inputs = folder / 'forcing'
            inputs.mkdir()
            for source in forcing.paths:
                os.link(str(source), str(inputs / source.name))
            write_json(folder / 'config.json', dict(job, coverage=forcing.bounds, forcing_bounds=forcing.forcing_bounds))
            write_json(folder / 'status.json', job)
        except BaseException:
            shutil.rmtree(str(folder))
            raise
        return job


def status(folder, stage, detail='', progress=None):
    file = folder / 'status.json'
    job = read(file)
    job.update(status=stage if stage in ('completed', 'failed') else 'running',
               stage=stage, detail=detail, updated_at=now())
    if stage in ('completed', 'failed'):
        progress = terminal_progress(job, stage)
        job.pop('progress', None)
    if progress is not None:
        job['progress'] = progress
    write_json(file, job)


def cleanup_job(folder):
    if not JOB_ID.fullmatch(folder.name) or folder.resolve().parent != JOBS or folder.is_symlink():
        raise ValueError('Unexpected job directory')
    for entry in folder.iterdir():
        if entry.name == 'forcing' or entry.name.startswith('scratch-'):
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(str(entry))
        if entry.name == RUNNER_EVENT and entry.is_file() and not entry.is_symlink():
            entry.unlink()


def stop_own_container(folder):
    # Containerized WRF is outside the worker's process group. Inspect both
    # bind mounts; a name alone can also match a regular scheduled forecast.
    if not JOB_ID.fullmatch(folder.name) or folder.resolve().parent != JOBS:
        raise ValueError('Invalid job directory')
    listing = subprocess.check_output(['docker', 'ps', '--no-trunc', '--filter', 'name=wrf-platform-',
                                       '--format', '{{.ID}}'], universal_newlines=True, timeout=15)
    for identifier in listing.splitlines():
        if not re.fullmatch('[0-9a-f]{64}', identifier):
            continue
        result = subprocess.run(['docker', 'inspect', '--type', 'container', identifier],
                                stdout=subprocess.PIPE, timeout=15)
        if result.returncode:
            continue
        info = json.loads(result.stdout)[0]
        bindings = {m['Destination']: Path(m['Source']) for m in info.get('Mounts', []) if m['Type'] == 'bind'}
        work = bindings.get('/work')
        if (work and work.parent == folder and work.name.startswith('scratch-')
                and bindings.get('/case') == work / 'input' and info.get('Id') == identifier):
            subprocess.run(['docker', 'stop', '--time', '10', identifier], check=True, timeout=30)


def launch(folder, log):
    started = time.monotonic()
    try:
        telemetry = JobProgress(read(folder / 'config.json'), started)
    except Exception:
        traceback.print_exc()
        telemetry = None
    proc = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve()), 'run', folder.name],
                            cwd=str(folder), stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

    def update():
        try:
            try:
                event = read(folder / RUNNER_EVENT)
            except FileNotFoundError:
                event = {}
            clock = time.monotonic()
            if telemetry is not None:
                telemetry.advance(event, clock)
                snapshot = telemetry.snapshot(folder, clock, datetime.now(timezone.utc))
                status(folder, telemetry.stage, progress=snapshot)
            elif event.get('stage') in STAGES:
                status(folder, event['stage'])
        except Exception:
            # Telemetry errors must not interfere with model execution.
            traceback.print_exc()

    try:
        update()
        while True:
            left = started + 7200 - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(proc.args, 7200)
            try:
                code = proc.wait(timeout=min(left, HEARTBEAT_SECONDS))
                update()
                break
            except subprocess.TimeoutExpired:
                update()
        if code:
            raise subprocess.CalledProcessError(proc.returncode, proc.args)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        stop_own_container(folder)
        raise


def execute(job):
    folder = JOBS / job['job_id']
    status(folder, 'preparing')
    try:
        with (folder / 'worker.log').open('ab') as log:
            launch(folder, log)
        if not (folder / 'product/index.json').is_file():
            raise RuntimeError('Missing product')
    except Exception:
        traceback.print_exc()
        reason = {'geogrid': '所选区域的地理网格生成失败，请调整范围后重试。',
                  'meteorology': '气象输入准备失败，请稍后重试。',
                  'waiting_gpu': '服务器暂未获得可用计算资源，请稍后重试。',
                  'integrating': '服务器暂未完成 WRF 计算，请稍后重试。',
                  'exporting': '降尺度结果未通过完整性检查，请重新提交。'}
        stage = 'failed'
        detail = reason.get(read(folder / 'status.json')['stage'], '服务器准备失败，请稍后重试。')
    else:
        stage, detail = 'completed', ''
    # Keep the job pending until scratch and forcing are released. An abrupt
    # worker exit during those steps is recoverable when the worker restarts.
    try:
        cleanup_job(folder)
    finally:
        status(folder, stage, detail)


def worker():
    JOBS.mkdir(exist_ok=True, mode=0o700)
    with lock('worker.lock', wait=False):
        for job in statuses():
            if job['status'] == 'running':
                folder = JOBS / job['job_id']
                if (folder / 'product/index.json').is_file():
                    stage, detail = 'completed', ''
                else:
                    stop_own_container(folder)
                    stage, detail = 'failed', '计算服务重启，请重新提交。'
                try:
                    cleanup_job(folder)
                finally:
                    status(folder, stage, detail)
        while True:
            queue = [job for job in statuses() if job['status'] == 'queued']
            if queue:
                execute(min(queue, key=lambda job: job['created_at']))
            else:
                time.sleep(2)


def main():
    os.umask(0o077)
    mode = sys.argv[1]
    if mode == 'worker':
        worker()
    elif mode == 'run' and JOB_ID.fullmatch(sys.argv[2]):
        from custom_runner import run
        folder = JOBS / sys.argv[2]

        def report_stage(step):
            try:
                write_json(folder / RUNNER_EVENT, dict(stage=step, monotonic=time.monotonic()))
            except Exception:
                traceback.print_exc()

        run(folder, read(folder / 'config.json'), report_stage)
    elif mode in ('options', 'submit'):
        try:
            ensure_worker()
            result = options() if mode == 'options' else submit(json.loads(sys.stdin.buffer.read(2049)))
        except ValueError as exc:
            result = dict(error=422, detail=str(exc))
        except (RuntimeError, OSError):
            traceback.print_exc()
            result = dict(error=503, detail='远程降尺度服务暂不可用，请稍后重试。')
        print(json.dumps(result))
    else:
        raise SystemExit(2)


if __name__ == '__main__':
    main()

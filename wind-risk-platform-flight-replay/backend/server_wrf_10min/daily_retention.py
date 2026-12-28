"""Run the managed host weather-retention stages under one Linux lock."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile

ROOT = PurePosixPath('/root/pyWRF-automation')
OPERATIONS = Path(str(ROOT / 'operations/platform_retention'))
SHARED = ROOT / 'wind-platform-api/shared'
NAME = 'wind-platform-primary'
DOCKER = '/usr/bin/docker'
REPORT_COUNTS = (
    'retention_hours', 'saved_batches', 'protected', 'candidates', 'skipped',
    'removed', 'retired', 'files_removed', 'planned_bytes', 'candidate_bytes',
    'planned_derived', 'planned_wrf', 'planned_gfs', 'planned_staging',
    'derived_bytes', 'wrf_bytes', 'gfs_bytes', 'temporary_bytes', 'removed_bytes',
)


def verified_container(value):
    """Return an immutable container identity and its current host cache."""
    if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
        raise ValueError
    item = value[0]
    identity = item['Id']
    if (item['Name'] != '/' + NAME or not re.fullmatch(r'[0-9a-f]{64}', identity)
            or item['State']['Running'] is not True):
        raise ValueError
    env = item['Config']['Env']
    if not isinstance(env, list):
        raise ValueError
    for key, wanted in {
        'PLATFORM_SERVER_RETENTION': '1', 'PLATFORM_NODE_ROLE': 'server',
        'PLATFORM_CLUSTER': 'primary',
    }.items():
        if [entry for entry in env if entry.startswith(key + '=')] != [key + '=' + wanted]:
            raise ValueError
    expected = {
        '/cache': (None, True), '/state': (SHARED / 'primary', True),
        '/gfs': (SHARED / 'gfs', True),
        '/wrf': (ROOT / 'data/wrf_platform_cache_10min', False),
    }
    mounts = item['Mounts']
    if not isinstance(mounts, list):
        raise ValueError
    for destination, (source, writable) in expected.items():
        matches = [mount for mount in mounts if mount['Destination'] == destination]
        if len(matches) != 1:
            raise ValueError
        mount = matches[0]
        if mount['Type'] != 'bind' or mount['RW'] is not writable:
            raise ValueError
        raw = mount['Source']
        if destination == '/cache':
            prefix = str(SHARED / 'primary/forecast')
            if not re.fullmatch(re.escape(prefix) + r'/\d{8}T\d{12}Z', raw, re.ASCII):
                raise ValueError
            cache = PurePosixPath(raw)
        elif raw != str(source):
            raise ValueError
    return identity, cache


def read_json(command, timeout):
    proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=timeout, check=True)
    return json.loads(proc.stdout.decode('utf-8'))


def run_stage(command):
    try:
        value = read_json(command, 1800)
        if (not isinstance(value, dict) or type(value.get('removed_bytes')) is not int
                or value['removed_bytes'] < 0):
            return {'status': 'failed', 'reason': 'invalid_report'}
    except subprocess.TimeoutExpired:
        return {'status': 'failed', 'reason': 'timeout'}
    except (OSError, subprocess.CalledProcessError):
        return {'status': 'failed', 'reason': 'execution_failed'}
    except (ValueError, RecursionError):
        return {'status': 'failed', 'reason': 'invalid_report'}
    safe = {k: value[k] for k in REPORT_COUNTS if type(value.get(k)) is int and value[k] >= 0}
    skipped = value.get('skipped')
    if isinstance(skipped, dict):
        safe['skipped'] = sum(v for v in skipped.values() if type(v) is int and v >= 0)
    safe['status'] = 'deferred' if value.get('deferred') else 'ok'
    return safe


def sweep(release, apply):
    flag = ['--apply'] if apply else []
    stages = {}
    try:
        identity, cache = verified_container(read_json([DOCKER, 'inspect', NAME], 15))
    except (OSError, subprocess.SubprocessError, AttributeError, KeyError, TypeError,
            ValueError, RecursionError):
        for name in ('api', 'native'):
            stages[name] = {'status': 'skipped', 'reason': 'unverified_primary'}
    else:
        stages['api'] = run_stage([DOCKER, 'exec', '-w', '/srv/platform/backend', identity,
                                   'python', '-m', 'app.server_retention'] + flag)
        stages['native'] = run_stage([sys.executable, str(release / 'native_retention.py'),
                                      '--cache', str(cache)] + flag)
    stages['custom'] = run_stage([sys.executable, str(release / 'custom_retention.py')] + flag)
    states = {stage['status'] for stage in stages.values()}
    status = 'partial' if states & {'skipped', 'failed'} else ('deferred' if 'deferred' in states else 'ok')
    return dict(status=status, stages=stages,
                removed_bytes=sum(stage.get('removed_bytes', 0) for stage in stages.values()))


def write_report(directory, report):
    path = None
    try:
        with tempfile.NamedTemporaryFile(dir=str(directory), mode='w', encoding='utf-8',
                                         prefix='.last-run.', delete=False) as stream:
            path = stream.name
            json.dump(report, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(path, str(directory / 'last-run.json'))
        path = None
    finally:
        if path is not None:
            os.unlink(path)


def run(directory, release, apply):
    import fcntl
    report = dict(apply=apply, started_at=datetime.now(timezone.utc).isoformat())
    try:
        fd = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return dict(report, status='failed', reason='lock_unavailable')
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(report, status='busy')
        except OSError:
            return dict(report, status='failed', reason='lock_unavailable')
        report.update(sweep(release, apply))
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        if apply:
            try:
                write_report(directory, report)
            except OSError:
                return dict(report, status='failed', reason='report_write_failed')
        return report
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    # Follow the release symlink only once so each subprocess uses one release.
    release = Path(__file__).resolve().parent
    report = run(OPERATIONS, release, args.apply)
    print(json.dumps(report, sort_keys=True))
    return 1 if report['status'] in ('partial', 'failed') else 0


if __name__ == '__main__':
    sys.exit(main())

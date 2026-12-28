import json
from pathlib import Path
import subprocess

import pytest

from server_wrf_10min import daily_retention as daily


IDENTITY = 'f' * 64
CACHE = str(daily.SHARED / 'primary/forecast/20261201T072346595316Z')


def safe_inspect():
    return [{
        'Id': IDENTITY, 'Name': '/' + daily.NAME, 'State': {'Running': True},
        'Config': {'Env': ['PLATFORM_SERVER_RETENTION=1', 'PLATFORM_NODE_ROLE=server',
                           'PLATFORM_CLUSTER=primary', 'PLATFORM_NODE_TOKEN=sensitive']},
        'Mounts': [
            {'Type': 'bind', 'Destination': dest, 'Source': src, 'RW': dest != '/wrf'}
            for dest, src in (
                ('/cache', CACHE), ('/state', str(daily.SHARED / 'primary')),
                ('/gfs', str(daily.SHARED / 'gfs')),
                ('/wrf', str(daily.ROOT / 'data/wrf_platform_cache_10min')),
            )
        ],
    }]


@pytest.mark.parametrize('apply', [False, True])
def test_checked_identity_and_release_order(monkeypatch, tmp_path, apply):
    commands = []

    def read(command, timeout):
        commands.append(command)
        if len(commands) == 1:
            return safe_inspect()
        return {'removed_bytes': 5, 'candidates': 1, 'private': 'sensitive'}

    monkeypatch.setattr(daily, 'read_json', read)
    report = daily.sweep(tmp_path, apply)
    assert report == {
        'status': 'ok', 'removed_bytes': 15,
        'stages': {stage: {'status': 'ok', 'removed_bytes': 5, 'candidates': 1}
                   for stage in ('api', 'native', 'custom')},
    }
    flag = ['--apply'] if apply else []
    assert commands == [
        [daily.DOCKER, 'inspect', daily.NAME],
        [daily.DOCKER, 'exec', '-w', '/srv/platform/backend', IDENTITY, 'python',
         '-m', 'app.server_retention'] + flag,
        [daily.sys.executable, str(tmp_path / 'native_retention.py'), '--cache', CACHE] + flag,
        [daily.sys.executable, str(tmp_path / 'custom_retention.py')] + flag,
    ]


@pytest.mark.parametrize('invalid', ['wrong_mount', 'writeable_wrf', 'duplicate_flag', 'not_running'])
def test_invalid_container_never_runs_api_or_native(monkeypatch, tmp_path, invalid):
    inspection = safe_inspect()
    item = inspection[0]
    if invalid == 'wrong_mount':
        item['Mounts'][0]['Source'] += '/../../outside'
    elif invalid == 'writeable_wrf':
        item['Mounts'][-1]['RW'] = True
    elif invalid == 'duplicate_flag':
        item['Config']['Env'].append('PLATFORM_SERVER_RETENTION=0')
    else:
        item['State']['Running'] = False
    commands = []

    def read(command, timeout):
        commands.append(command)
        if len(commands) == 1:
            return inspection
        return {'removed_bytes': 7}

    monkeypatch.setattr(daily, 'read_json', read)
    report = daily.sweep(tmp_path, True)
    assert [Path(command[1]).name for command in commands] == ['inspect', 'custom_retention.py']
    assert report['status'] == 'partial'
    assert report['stages']['api']['reason'] == 'unverified_primary'
    assert report['stages']['native']['reason'] == 'unverified_primary'
    assert report['removed_bytes'] == 7


def test_failed_stages_do_not_block_custom(monkeypatch, tmp_path):
    outputs = iter([safe_inspect(), None, ['malformed'], {'removed_bytes': 3}])

    def read(command, timeout):
        value = next(outputs)
        if value is None:
            raise subprocess.CalledProcessError(2, ['sensitive'], stderr=b'sensitive')
        return value

    monkeypatch.setattr(daily, 'read_json', read)
    report = daily.sweep(tmp_path, True)
    assert report['status'] == 'partial'
    assert report['stages']['api']['reason'] == 'execution_failed'
    assert report['stages']['native']['reason'] == 'invalid_report'
    assert report['removed_bytes'] == 3
    assert 'sensitive' not in json.dumps(report)


def test_atomic_report_replaces_previous_result(tmp_path):
    output = tmp_path / 'operations'
    output.mkdir()
    daily.write_report(output, {'removed_bytes': 1})
    daily.write_report(output, {'removed_bytes': 2})
    assert json.loads((output / 'last-run.json').read_text()) == {'removed_bytes': 2}
    assert len(list(output.iterdir())) == 1


def test_host_directory_lock_and_preview(monkeypatch, tmp_path):
    fcntl = pytest.importorskip('fcntl')
    output = tmp_path / 'operations'
    output.mkdir()
    monkeypatch.setattr(daily, 'sweep', lambda *_: dict(status='ok', removed_bytes=0))
    fd = daily.os.open(str(output), daily.os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert daily.run(output, tmp_path, True)['status'] == 'busy'
    finally:
        daily.os.close(fd)
    assert daily.run(output, tmp_path, False)['status'] == 'ok'
    assert not list(output.iterdir())
    report = daily.run(output, tmp_path, True)
    assert json.loads((output / 'last-run.json').read_text()) == report

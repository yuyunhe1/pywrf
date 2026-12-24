import gzip
import json
from types import SimpleNamespace

import pytest

from app import main
from app.planning_http import job_response


@pytest.mark.parametrize('encoding, compressed', [('gzip, deflate', True), ('gzip;q=0', False), ('identity', False)])
def test_long_poll_transports_every_sample_once_without_mutating_cached_result(encoding, compressed):
    samples = [{'lon': 118 + i / 10000, 'elapsed_seconds': i * 15} for i in range(1000)]
    profile = {'analysis': {'samples': samples, 'navigation_allowed': True}, 'segments': [{'start_seconds': 0}]}
    state = {'revision': 7, 'result': {**profile, 'flight_profile': profile}, 'display_updates': [{'points': [[0, 0], [1, 1]]}]}
    request = SimpleNamespace(query_params={'view':'single-profile'}, headers={'accept-encoding':encoding})
    response = job_response(request, state)
    assert (response.headers.get('content-encoding') == 'gzip') is compressed
    payload = json.loads(gzip.decompress(response.body) if compressed else response.body)
    assert payload['profile_aliases'] == ['analysis', 'segments']
    assert 'analysis' not in payload['result'] and payload['result']['flight_profile'] == profile
    assert payload['display_updates'] == state['display_updates']
    assert 'no-store' in response.headers['cache-control']
    request.query_params = {}
    request.headers = {}
    original = json.loads(job_response(request, state).body)
    assert original['result']['analysis']['samples'] == samples and original == state
    state['result']['analysis'] = {'navigation_allowed': False}
    request.query_params = {'view':'single-profile'}
    assert not json.loads(job_response(request, state).body)['result']['analysis']['navigation_allowed']


def test_version_only_check_does_not_rebuild_map_menus(monkeypatch):
    monkeypatch.setattr(main, 'availability', lambda *a, **k: pytest.fail('unexpected full catalogue'))
    monkeypatch.setattr(main, 'forecast_revision', lambda source: source + '-test')
    monkeypatch.setattr(main.wrf_cache_provider, 'load_index', lambda: {'wind_time_model': 'native'})
    wrf = main.times(False, False, 'wrf', 'planning')
    assert wrf['wind_time_model'] == 'native' and wrf['forecast_revision'] == 'wrf-test'
    assert main.times(False, False, 'gfs', 'planning')['planning_runtime_id'] == wrf['planning_runtime_id']


def test_warmup_prioritizes_latest_regional_cycle_without_mix_or_duplicate(monkeypatch, tmp_path):
    from app import gfs_provider as gfs, wind_warmup as warmup
    rows = []
    for i, (cycle, area) in enumerate([('00', 'china'), ('06', 'china'), ('06', 'china'), ('12', 'global')]):
        path = tmp_path / f'{i}_{area}_wind.grib2'
        path.write_bytes(b'gfs')
        rows.append(SimpleNamespace(cycle=cycle, path=path))
    monkeypatch.setenv('WIND_FRAME_WARMUP', '1')
    monkeypatch.setattr(gfs, 'discover_files', lambda: rows)
    seen = {}
    monkeypatch.setattr(warmup, '_enqueue', lambda key, *args: seen.update({key:args}))
    warmup.schedule_gfs()
    warmup.schedule_gfs()
    assert list(seen.values()) == [('gfs',rows[1:3],'100m AGL')]
    rows[1].path.write_bytes(b'new bytes')
    warmup.schedule_gfs()
    assert len(seen) == 2

from datetime import datetime, timedelta, timezone
import hashlib
import json
import struct

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import numpy as np
import pytest

from app.wind_frames import MAGIC, MIME
from app.wrf_native_schema import NATIVE_WRF_TIME_MODEL
from gateway.downscale_frames import frame_record, router


def decode_frame(body):
    magic, size = struct.unpack_from('<8sI', body)
    assert magic == MAGIC
    header_end = 12 + size
    payload = (header_end + 7) // 8 * 8
    frame = json.loads(body[12:header_end])['frames'][0]
    components = [np.frombuffer(body, value['dtype'], offset=payload + value['offset'], count=value['count'])
                  for value in frame['components']]
    return frame, components


@pytest.fixture
def view(tmp_path, monkeypatch):
    # The forecast window starts several hours after the GFS cycle. A crop
    # smaller than one grid cell still needs both native interpolation nodes.
    unrelated = tmp_path / 'regular-wrf'
    unrelated.mkdir()
    monkeypatch.setenv('WRF_CACHE_DIR', str(unrelated))
    records = []
    paths = {}
    cycle = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
    model = NATIVE_WRF_TIME_MODEL
    for minute, speed in ((190, 2), (200, 12)):
        valid = (cycle + timedelta(minutes=minute)).strftime('%Y-%m-%d %H:%M UTC')
        label = cycle.strftime('%Y-%m-%d %H:%M UTC')
        path = tmp_path / f'm{minute:05}.npz'
        u = np.stack([np.ones((3, 3)) * speed, np.ones((3, 3)) * 2 * speed])
        np.savez_compressed(path, levels_m=[100, 400], lons=[117, 117.1, 117.2], lats=[30.2, 30.1, 30],
                            u=u, v=np.zeros_like(u), wind_time_model=model, cycle_utc=label, valid_time_utc=valid,
                            forecast_minutes=minute, forecast_hour=minute / 60, output_interval_seconds=600)
        records.append(dict(cycle=label, valid_time=valid, forecast_minutes=minute, wind_time_model=model,
                            output_interval_seconds=600, path=path.name, size_bytes=path.stat().st_size,
                            sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        paths[minute] = path
    index = dict(files=records, levels=['100m AGL', '400m AGL'], wind_time_model=model, output_interval_seconds=600,
                 bounds=dict(west=117.02, south=30.01, east=117.03, north=30.02))
    read = []

    async def load_product(job_id, minute, valid_time):
        if job_id != 'example':
            raise HTTPException(404, '任务不存在')
        if minute is None and valid_time is None:
            return index, None
        row = frame_record(index, minute, valid_time)
        read.append(row['forecast_minutes'])
        return index, paths[row['forecast_minutes']]

    app = FastAPI()
    app.include_router(router(load_product))
    return TestClient(app, base_url='http://testserver/api/downscale/jobs/example/'), index, read, unrelated


def test_catalogue_and_native_frame_are_job_specific(view):
    client, index, read, unrelated = view
    result = client.get('times')
    assert result.status_code == 200
    catalogue = result.json()
    assert [row['forecast_minutes'] for row in catalogue['valid_times']] == [190, 200]
    assert catalogue['valid_times'][0]['label'] == '2026-12-17 23:10 北京时间'
    assert '250-350m AGL average' in catalogue['levels']
    assert read == []
    first = client.get('frame', params={'forecast_minutes': 190})
    assert first.status_code == 200 and first.headers['content-type'] == MIME
    assert first.headers['Content-Encoding'] == 'gzip'
    frame, (u, v) = decode_frame(first.content)
    assert frame['metadata']['valid_time'] == '2026-12-17T15:10:00.000Z'
    assert frame['metadata']['forecast_revision'] == catalogue['forecast_revision']
    assert frame['metadata']['downscale_bounds'] == [117.02, 30.01, 117.03, 30.02]
    assert frame['header']['nx'] == frame['header']['ny'] == 2
    assert np.all(u == 2) and np.all(v == 0)
    assert read == [190]
    second = client.get('frame', params={'valid_time': '2026-12-17T15:20:00Z', 'level': '400m AGL'},
                        headers={'Accept-Encoding': 'identity'})
    assert second.status_code == 200 and 'Content-Encoding' not in second.headers
    frame, (u, _) = decode_frame(second.content)
    assert np.all(u == 24)
    assert frame['metadata']['forecast_minutes'] == 200
    assert read == [190, 200]
    assert not list(unrelated.iterdir())
    assert client.get('frame', params={'forecast_minutes': 190}, headers={'If-None-Match': first.headers['ETag']}).status_code == 304


def test_missing_frame_and_wrong_cycle_are_explicit(view):
    client, _, read, _ = view
    assert client.get('frame', params={'valid_time': '2026-12-17T15:19:59Z'}).status_code == 422
    assert client.get('frame', params={'forecast_minutes': 210}).status_code == 404
    assert read == []
    assert client.get('frame', params={'forecast_minutes': 190, 'cycle': '2026-12-17 06:00 UTC'}).status_code == 409
    assert client.get('../unknown/frame', params={'forecast_minutes': 190}).status_code == 404


def test_point_scope_rejects_the_neighbouring_cells_used_for_rendering(view):
    client, _, _, _ = view
    result = client.get('point', params={'forecast_minutes': 190, 'lon': 117.025, 'lat': 30.015})
    assert result.status_code == 200 and result.json()['wind_speed'] == 2
    outside = client.get('point', params={'forecast_minutes': 190, 'lon': 117.1, 'lat': 30.1})
    assert outside.status_code == 404
    first = client.get('frame', params={'forecast_minutes': 190, 'bbox': '117.1,30.09,117.2,30.19'})
    assert first.status_code == 404


def test_unsafe_manifest_path_is_rejected_before_acquisition(view):
    client, index, read, _ = view
    index['files'][0]['path'] = '../another-job/private.npz'
    assert client.get('frame', params={'forecast_minutes': 190}).status_code == 502
    assert read == []

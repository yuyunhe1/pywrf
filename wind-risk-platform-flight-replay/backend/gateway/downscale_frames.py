"""Read immutable WRF products from one custom downscaling job."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import re
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool
import numpy as np

from app import wind_frames, wrf_cache_provider as wrf
from app.wind_provider import parse_bbox, point_value
from app.wrf_native_schema import (
    NATIVE_WRF_STEP_SECONDS,
    NATIVE_WRF_TIME_MODEL,
    utc,
    validate_index,
    validate_record,
)


SOURCE = 'WRF 自定义降尺度'


def _valid_time_label(value: str) -> str:
    try:
        return utc(value).strftime('%Y-%m-%d %H:%M UTC')
    except ValueError:
        pass
    try:
        if value.endswith(' 北京时间'):
            instant = datetime.strptime(value, '%Y-%m-%d %H:%M 北京时间').replace(tzinfo=wrf.BEIJING_TZ)
        else:
            instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if instant.utcoffset() is None or instant.second or instant.microsecond:
            raise ValueError('expected a whole minute with timezone')
    except ValueError as exc:
        raise HTTPException(422, '请选择有效的预报时次') from exc
    return instant.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


def frame_record(index: dict, forecast_minutes: int | None = None, valid_time: str | None = None) -> dict:
    """Look up an exact native frame before acquiring its NPZ. Never fill a gap."""
    if forecast_minutes is None and valid_time is None:
        raise HTTPException(422, '请选择一个预报时次')
    requested_time = _valid_time_label(valid_time) if valid_time is not None else None
    matches = [row for row in index.get('files', ()) if
               (forecast_minutes is None or row.get('forecast_minutes') == forecast_minutes) and
               (requested_time is None or row.get('valid_time') == requested_time)]
    if not matches:
        raise HTTPException(404, '自定义降尺度任务没有该预报时次')
    if len(matches) != 1:
        raise HTTPException(502, '自定义风场的时次索引不一致')
    row = matches[0]
    try:
        minute = validate_record(row)
        if (row['forecast_minutes'] != minute or ':' in row['path'] or not row['path'].endswith('.npz')
                or not re.fullmatch('[0-9a-f]{64}', row['sha256']) or row['size_bytes'] <= 0):
            raise ValueError('invalid frame manifest entry')
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, '自定义风场的文件索引无效') from exc
    return row


def _bounds(index):
    return tuple(float(index['bounds'][name]) for name in ('west', 'south', 'east', 'north'))


def _revision(job_id, index):
    # Each job publishes one immutable manifest. Keep its namespace separate
    # from the regular WRF catalogue, even for an identical forecast cycle.
    identity = [job_id, *(row['sha256'] for row in index['files'])]
    return hashlib.sha256(':'.join(identity).encode()).hexdigest()


def _catalogue(job_id, index):
    try:
        validate_index(index, complete=False)
        rows = sorted(index['files'], key=lambda row: row['forecast_minutes'])
        if not rows or len({row['cycle'] for row in rows}) != 1:
            raise ValueError('expected one forecast cycle')
        cycle = rows[0]['cycle']
        cycle_bj = wrf._format_bj(cycle)
        times = []
        for row in rows:
            valid_time = row['valid_time']
            label = wrf._format_bj(valid_time)
            minute = row['forecast_minutes']
            times.append(dict(label=label, valid_time=valid_time, valid_time_bj=label,
                              cycle=cycle, cycle_bj=cycle_bj, forecast_minutes=minute,
                              forecast_hour=minute / 60))
        levels = list(index['levels'])
        heights = [float(level.split('m', 1)[0]) for level in levels if level.endswith('m AGL')]
        if heights and min(heights) <= 250 and max(heights) >= 350 and wrf.AVERAGE_LAYER not in levels:
            levels.append(wrf.AVERAGE_LAYER)
        hours = [row['forecast_hour'] for row in times]
        return dict(source=SOURCE, cycles=[cycle], forecast_hours=hours, forecast_hours_by_cycle={cycle: hours},
                    valid_times=times, levels=levels, forecast_revision=_revision(job_id, index),
                    server_time=datetime.now(timezone.utc).isoformat(), wind_time_model=NATIVE_WRF_TIME_MODEL,
                    output_interval_seconds=NATIVE_WRF_STEP_SECONDS, bounds=index['bounds'])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, '自定义风场的时次索引不完整') from exc


def _read_grid(index, row, path, level):
    if path is None:
        raise HTTPException(503, '自定义风场正在准备，请稍后重试')
    try:
        path = Path(path).resolve(strict=True)
        stat = path.stat()
        if stat.st_size != row['size_bytes']:
            raise ValueError('frame size does not match manifest')
        identity = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, row['sha256'])
        # The absolute path bypasses the regular WRF index and never uses its
        # remote mirror. The transport already checked the manifest digest.
        grid = wrf._get_grid_cached(str(path), level, None, identity)
        if (grid.cycle, grid.valid_time, grid.forecast_minutes, grid.wind_time_model) != (
            row['cycle'], row['valid_time'], row['forecast_minutes'], NATIVE_WRF_TIME_MODEL
        ):
            raise ValueError('frame time does not match manifest')
        if (len(grid.lons) < 2 or len(grid.lats) < 2 or grid.u.shape != (len(grid.lats), len(grid.lons))
                or grid.v.shape != grid.u.shape):
            raise ValueError('invalid wind grid shape')
        west, south, east, north = _bounds(index)
        domain = (max(west, float(grid.lons[0])), max(south, float(grid.lats[-1])),
                  min(east, float(grid.lons[-1])), min(north, float(grid.lats[0])))
        if domain[0] >= domain[2] or domain[1] >= domain[3]:
            raise ValueError('grid does not cover requested region')
        return grid, domain
    except (OSError, KeyError, TypeError, ValueError, BadZipFile, EOFError) as exc:
        raise HTTPException(502, '自定义风场数据不完整，或缺少所选高度层') from exc


def _overlapping_bounds(domain, bbox):
    if not bbox:
        return domain
    try:
        west, south, east, north = parse_bbox(bbox)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    overlap = (max(domain[0], west), max(domain[1], south), min(domain[2], east), min(domain[3], north))
    if overlap[0] >= overlap[2] or overlap[1] >= overlap[3]:
        raise HTTPException(404, '查询区域与自定义风场没有交集')
    return overlap


def _axis_window(axis, lower, upper):
    first = max(0, np.searchsorted(axis, lower, side='right') - 1)
    stop = min(len(axis), np.searchsorted(axis, upper, side='left') + 1)
    return slice(first, stop)


def _make_frame(job_id, index, row, path, level, bbox):
    grid, domain = _read_grid(index, row, path, level)
    region = _overlapping_bounds(domain, bbox)
    cols = _axis_window(grid.lons, region[0], region[2])
    rows = _axis_window(-grid.lats, -region[3], -region[1])
    grid = replace(grid, lons=grid.lons[cols], lats=grid.lats[rows], u=grid.u[rows, cols], v=grid.v[rows, cols],
                   terrain=None, source=SOURCE)
    # Retain native cells at the edges for interpolation, including selections
    # smaller than one cell. The renderer uses the exact bounds for clipping.
    metadata = dict(source=SOURCE, cycle=grid.cycle, cycle_bj=grid.cycle_bj, level=grid.level,
                    forecast_hour=grid.forecast_hour, wind_time_model=grid.wind_time_model,
                    wind_time_step_seconds=NATIVE_WRF_STEP_SECONDS, valid_time_bj=grid.valid_time_bj,
                    unit='m/s', bbox=region, downscale_bounds=region, downscale_job_id=job_id,
                    forecast_revision=_revision(job_id, index),
                    grid=dict(nx=len(grid.lons), ny=len(grid.lats), dx=float(grid.lons[1] - grid.lons[0]),
                              dy=float(grid.lats[0] - grid.lats[1])))
    return wind_frames.encode([wind_frames.from_grid(grid, metadata)], 'wrf')


def _point(index, row, path, level, lon, lat):
    grid, domain = _read_grid(index, row, path, level)
    if not (domain[0] <= lon <= domain[2] and domain[1] <= lat <= domain[3]):
        raise HTTPException(404, '坐标超出自定义降尺度范围')
    result = point_value(grid, lon, lat)
    if not math.isfinite(result['wind_speed']):
        raise HTTPException(404, '所选位置缺少有效风场数据')
    return dict(result, level=grid.level, valid_time=grid.valid_time, unit='m/s')


def _use_gzip(request):
    for token in request.headers.get('accept-encoding', '').lower().split(','):
        name, _, parameter = token.strip().partition(';')
        if name.strip() == 'gzip':
            if not parameter:
                return True
            key, _, value = parameter.strip().partition('=')
            try:
                return key.strip() == 'q' and 0 < float(value) <= 1
            except ValueError:
                return False
    return False


def router(load_product, *, lease=None):
    """Mount before the gateway catch-all. Only the resolver may acquire NPZ files.

    ``load_product(job_id, forecast_minutes, valid_time)`` returns a validated
    job manifest and the local path to the one requested frame (or None for
    a catalogue read). Translate unavailable jobs and transport errors there.
    """
    api = APIRouter(prefix='/api/downscale/jobs/{job_id}')
    acquire = lease or (lambda _job_id: nullcontext())

    @api.get('/times')
    async def times(job_id: str):
        index, _ = await load_product(job_id, None, None)
        return await run_in_threadpool(_catalogue, job_id, index)

    async def resolve(job_id, forecast_minutes, valid_time, cycle):
        if forecast_minutes is None and valid_time is None:
            raise HTTPException(422, '请选择一个预报时次')
        index, path = await load_product(job_id, forecast_minutes, valid_time)
        row = frame_record(index, forecast_minutes, valid_time)
        if cycle is not None and cycle != row['cycle']:
            raise HTTPException(409, '该时次不属于选定的自定义风场批次')
        return index, row, path

    @api.get('/frame')
    async def frame(request: Request, job_id: str, forecast_minutes: int | None = Query(None, ge=0),
                    valid_time: str | None = None, cycle: str | None = None,
                    level: str = '100m AGL', bbox: str | None = None):
        with acquire(job_id):
            index, row, path = await resolve(job_id, forecast_minutes, valid_time, cycle)
            encoded = await run_in_threadpool(_make_frame, job_id, index, row, path, level, bbox)
        use_gzip = _use_gzip(request)
        etag = '"' + encoded.etag + ('-gzip' if use_gzip else '') + '"'
        headers = {'ETag': etag, 'Cache-Control': 'private, no-cache', 'Vary': 'Accept-Encoding',
                   'X-Wind-Frame-Codec': '1'}
        if etag in (value.strip() for value in request.headers.get('if-none-match', '').split(',')):
            return Response(status_code=304, headers=headers)
        if use_gzip:
            headers['Content-Encoding'] = 'gzip'
        body = encoded.compressed if use_gzip else encoded.body
        return Response(body, media_type=wind_frames.MIME, headers=headers)

    @api.get('/point')
    async def point(job_id: str, lon: float = Query(ge=-180, le=180), lat: float = Query(ge=-90, le=90),
                    forecast_minutes: int | None = Query(None, ge=0), valid_time: str | None = None,
                    cycle: str | None = None, level: str = '100m AGL'):
        with acquire(job_id):
            index, row, path = await resolve(job_id, forecast_minutes, valid_time, cycle)
            return await run_in_threadpool(_point, index, row, path, level, lon, lat)

    return api

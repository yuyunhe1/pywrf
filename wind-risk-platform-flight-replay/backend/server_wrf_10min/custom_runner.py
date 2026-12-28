"""An isolated nested domain using the live producer's WPS, REAL and C1R physics."""
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace

if __package__:
    from .custom_inputs import contains, prepare_custom_blh, validate_request
else:
    from custom_inputs import contains, prepare_custom_blh, validate_request

BASE = Path('/root/pyWRF-automation')
PRODUCTION = BASE / 'operations/native_wrf_10min'


def nested_grid(region):
    # Keep the producer's 9/3 km Lambert grids. Calculate the projected extent
    # of the geographic rectangle, including the latitude extremum at stand_lon.
    lat = (region['north'] + region['south']) / 2
    lon = (region['west'] + region['east']) / 2
    rad = math.radians
    t = lambda a: math.tan(rad(45 + a / 2))
    n = math.log(math.cos(rad(30)) / math.cos(rad(60))) / math.log(t(60) / t(30))
    rho = lambda a: 6370 * math.cos(rad(30)) / n * (t(30) / t(a)) ** n
    theta = rad(region['east'] - lon) * n
    x = rho(region['south']) * math.sin(theta)
    y = max(rho(region['south']) - rho(lat), rho(lat) - rho(region['north']) * math.cos(theta))
    # 3 cells of halo on either side; 40 parent cells to the lateral boundaries.
    # At least 84 mass cells per axis for 8x8 REAL decomposition.
    grid = dict(ref_lat='%.10f' % lat, ref_lon='%.10f' % lon, stand_lon='%.10f' % lon)
    for axis, half in [('x', x), ('y', y)]:
        span = max(28, math.ceil((2 * half + 18) / 9))
        parent = 81 + span
        grid['e_we' if axis == 'x' else 'e_sn'] = '%d, %d' % (parent, span * 3 + 1)
        grid['ref_' + axis] = str((parent + 1) / 2)
        grid['i_parent_start' if axis == 'x' else 'j_parent_start'] = '1, 41'
    return grid


def cpu_assignment():
    # Keep clear of the regular producer's physical cores and their SMT peers.
    available = os.sched_getaffinity(0) - set(range(24, 40)) - set(range(72, 88))
    count = next((n for n in (64, 48, 36, 24, 16, 8, 4, 1) if n <= len(available)), 0)
    if not count:
        raise RuntimeError('No CPU outside the live producer')
    cpus = sorted(available)[:count]
    os.sched_setaffinity(0, cpus)
    return cpus


def load_producer():
    release = Path(json.loads((PRODUCTION / 'active.json').read_text())['directory']).resolve(strict=True)
    if release.parent != PRODUCTION:
        raise RuntimeError('Unexpected WRF producer directory')
    sys.path.insert(0, str(release))
    import gpu_runner as gpu
    import run_native as native
    return gpu, native


def prepare_domain(gpu, work, region, forcing_bounds):
    from netCDF4 import Dataset
    wps = work / 'wps'
    wps.mkdir()
    for name in ('geogrid', 'metgrid', 'ungrib', 'geogrid.exe', 'metgrid.exe', 'ungrib.exe'):
        (wps / name).symlink_to(BASE / 'WPS' / name)
    grid = (gpu.ASSETS / 'namelist.wps').read_text()
    for name, value in nested_grid(region).items():
        grid = gpu.namelist_value(grid, name, value)
    geography = BASE / 'operations/custom_downscale/geog'
    grid = gpu.namelist_value(grid, 'geog_data_path', "'%s/'" % geography)
    (wps / 'namelist.wps').write_text(grid)
    gpu.utils.run_checked(['./geogrid.exe'], str(wps), 'Custom geogrid')
    for dom in ('d01', 'd02'):
        with Dataset(str(wps / ('geo_em.' + dom + '.nc'))) as ds:
            lats, lons = ds['XLAT_M'][0], ds['XLONG_M'][0]
            if dom == 'd01':
                outer = dict(west=float(lons.min()), east=float(lons.max()),
                             south=float(lats.min()), north=float(lats.max()))
                if not contains(forcing_bounds, outer):
                    raise ValueError('GFS forcing does not cover the outer grid')
            else:
                inner = dict(west=float(lons[:, 0].max()), east=float(lons[:, -1].min()),
                             south=float(lats[0].max()), north=float(lats[-1].min()))
                if not contains(inner, region):
                    raise ValueError('Requested region is outside the nested grid')
    # prepare_real reads geometry from ASSETS; bind it to this process only.
    for name in ('namelist.input', 'real.exe'):
        (wps / name).symlink_to(gpu.ASSETS / name)
    gpu.ASSETS = wps
    return wps


def _wps_block(task):
    from upstream import utils
    wps, forcing, cycle, first, last = task
    # Each block owns its namelist, ungrib output and scratch files. Never run
    # multiple MPI programs in the production WPS directory or share log files.
    with tempfile.TemporaryDirectory(prefix='met-', dir=str(wps.parent)) as name:
        block = Path(name)
        for asset in ('geogrid', 'metgrid', 'ungrib', 'metgrid.exe', 'ungrib.exe',
                      'geo_em.d01.nc', 'geo_em.d02.nc'):
            (block / asset).symlink_to(wps / asset)
        shutil.copyfile(str(wps / 'namelist.wps'), str(block / 'namelist.wps'))
        utils.run_wps(str(block), str(forcing), str(block / 'namelist.wps'), 2,
                      cycle + timedelta(hours=first), cycle + timedelta(hours=last),
                      gfs_layout='gdex', interval_seconds=3600, gfs_cycle_time=cycle, reuse_geogrid=True)
        outputs = list(block.glob('met_em.d0*.nc'))
        if len(outputs) != (last - first + 1) * 2:
            raise RuntimeError('Incomplete metgrid block')
        for file in outputs:
            os.replace(str(file), str(wps / file.name))


def prepare_weather(gpu, wps, forcing, cycle, hours, cpus):
    cycle = cycle.replace(tzinfo=None)
    workers = min(6, len(cpus), (hours + 1) // 2)
    if workers < 2:
        gpu.utils.run_wps(str(wps), str(forcing), str(wps / 'namelist.wps'), 2,
                          cycle, cycle + timedelta(hours=hours), gfs_layout='gdex', interval_seconds=3600,
                          gfs_cycle_time=cycle, reuse_geogrid=True)
        return
    boundaries = [i * (hours + 1) // workers for i in range(workers + 1)]
    tasks = [(wps, forcing, cycle, a, b-1) for a, b in zip(boundaries, boundaries[1:])]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_wps_block, tasks))
    path = wps / 'namelist.wps'
    grid = path.read_text()
    for key, timepoint in [('start_date', cycle), ('end_date', cycle + timedelta(hours=hours))]:
        stamp = timepoint.strftime("'%Y-%m-%d_%H:%M:%S'")
        grid = gpu.namelist_value(grid, key, stamp + ', ' + stamp)
    path.write_text(grid)


def export_frame(task):
    minute, path, cycle, args = task
    import numpy as np
    from run_native import legacy, file_digest, NATIVE_MODEL, export_wrf_file
    records = export_wrf_file(path, cycle, args)
    if len(records) != 1:
        raise ValueError('Unexpected native frame count')
    record = records[0]
    target = args.cache_dir / record.relative_path
    with np.load(str(target), allow_pickle=False) as data:
        if int(data['forecast_minutes']) != minute or str(data['wind_time_model']) != NATIVE_MODEL:
            raise ValueError('Native frame identity mismatch')
        for name in ('u', 'v'):
            if not np.isfinite(data[name]).all():
                raise ValueError('Invalid wind output')
    return dict(cycle=legacy.format_utc(cycle), cycle_bj=legacy.format_bj(cycle),
                forecast_hour=minute / 60, forecast_minutes=minute, valid_time=legacy.format_utc(record.valid_time),
                valid_time_bj=legacy.format_bj(record.valid_time), path=record.relative_path, bbox=record.bbox,
                size_bytes=target.stat().st_size, sha256=file_digest(target), wind_time_model=NATIVE_MODEL,
                output_interval_seconds=600)


def run(folder, job, stage):
    import numpy as np
    cpus = cpu_assignment()
    gpu, native = load_producer()
    region = job['bounds']
    validate_request(dict(region, hours=job['hours']), job['coverage'])
    cycle = datetime.fromisoformat(job['cycle'])
    first = round((datetime.fromisoformat(job['start_time']) - cycle).total_seconds() / 60)
    last = first + job['hours'] * 60
    hours = math.ceil(last / 60)
    if first < 0 or first % 10 or hours > 48:
        raise ValueError('Invalid simulation window')
    if shutil.disk_usage(folder).free < 100 * 1024**3:
        raise RuntimeError('Insufficient scratch space')
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='scratch-', dir=str(folder)) as scratch:
        work = Path(scratch)
        stage('geogrid')
        wps = prepare_domain(gpu, work, region, job['forcing_bounds'])
        stage('meteorology')
        prepare_weather(gpu, wps, folder / 'forcing', cycle, hours, cpus)
        case = work / 'case'
        gpu.prepare_real(wps, case, cycle, hours, cpus)
        ready = work / 'input'
        ready.mkdir()
        for name in ('namelist.input', 'wrfinput_d01', 'wrfinput_d02', 'wrfbdy_d01'):
            os.link(str(case / name), str(ready / name))
        for path in [case / 'namelist.input', wps / 'namelist.wps']:
            shutil.copy2(str(path), str(folder / path.name))
        prepare_custom_blh(cycle, hours, ready, work / 'hpbl',
                           BASE / 'operations/gpu_wrf_runs' / cycle.strftime('%Y%m%d%H') / 'gfs_hpbl',
                           report=lambda reused, fetched: print('HPBL', reused, 'cached', fetched, 'missing'))
        # A private writable CuPy cache and read-only access to the production tables.
        # All mutable WPS/REAL paths stay under this job, never under the live producer.
        gpu_root = folder.parent.parent / 'engine' / gpu.ROOT.name
        gpu_root.mkdir(exist_ok=True, parents=True)
        for name in ('tables', 'gpuwm'):
            if not (gpu_root / name).exists():
                (gpu_root / name).symlink_to(gpu.ROOT / name)
        gpu.ROOT = gpu_root
        deadline = time.monotonic() + 900
        stage('waiting_gpu')
        while True:
            try:
                gpu.choose_gpu()
                break
            except RuntimeError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(10)
        stage('integrating')
        stats = gpu.integrate(ready, work, hours, cpus, folder)
        stage('exporting')
        raw = native.validate_raw(work / 'output/wrfout', cycle, hours)
        cache = work / 'product'
        args = SimpleNamespace(cache_dir=cache, domain=2, heights=native.legacy.DEFAULT_HEIGHTS_M,
                               output_spacing_deg=None, forecast_hours=hours, cache_variables=[])
        tasks = [(m, raw[m], cycle, args) for m in range(first, last + 1, 10)]
        with ProcessPoolExecutor(max_workers=min(len(cpus), 8)) as pool:
            rows = list(pool.map(export_frame, tasks))
        with np.load(str(cache / rows[0]['path']), allow_pickle=False) as frame:
            args.cache_variables = sorted(['u', 'v'] + json.loads(str(frame['cache_variables'].item())))
        index = native.index_payload(rows, args)
        index.update(bounds=region, job_id=job['job_id'], forecast_duration_minutes=job['hours'] * 60,
                     engine=gpu.ENGINE, blh_source=gpu.FORCING)
        if len(index['files']) != job['hours'] * 6 + 1:
            raise ValueError('Incomplete custom forecast')
        native.atomic_json(cache / 'index.json', index)
        native.atomic_json(folder / 'receipt.json', dict(stats, native_frames=len(rows),
                           total_seconds=time.monotonic() - started, cycle=cycle.isoformat(), engine=gpu.ENGINE))
        os.replace(str(cache), str(folder / 'product'))

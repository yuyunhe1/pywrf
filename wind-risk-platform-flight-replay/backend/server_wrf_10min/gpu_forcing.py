"""Read hourly GFS surface HPBL for the same forecast cycle as WRF."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlencode

import numpy as np
from netCDF4 import Dataset

WGRIB2 = '/opt/miniconda3/envs/gfs_crop/bin/wgrib2'


def analysis_records(cycle, inventory, pressure_levels):
    levels = {level.replace('_',' ') for level in pressure_levels if level.endswith('_mb')}
    required = {(var,level) for var in ('HGT','TMP','SPFH','UGRD','VGRD') for level in levels}
    required.update({('TMP','2 m above ground'),('SPFH','2 m above ground'),
                     ('UGRD','10 m above ground'),('VGRD','10 m above ground'),('PRMSL','mean sea level')})
    records = []
    stamp = 'd='+cycle.strftime('%Y%m%d%H')
    for line in inventory.splitlines():
        fields = line.split(':')
        if len(fields)>5 and fields[2]==stamp and fields[5]=='anl' and (fields[3],fields[4]) in required:
            records.append(line)
    keys = {tuple(row.split(':')[3:5]) for row in records}
    if keys!=required or len(records)!=len(required):
        raise ValueError('Incomplete GFS analysis for '+stamp)
    return records


def recover_analysis(cycle, target, levels):
    """Mirror the published global analysis if the NOMADS subset request stalls."""
    hh=cycle.strftime('%H')
    url=('https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.%s/%s/atmos/gfs.t%sz.pgrb2.0p25.f000'
         % (cycle.strftime('%Y%m%d'),hh,hh))
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(target.parent)) as tmp:
        full=Path(tmp)/'analysis.grib2'
        subset=Path(tmp)/'subset.grib2'
        subprocess.run(['curl','-fsSL','--connect-timeout','10','--max-time','300','-o',str(full),url],
                       check=True)
        inventory=subprocess.check_output([WGRIB2,str(full),'-s'],universal_newlines=True)
        rows=analysis_records(cycle,inventory,levels)
        subprocess.run([WGRIB2,str(full),'-i','-grib',str(subset)],check=True,
                       input='\n'.join(rows)+'\n',universal_newlines=True,stdout=subprocess.DEVNULL)
        result=subprocess.check_output([WGRIB2,str(subset),'-s'],universal_newlines=True)
        if len(analysis_records(cycle,result,levels))!=len(result.splitlines()):
            raise ValueError('Unexpected records in mirrored GFS analysis')
        subset.replace(target)


def fetch_hpbl(cycle, hour, target, bounds):
    """Fetch just the HPBL GRIB message, then decode its actual cycle and valid time."""
    ymd, hh = cycle.strftime('%Y%m%d'), cycle.strftime('%H')
    name = 'gfs.t%sz.pgrb2.0p25.f%03d' % (hh, hour)
    base = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.%s/%s/atmos/%s' % (ymd, hh, name)
    curl = ['curl', '-fsSL', '--connect-timeout', '10', '--max-time', '65', '--retry', '2']
    with tempfile.TemporaryDirectory(dir=str(target.parent)) as tmp:
        message = Path(tmp) / 'hpbl.grib2'
        try:
            rows = subprocess.check_output(curl + [base + '.idx'], universal_newlines=True).splitlines()
            ids = [i for i, row in enumerate(rows) if ':HPBL:surface:' in row]
            if len(ids) != 1 or ids[0] + 1 >= len(rows):
                raise ValueError('HPBL absent or ambiguous in source inventory')
            i = ids[0]
            start, end = int(rows[i].split(':')[1]), int(rows[i+1].split(':')[1])-1
            status = subprocess.check_output(curl + ['--range', '%d-%d' % (start, end),
                '--max-filesize', str(end-start+1), '-o', str(message), '-w', '%{http_code}', base], universal_newlines=True)
            if status != '206' or message.stat().st_size != end-start+1:
                raise ValueError('GFS byte-range response mismatch')
        except (subprocess.CalledProcessError, ValueError):
            west, east, south, north = bounds
            params = dict(dir='/gfs.%s/%s/atmos' % (ymd, hh), file=name, var_HPBL='on',
                lev_surface='on', subregion='', leftlon=west, rightlon=east, bottomlat=south, toplat=north)
            url = 'https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25_1hr.pl?' + urlencode(params)
            subprocess.run(curl + ['-o', str(message), url], check=True)
        output = Path(tmp) / 'field.nc'
        # Crop on the source grid, with a halo outside the parent WRF domain.
        sub = Path(tmp) / 'regional.grib2'
        w, e, s, n = bounds
        subprocess.run([WGRIB2, str(message), '-small_grib', '%d:%d' % (w,e), '%d:%d' % (s,n), str(sub)],
                       stdout=subprocess.DEVNULL, check=True)
        subprocess.run([WGRIB2, str(sub), '-netcdf', str(output)], stdout=subprocess.DEVNULL, check=True)
        output.replace(target)


def interpolate(lats, lons, field, target_lat, target_lon):
    # Linear interpolation on the native latitude/longitude grid, bounded on both axes.
    if (np.any(np.diff(lats) <= 0) or np.any(np.diff(lons) <= 0)
            or target_lat.min() < lats[0] or target_lat.max() > lats[-1]
            or target_lon.min() < lons[0] or target_lon.max() > lons[-1]):
        raise ValueError('HPBL does not cover this WRF domain')
    y = np.clip(np.searchsorted(lats, target_lat)-1, 0, len(lats)-2)
    x = np.clip(np.searchsorted(lons, target_lon)-1, 0, len(lons)-2)
    wy = (target_lat-lats[y])/(lats[y+1]-lats[y])
    wx = (target_lon-lons[x])/(lons[x+1]-lons[x])
    return ((1-wy)*((1-wx)*field[y,x]+wx*field[y,x+1])
               + wy*((1-wx)*field[y+1,x]+wx*field[y+1,x+1])).astype('f4')


def prepare_blh(cycle, hours, case, cache):
    grids = {}
    for dom in ('d01','d02'):
        with Dataset(str(case / ('wrfinput_' + dom))) as ds:
            grids[dom] = tuple(np.asarray(ds[k][0]) for k in ('XLAT','XLONG'))
    lat, lon = grids['d01']
    bounds = (int(np.floor(lon.min()))-1, int(np.ceil(lon.max()))+1,
              int(np.floor(lat.min()))-1, int(np.ceil(lat.max()))+1)
    cache.mkdir(parents=True, exist_ok=True)
    files = [cache / ('f%03d.nc' % h) for h in range(hours+1)]
    def fetch(item):
        hour, target = item
        if not target.is_file():
            fetch_hpbl(cycle, hour, target, bounds)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(fetch, enumerate(files)))
    series = {dom: [] for dom in grids}
    for hour, path in enumerate(files):
        try:
            with Dataset(str(path)) as ds:
                var = ds['HPBL_surface']
                tm = ds['time']
                if (var.units != 'm' or len(tm) != 1 or tm.reference_time != cycle.timestamp()
                        or tm[0] != (cycle+timedelta(hours=hour)).timestamp()):
                    raise ValueError('GFS HPBL units or forecast lineage mismatch')
                field = np.ma.filled(var[0], np.nan)
                for dom, (lat,lon) in grids.items():
                    value = interpolate(ds['latitude'][:], ds['longitude'][:], field, lat, lon)
                    if not np.all(np.isfinite(value)) or np.any(value <= 0):
                        raise ValueError('Missing or nonpositive HPBL on ' + dom)
                    series[dom].append(value)
        except Exception:
            path.unlink()  # An interrupted or stale source is downloaded again on retry.
            raise
    for dom, values in series.items():
        a = np.stack(values)
        source_hour = np.broadcast_to(np.arange(hours+1,dtype='f4')[:,None,None], a.shape)
        np.savez(case / ('blh_'+dom+'.npz'), blh0=a, blh1=np.concatenate((a[1:],a[-1:])), source_hour=source_hour)

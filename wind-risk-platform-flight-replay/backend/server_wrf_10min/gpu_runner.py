"""GFS -> real.exe -> C1R/SLAB GPU WRF for the resident native-10-minute producer."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from uuid import uuid4

import numpy as np
from netCDF4 import Dataset

from upstream import utils
from gpu_forcing import prepare_blh

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT/'inputs'
BASE = Path('/root/pyWRF-automation')
IMAGE = 'sha256:cb500e000c065578c70584bd6d91ed708e9be4919c7178d236927a6f0fb19aae'
ENGINE = 'ArWen 3.0.1 / C1R SLAB / GFS HPBL'
FORCING = 'GFS surface HPBL, hourly, same forecast cycle'


def configure_cpu(count):
    if not 1 <= count <= 16:
        raise ValueError('GPU producer accepts 1 to 16 host CPUs')
    assigned = sorted(os.sched_getaffinity(0) & set(range(24, 40)))[:count]
    if not assigned:
        raise RuntimeError('Host CPUs 24-39 unavailable for GPU production')
    os.sched_setaffinity(0, set(assigned))
    for key in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS'):
        os.environ[key] = '1'
    return assigned


def namelist_value(text, key, value):
    pattern = r'(?im)^(\s*' + re.escape(key) + r'\s*=)[^\n]*'
    text, count = re.subn(pattern, lambda m: m[1] + ' ' + value + ',', text)
    if count != 1:
        raise ValueError('Expected one namelist entry for '+key)
    return text


def prepare_wps(work, cycle, args):
    directory = work/'wps'
    directory.mkdir()
    for name in ('geogrid','metgrid','ungrib','geogrid.exe','metgrid.exe','ungrib.exe'):
        (directory/name).symlink_to(BASE/'WPS'/name)
    for domain in ('d01','d02'):
        name = 'geo_em.'+domain+'.nc'
        if args.reuse_geogrid:
            (directory/name).symlink_to(ASSETS/name)
    shutil.copy2(str(ASSETS/'namelist.wps'),str(directory/'namelist.wps'))
    start = cycle.replace(tzinfo=None)
    end = start + timedelta(hours=args.forecast_hours)
    utils.run_wps(str(directory), str(args.gfs_dir), str(directory/'namelist.wps'), 2, start, end,
                  gfs_layout='gdex', interval_seconds=3600, gfs_cycle_time=start, reuse_geogrid=args.reuse_geogrid)
    return directory


def prepare_real(wps, case, cycle, hours, cpus):
    """Use the C1R real.exe surface transfer with temperature from this cycle only."""
    case.mkdir()
    for domain in ('d01','d02'):
        paths = sorted(wps.glob('met_em.'+domain+'.*.nc'))
        if len(paths) != hours+1:
            raise ValueError('Missing hourly metgrid input on '+domain)
        total = None
        for h, path in enumerate(paths):
            with Dataset(str(path)) as ds:
                stamp = ds['Times'][0].tobytes().decode()
                if stamp != (cycle+timedelta(hours=h)).strftime('%Y-%m-%d_%H:%M:%S'):
                    raise ValueError('Incorrect GFS metgrid valid time')
                t = np.ma.filled(ds['TT'][0,0], np.nan).astype('f8')
                if not np.all((t>170) & (t<400)):
                    raise ValueError('Invalid GFS surface temperature proxy')
                total = t if total is None else total+t
        average = (total/len(paths)).astype('f4')
        for path in paths:
            with Dataset(str(path),'r+') as ds:
                ds['TAVGSFC'][0] = average
                ds.setncattr('FLAG_TAVGSFC',np.int32(1))
                ds.setncattr('FLAG_TSK',np.int32(0))
            (case/path.name).symlink_to(path)
    text = (ASSETS/'namelist.input').read_text()
    grid = (ASSETS/'namelist.wps').read_text()
    patch = dict(interval_seconds='3600',time_step='45',history_interval='60,10',
                 run_days=str(hours//24),run_hours=str(hours%24))
    for key in ('e_we','e_sn','i_parent_start','j_parent_start'):
        match = re.search(r'(?im)^\s*'+key+r'\s*=\s*([^!\n]+)',grid)
        patch[key] = match[1].strip().rstrip(',')
    for prefix, stamp in [('start',cycle),('end',cycle+timedelta(hours=hours))]:
        for part in ('year','month','day','hour'):
            v = str(getattr(stamp,part))
            patch[prefix+'_'+part] = v+','+v
    for key,val in patch.items():
        text = namelist_value(text,key,val)
    # The historical 36 h C1R cases have a prescribed SST. ArWen otherwise
    # changes the ocean scheme automatically when the horizon reaches 48 h.
    if re.search(r'(?im)^\s*sf_ocean_physics\s*=',text):
        text = namelist_value(text,'sf_ocean_physics','0')
    else:
        text = text.replace('&physics\n','&physics\n sf_ocean_physics = 0,\n')
    # The platform's reduced GFS profiles use linear vertical interpolation in real.exe.
    real_only = ' interp_type=1,\n force_sfc_in_vinterp=0,\n zap_close_levels=0.0,\n'
    (case/'namelist.input').write_text(text.replace('&domains\n','&domains\n'+real_only))
    (case/'real.exe').symlink_to(ASSETS/'real.exe')
    for table in (BASE/'WRF/run').iterdir():
        if table.is_file() and not table.name.startswith(('namelist','wrf','real','ndown','tc.exe','ideal.exe')):
            if not (case/table.name).exists():
                (case/table.name).symlink_to(table.resolve())
    env = utils.runtime_environment()
    prefix = '/opt/miniconda3/envs/pywrf'
    env.update(PATH=prefix+'/bin:'+env['PATH'],LD_LIBRARY_PATH=prefix+'/lib:'+env.get('LD_LIBRARY_PATH',''),
               OMPI_MCA_hwloc_base_binding_policy='none')
    cmd = ['mpirun','--allow-run-as-root','--oversubscribe','--bind-to','none','-np',str(len(cpus)),'./real.exe']
    subprocess.run(cmd,cwd=str(case),env=env,check=True)
    utils.check_rsl_success(str(case),'SUCCESS COMPLETE REAL_EM INIT','real.exe')
    # These real.exe-only flags have already been consumed when building wrfinput.
    for key in ('ghg_input','use_tavg_for_tsk'):
        text = re.sub(r'(?im)^\s*'+key+r'\s*=.*\n','',text)
    (case/'namelist.input').write_text(text)
    for domain in ('d01','d02'):
        with Dataset(str(case/('wrfinput_'+domain))) as ds:
            land = np.asarray(ds['LANDMASK'][0])>.5
            soil = np.asarray(ds['TSLB'][0])[:,land]
            tsk = np.asarray(ds['TSK'][0])[land]
            if (soil.shape[0]!=5 or not np.all((soil>170)&(soil<400))
                    or not np.allclose(soil,tsk[None,:],atol=.002,rtol=0)):
                raise ValueError('Invalid five-layer C1R SLAB initialization on '+domain)


def choose_gpu():
    listing = subprocess.check_output(['nvidia-smi','--query-gpu=index,memory.used,utilization.gpu',
        '--format=csv,noheader,nounits'],universal_newlines=True)
    allowed = []
    for row in listing.splitlines():
        device, used, utilization = map(int,row.split(','))
        if device in (2,3) and used < 1024 and utilization < 10:
            allowed.append((used,utilization,device))
    if not allowed:
        raise RuntimeError('GPUs 2 and 3 are occupied, retry at next poll')
    return min(allowed)[2]


def integrate(case, work, hours, cpus, audit):
    gpu = choose_gpu()
    os.environ.setdefault('LANG','C.UTF-8')
    cache = ROOT/'cupy'
    cache.mkdir(exist_ok=True)
    volumes = [(case,'/case','ro'),(work,'/work','rw'),(ROOT/'tables','/root/.gpuwm/tables','ro'),
               (cache,'/cache','rw'),(Path('/usr/local/cuda-12.4'),'/usr/local/cuda','ro')]
    package = '/opt/pilot-env/lib/python3.14/site-packages/gpuwm/'
    for name in ('core/ysu.py','core/physics.py','core/c1r_blh.py','core/kernels/ysu_480.cu','wrfinput_forecast.py'):
        volumes.append((ROOT/'gpuwm'/name,package+name,'ro'))
    env = dict(NVIDIA_VISIBLE_DEVICES=str(gpu),LANG='C.UTF-8',LC_ALL='C.UTF-8',PYTHONUTF8='1',
        CUDA_PATH='/usr/local/cuda',LD_LIBRARY_PATH='/usr/local/cuda/lib64:/usr/local/nvidia/lib:/usr/local/nvidia/lib64',
        OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',CUPY_CACHE_DIR='/cache',GPUWM_WRF_EXACT='1',
        C1R_BLH_SOURCE='/case',C1R_BLH_AUDIT='/work/blh.jsonl')
    cmd = ['docker','run','--rm','--name','wrf-platform-'+uuid4().hex[:12],'--runtime=nvidia',
           '--cpuset-cpus='+','.join(map(str,cpus)),'--network=none','--memory=32g','--shm-size=2g','--pids-limit=512']
    for k,v in env.items():
        cmd.extend(['-e',k+'='+v])
    for source,target,mode in volumes:
        cmd.extend(['-v','%s:%s:%s'%(source,target,mode)])
    cmd.extend(['-w','/work',IMAGE,'gpuwm','run','--wrfinput','/case','--outdir','/work/output',
                '--run-seconds',str(hours*3600),'--history-compression','none','--benchmark'])
    started = time.monotonic()
    print('[GPU] integrating on GPU %d with host CPUs %s' % (gpu,cpus),flush=True)
    if (audit/'gpu.log').is_file():
        (audit/'gpu.log').rename(audit/('gpu-previous-'+uuid4().hex[:8]+'.log'))
    with (audit/'gpu.log').open('w') as log:
        subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,check=True)
    if 'SUCCESS COMPLETE SIMULATION' not in (audit/'gpu.log').read_text(errors='replace'):
        raise RuntimeError('Missing successful GPU completion')
    rows = [json.loads(s) for s in (work/'blh.jsonl').read_text().splitlines()]
    for dom in (1,2):
        hours_used = {r['source_hour'] for r in rows if r['domain']==dom and r['max_height_error_m']==0}
        if not set(range(hours)).issubset(hours_used):
            raise ValueError('Incomplete external HPBL coverage on d%02d'%dom)
    shutil.copy2(str(work/'blh.jsonl'),str(audit/'blh.jsonl'))
    return dict(gpu=gpu, cpu_ids=cpus, integration_seconds=time.monotonic()-started)


def run(cycle,args,stage):
    from run_native import atomic_json, validate_raw
    cpus = configure_cpu(args.num_proc)
    label = cycle.strftime('%Y%m%d%H')
    root = args.base_dir/'operations/gpu_wrf_runs'
    root.mkdir(exist_ok=True,parents=True)
    audit = root/label
    audit.mkdir(exist_ok=True)
    # Temporary data can reach tens of GB per cycle, including WPS global intermediates.
    with tempfile.TemporaryDirectory(prefix='.gpu-work-',dir=str(root)) as name:
        work = Path(name)
        inputs = audit/('input-'+ROOT.name+'-%dh'%args.forecast_hours)
        if not inputs.exists():
            wps = prepare_wps(work,cycle,args)
            case = work/'case'
            prepare_real(wps,case,cycle,args.forecast_hours,cpus)
            ready = work/'input'
            ready.mkdir()
            for item in ('namelist.input','wrfinput_d01','wrfinput_d02','wrfbdy_d01'):
                os.link(str(case/item),str(ready/item))
            prepare_blh(cycle,args.forecast_hours,ready,audit/'gfs_hpbl')
            os.replace(str(ready),str(inputs))
        shutil.copy2(str(inputs/'namelist.input'),str(audit/'namelist.input'))
        stats = integrate(inputs,work,args.forecast_hours,cpus,audit)
        raw = validate_raw(work/'output/wrfout',cycle,args.forecast_hours)
        fluxes = {k:0.0 for k in ('HFX','LH','QFX')}
        for minute,path in sorted(raw.items()):
            with Dataset(str(path)) as ds:
                for k in fluxes:
                    value = np.ma.filled(ds[k][0],np.nan)
                    if not np.isfinite(value).all():
                        raise ValueError('Nonfinite '+k)
                    fluxes[k] = max(fluxes[k],float(np.max(np.abs(value))))
                for k in ('U','V','PBLH'):
                    if not np.isfinite(np.ma.filled(ds[k][0],np.nan)).all():
                        raise ValueError('Nonfinite '+k)
            stamp = (cycle+timedelta(minutes=minute)).strftime('%Y-%m-%d_%H:%M:%S')
            shutil.move(str(path),str(stage/('wrfout_d02_'+stamp)))
        if not all(fluxes.values()):
            raise ValueError('Missing active SLAB surface fluxes')
        stats.update(engine=ENGINE,blh_source=FORCING,image=IMAGE,cycle=cycle.isoformat(),
                     hours=args.forecast_hours,native_frames=len(raw),peak_abs_flux=fluxes)
        atomic_json(stage/'gpu_run.json',stats)
        atomic_json(audit/'gpu_run.json',stats)

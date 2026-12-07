"""Install read-only inputs for a new GPU producer release on the WRF host."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from gpu_runner import BASE, IMAGE


def install(root):
    subprocess.run(['docker','image','inspect',IMAGE],stdout=subprocess.DEVNULL,check=True)
    live = BASE/'operations/native_wrf_10min/active.json'
    current = json.loads(live.read_text())
    source = Path(current['directory'])
    pilot = BASE/'research/wrf_gpu_pilot_20261113'
    validation = BASE/'research/wrf_gpu_lsm_validation_20261118'
    repair = BASE/'research/era5_wrf_teacher_validation/v3_c1_repair_nodownload'
    files = {
        'gpuwm/wrfinput_forecast.py': pilot/'patches/wrfinput_forecast.py',
        'inputs/real.exe': repair/'build/WRF/main/real.exe',
        'inputs/namelist.input': repair/'config/final_WINTER_WIND_namelist.input',
        'inputs/namelist.wps': BASE/'WPS/namelist.wps',
    }
    for name in ('core/ysu.py','core/physics.py','core/c1r_blh.py','core/kernels/ysu_480.cu'):
        files['gpuwm/'+name] = validation/'patches'/name
    for name in ('geo_em.d01.nc','geo_em.d02.nc'):
        files['inputs/'+name] = BASE/'WPS'/name
    for path in (pilot/'tables').rglob('*'):
        if path.is_file():
            files['tables/'+path.relative_to(pilot/'tables').as_posix()] = path
    hashes = {}
    for name,original in files.items():
        previous = source/name
        src = previous if previous.is_file() else original
        dst = root/name
        dst.parent.mkdir(parents=True,exist_ok=True)
        if dst.resolve()!=src.resolve():
            shutil.copy2(str(src),str(dst))
        hashes[name] = hashlib.sha256(dst.read_bytes()).hexdigest()
    rollback = root/'rollback/active.json'
    if not rollback.exists() and root!=source:
        rollback.parent.mkdir(exist_ok=True)
        shutil.copy2(str(live),str(rollback))
    (root/'assets.json').write_text(json.dumps(dict(image=IMAGE,files=hashes),indent=2)+'\n')
    return len(hashes)

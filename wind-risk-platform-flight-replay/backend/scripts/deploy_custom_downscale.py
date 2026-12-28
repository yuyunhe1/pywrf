"""Install only the isolated custom forecast worker on the configured WRF host."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import paramiko

SRC = Path(__file__).resolve().parents[1] / 'server_wrf_10min'
ROOT = '/root/pyWRF-automation/operations/custom_downscale'
PY = '/opt/miniconda3/envs/pywrf/bin/python3.7'
UNIT = 'wind-custom-downscale.service'
SERVICE = f'''[Unit]
Description=Wind platform custom WRF forecast queue
After=docker.service network-online.target

[Service]
Type=simple
WorkingDirectory={ROOT}
ExecStart={PY} -u {ROOT}/current/custom_queue.py worker
Restart=on-failure
RestartSec=10
UMask=0077
Nice=8
Environment=HOME=/root USER=root LANG=en_US.UTF-8 PYTHONIOENCODING=utf-8
Environment=OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
Environment=CONDA_PREFIX=/opt/miniconda3/envs/pywrf NETCDF=/opt/miniconda3/envs/pywrf
Environment=PATH=/opt/miniconda3/envs/pywrf/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
Environment=WRFIO_NCD_LARGE_FILE_SUPPORT=1 NETCDF_classic=1
MemoryLimit=48G

[Install]
WantedBy=multi-user.target
'''


def run(client, command, stdin=b''):
    entry, out, err = client.exec_command(command, timeout=35)
    if stdin:
        entry.write(stdin)
        entry.flush()
    entry.channel.shutdown_write()
    text = out.read().decode('utf8')
    error = err.read().decode('utf8', 'replace')
    if out.channel.recv_exit_status():
        raise RuntimeError(text + error)
    return text


def connect():
    client = paramiko.SSHClient()
    client.load_system_host_keys(str(Path.home() / '.ssh/known_hosts'))
    keys = [Path.home() / '.ssh' / name for name in ('pywrf_server_ed25519', 'gdex_proxy_ed25519')]
    key = os.getenv('PLATFORM_SSH_KEY') or next(str(path) for path in keys if path.is_file())
    client.connect(os.getenv('PLATFORM_SSH_HOST', '10.129.59.14'), username='root', key_filename=key,
                   timeout=8, allow_agent=False, look_for_keys=False)
    return client


def deploy():
    files = {name: (SRC / name).read_bytes() for name in ('custom_runner.py', 'custom_queue.py', 'custom_inputs.py', 'custom_geog.py', 'custom_progress.py')}
    files[UNIT] = SERVICE.encode()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    release = ROOT + '/releases/' + stamp
    with connect() as client:
        run(client, 'install -d -m 700 ' + shlex.quote(release))
        with client.open_sftp() as sftp:
            for name, raw in files.items():
                with sftp.open(release + '/' + name, 'wb') as f:
                    f.write(raw)
        manifest = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
        script = f'''
from pathlib import Path
import fcntl,hashlib,json,os,py_compile,subprocess,sys
root=Path({ROOT!r}); release=Path({release!r}); unit={UNIT!r}
for name,digest in {manifest!r}.items():
    path=release/name
    assert hashlib.sha256(path.read_bytes()).hexdigest()==digest
    if name.endswith('.py'): py_compile.compile(str(path),doraise=True)
sys.path.insert(0,str(release))
import custom_queue,custom_runner
custom_runner.load_producer()
assert (root/'geog/manifest.json').is_file(), 'Run server_wrf_10min/custom_geog.py on the WRF host before deploying'
options=custom_queue.options()
assert options.get('hours'), options
service=Path('/etc/systemd/system')/unit
if service.exists():assert str(root/'current/custom_queue.py') in service.read_text()
current=root/'current'
previous=current.resolve() if current.is_symlink() else None
old_service=service.read_bytes() if service.exists() else None
def select(path):
    tmp=root/('.next-'+release.name)
    tmp.symlink_to(path)
    tmp.replace(current)
with custom_queue.lock('submit.lock'):
    if custom_queue.JOBS.exists() and any(j['status'] in custom_queue.PENDING for j in custom_queue.statuses()):
        raise SystemExit('A custom forecast is active; keep its worker')
    try:
        select(release)
        service.write_bytes((release/unit).read_bytes())
        subprocess.check_call(['systemctl','daemon-reload'])
        subprocess.check_call(['systemctl','enable',unit])
        subprocess.check_call(['systemctl','restart',unit])
        subprocess.check_call(['systemctl','is-active','--quiet',unit])
    except BaseException:
        if previous and old_service:
            select(previous)
            service.write_bytes(old_service)
            subprocess.call(['systemctl','daemon-reload'])
            subprocess.call(['systemctl','restart',unit])
        raise
print(json.dumps(dict(release=release.name,options=options)))
'''
        print(run(client, PY + ' -', script.encode()))


if __name__ == '__main__':
    deploy()

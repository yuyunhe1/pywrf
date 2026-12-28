"""Preview and install the daily retention timer on the verified WRF host."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import shlex

from deploy_custom_downscale import connect, run, SRC, PY

ROOT = '/root/pyWRF-automation/operations/platform_retention'
UNIT = 'wind-platform-retention'
SERVICE = f'''[Unit]
Description=Expire inactive wind forecasts, derived grids and custom downscales
After=docker.service

[Service]
Type=oneshot
WorkingDirectory={ROOT}
ExecStart={PY} -B {ROOT}/current/daily_retention.py --apply
Nice=15
IOSchedulingClass=idle
UMask=0077
TimeoutStartSec=100min
'''
TIMER = f'''[Unit]
Description=Daily wind data maintenance at 02:00 Asia/Shanghai (host local time)

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true
AccuracySec=1s
Unit={UNIT}.service

[Install]
WantedBy=timers.target
'''


def deploy(install):
    files = {name: (SRC / name).read_bytes() for name in
             ('daily_retention.py', 'native_retention.py', 'custom_retention.py')}
    files[UNIT + '.service'] = SERVICE.encode()
    files[UNIT + '.timer'] = TIMER.encode()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    release = ROOT + '/releases/' + stamp
    with connect() as client:
        run(client, 'install -d -m 700 ' + ' '.join(map(shlex.quote, [ROOT, ROOT + '/releases', release])))
        with client.open_sftp() as sftp:
            for name, data in files.items():
                with sftp.open(release + '/' + name, 'wb') as stream:
                    stream.write(data)
        manifest = {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
        preflight = f'''
import hashlib, subprocess, sys
from pathlib import Path
release=Path({release!r})
assert Path('/etc/localtime').read_bytes()==Path('/usr/share/zoneinfo/Asia/Shanghai').read_bytes()
for name,expected in {manifest!r}.items():
    data=(release/name).read_bytes()
    assert hashlib.sha256(data).hexdigest()==expected
    if name.endswith('.py'):compile(data,name,'exec')
subprocess.check_call([sys.executable,'-B',str(release/'daily_retention.py')])
'''
        report = json.loads(run(client, PY + ' -', preflight.encode()))
        print(json.dumps(dict(release=release, preview=report)), flush=True)
        if not install:
            return
        if report['status'] != 'ok' or report['apply'] or report['removed_bytes']:
            raise RuntimeError('Daily preview was not complete; timer has not been modified')
        activate = f'''
import fcntl, os, subprocess as sp
from pathlib import Path
root, release, unit=Path({ROOT!r}),Path({release!r}),{UNIT!r}
units=Path('/etc/systemd/system')
current=root/'current'
assert not os.path.lexists(str(current)) or current.is_symlink() and current.resolve().parent==root/'releases'
previous=current.resolve() if current.is_symlink() else None
timer=unit+'.timer'
paths=[units/(unit+'.service'),units/timer]
for path in paths:
    assert not path.is_symlink()
    if path.exists():assert previous and path.read_bytes()==(previous/path.name).read_bytes()
def ctl(*args):sp.check_call(['systemctl',*args])
def select(target):
    tmp=root/('.next-'+release.name)
    tmp.symlink_to(target)
    tmp.replace(current)
    for path in paths:
        temp=units/('.'+path.name+'-'+release.name)
        temp.write_bytes((target/path.name).read_bytes())
        temp.replace(path)
fd=os.open(str(root),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
try:
    select(release)
    ctl('daemon-reload')
    ctl('enable',timer)
    ctl('start' if not previous else 'restart',timer)
    ctl('is-active','--quiet',timer)
    ctl('is-enabled','--quiet',timer)
except BaseException:
    if previous:
        select(previous)
        ctl('daemon-reload')
        ctl('restart',timer)
    else:
        sp.call(['systemctl','stop',timer])
        sp.call(['systemctl','disable',timer])
        for path in paths:
            if path.exists() and path.read_bytes()==(release/path.name).read_bytes():path.unlink()
        if current.is_symlink() and current.resolve()==release:current.unlink()
        ctl('daemon-reload')
    raise
finally:
    os.close(fd)
sp.check_call(['systemctl','list-timers','--no-pager',timer])
'''
        print(run(client, PY + ' -', activate.encode()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install', action='store_true', help='Enable the timer after a successful preview')
    deploy(parser.parse_args().install)

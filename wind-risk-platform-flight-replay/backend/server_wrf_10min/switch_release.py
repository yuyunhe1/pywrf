"""Switch the native WRF watcher between immutable releases at an idle boundary."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import time
from uuid import uuid4

BASE = Path('/root/pyWRF-automation')
ROOT = Path(__file__).resolve().parent
MARKER = BASE/'operations/native_wrf_10min/active.json'
ENTRY = BASE/'run_realtime_wrf_platform_cache.py'
TMUX = ['tmux','-L','native_wrf_10min']
BACKUP = ROOT/'rollback/active.json'


def write_marker(data):
    from cpu_loan import production_priority

    with production_priority(BASE):
        p = MARKER.with_name('.active-'+uuid4().hex)
        p.write_bytes(data)
        os.replace(str(p),str(MARKER))


def watcher():
    pane = subprocess.check_output(TMUX+['display-message','-p','-t','production','#{pane_pid}'],universal_newlines=True)
    proc = Path('/proc')/pane.strip()
    cmd = [os.fsdecode(v) for v in (proc/'cmdline').read_bytes().split(b'\0') if v]
    deployed = Path(json.loads(MARKER.read_text())['directory'])/'run_native.py'
    if (BASE != (proc/'cwd').resolve() or '--watch' not in cmd or
            not any(Path(v) in (ENTRY,deployed) for v in cmd[:4])):
        raise RuntimeError('Unexpected process in the production tmux pane')
    return int(proc.name),cmd,proc


def start(args,env):
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    log = BASE/'logs'/('native_wrf_'+stamp+'.log')
    shell = 'exec '+' '.join(shlex.quote(s) for s in args)+' > '+shlex.quote(str(log))+' 2>&1'
    subprocess.run(TMUX+['new-session','-d','-s','production',shell],cwd=str(BASE),env=env,check=True)
    for _ in range(100):
        time.sleep(.1)
        if not log.exists():
            continue
        pid,_,proc = watcher()
        if any(Path(os.path.realpath(str(f)))==BASE/'.native_wrf_production.lock' for f in (proc/'fd').iterdir()):
            return dict(pid=pid,log=str(log))
    raise RuntimeError('New watcher did not acquire the production lock')


def switch(rollback):
    before = MARKER.read_bytes()
    current = json.loads(before)
    if hashlib.sha256(ENTRY.read_bytes()).hexdigest()!=current['entry_sha256'] or ROOT.parent!=MARKER.parent:
        raise ValueError('Unexpected CLI or release path')
    if rollback:
        if current['directory']!=str(ROOT):
            raise ValueError('A different release is active')
        after = BACKUP.read_bytes()
    else:
        previous=json.loads(BACKUP.read_text())
        if current!=previous:
            raise ValueError('Previous release changed')
        proof=json.loads((ROOT/'canary-check.json').read_text())
        checked=proof.get('all_raw_npz_uv_exactly_equal',proof.get('all_uv_equal'))
        if not checked or proof.get('frames',proof.get('native_frames',0)) < 2:
            raise ValueError('Incomplete platform canary')
        new_config = dict(current,directory=str(ROOT),engine='ArWen 3.0.1 / C1R SLAB / GFS HPBL',
            previous_directory=current['directory'],activated_at=datetime.now(timezone.utc).isoformat())
        after = (json.dumps(new_config,indent=2)+'\n').encode()
    old_pid,cmd,proc = watcher()
    env = dict(os.fsdecode(s).split('=',1) for s in (proc/'environ').read_bytes().split(b'\0') if b'=' in s)
    for k in ('TMUX','TMUX_PANE'):
        env.pop(k,None)
    old_entry = next(i for i,arg in enumerate(cmd[:4]) if Path(arg).name in ('run_native.py',ENTRY.name))
    args = list(cmd)
    args[old_entry] = str(ENTRY)
    os.kill(old_pid,signal.SIGSTOP)
    try:
        for _ in range(50):
            if 'State:\tT' in (proc/'status').read_text():
                break
            time.sleep(.02)
        else:
            raise RuntimeError('Could not freeze watcher at the idle boundary')
        if (proc/'task'/str(old_pid)/'children').read_text().strip():
            raise RuntimeError('Producer is processing a batch')
        with (proc/'fd/1').open('rb') as log:
            log.seek(max(0,os.fstat(log.fileno()).st_size-2048))
            last = log.read().decode(errors='replace').splitlines()[-1]
        if 'next batch check in 600 seconds' not in last:
            raise RuntimeError('Producer is still working, try at its next idle boundary')
        if MARKER.read_bytes()!=before:
            raise RuntimeError('Active marker changed during cutover')
        write_marker(after)
    except BaseException:
        os.kill(old_pid,signal.SIGCONT)
        raise
    os.kill(old_pid,signal.SIGTERM)
    os.kill(old_pid,signal.SIGCONT)
    try:
        for _ in range(80):
            if not proc.exists() and subprocess.run(TMUX+['has-session','-t','production'],
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('Old watcher did not exit')
        result = start(args,env)
    except BaseException:
        write_marker(before)
        if subprocess.run(TMUX+['has-session','-t','production'],
                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
            start(cmd,env)
        raise
    result.update(old_pid=old_pid, directory=json.loads(after)['directory'],old_directory=current['directory'],
                  switched_at=datetime.now(timezone.utc).isoformat(),rollback=rollback)
    (ROOT/('rollback-receipt.json' if rollback else 'activation.json')).write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--rollback',action='store_true')
    args=parser.parse_args()
    with (MARKER.parent/'.switch.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        switch(args.rollback)

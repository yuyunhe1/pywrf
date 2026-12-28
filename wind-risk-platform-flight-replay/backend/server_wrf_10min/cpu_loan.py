"""Host-local coordination for the interruptible research CPU lane."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import tempfile
import time

FREEZER = Path('/sys/fs/cgroup/freezer/cn_wrf_geo_v1_watch_lane2')
READY = '.research_cpu_loan_ready.json'
LOCK = '.research_cpu_loan.lock'
PROC = Path('/proc')


def _root(base):
    return Path(base)/'operations/native_wrf_10min'


@contextmanager
def lease(base, timeout=0):
    import fcntl

    path = _root(base)/LOCK
    if path.parent.resolve(strict=True) != path.parent:
        raise RuntimeError('redirected CPU loan lock directory')
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        inode = os.fstat(fd)
        if (not stat.S_ISREG(inode.st_mode) or inode.st_uid != os.geteuid() or
                inode.st_mode & 0o077 or inode.st_nlink != 1):
            raise RuntimeError('unsafe CPU loan lock')
        deadline = time.monotonic()+timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(.02)
        if not os.path.samestat(inode, path.lstat()):
            raise RuntimeError('CPU loan lock was replaced')
        yield True
    finally:
        os.close(fd)


def readiness(base, release, pid, ticks):
    return dict(protocol=1, pid=pid, start_ticks=ticks, release=str(release),
                boot_id=(PROC/'sys/kernel/random/boot_id').read_text().strip())


def advertise(base, release):
    pid = os.getpid()
    ticks = int((PROC/str(pid)/'stat').read_text().rsplit(') ',1)[1].split()[19])
    folder = _root(base)
    if folder.resolve(strict=True) != folder:
        raise RuntimeError('redirected CPU loan directory')
    with tempfile.NamedTemporaryFile(mode='w', dir=folder, delete=False) as stream:
        json.dump(readiness(base, release, pid, ticks), stream)
        temporary = Path(stream.name)
    temporary.replace(folder/READY)


def _freeze(timeout):
    if not FREEZER.exists() and not FREEZER.is_symlink():
        return
    if FREEZER.resolve(strict=True) != FREEZER or not FREEZER.is_dir():
        raise RuntimeError('unverified CPU loan freezer')
    path = FREEZER/'freezer.state'
    path.write_text('FROZEN\n')
    deadline = time.monotonic()+timeout
    while path.read_text().strip() != 'FROZEN':
        if time.monotonic() >= deadline:
            raise RuntimeError('research CPU loan did not freeze before production')
        time.sleep(.02)


@contextmanager
def production_priority(base):
    with lease(base, timeout=3) as acquired:
        if not acquired:
            raise RuntimeError('research CPU loan did not release its admission lock')
        _freeze(timeout=3)
        yield

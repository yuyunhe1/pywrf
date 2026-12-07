"""Run on the Linux deployment host. Only retired, generated cache generations are eligible."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
import subprocess


ROOT=Path("/root/pyWRF-automation/wind-platform-api/shared")
GENERATION=re.compile(r"\d{8}T\d{12}Z")


def retired():
    active=subprocess.check_output(["docker","ps","-q"],text=True).split()
    mounts=set()
    for cid in active:
        paths=subprocess.check_output(["docker","inspect","--format",
            "{{range .Mounts}}{{if eq .Destination \"/cache\"}}{{println .Source}}{{end}}{{end}}",cid],text=True)
        mounts.update(Path(path).resolve() for path in paths.splitlines() if path)
    age=datetime.now(timezone.utc).timestamp()-72*3600
    for channel in ("primary","acceptance"):
        root=ROOT/channel/"forecast"
        if not root.is_dir() or root.resolve()!=root: continue
        for path in root.iterdir():
            if (GENERATION.fullmatch(path.name) and path.is_dir() and not path.is_symlink() and
                path.resolve().parent==root and path.resolve() not in mounts and path.stat().st_mtime<age):
                yield path


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    for path in retired():
        print(path)
        if args.apply: shutil.rmtree(path)

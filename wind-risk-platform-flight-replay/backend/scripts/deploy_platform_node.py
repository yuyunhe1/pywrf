"""Stage a versioned Linux backend on the WRF host. Requires verified SSH host keys."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import sqlite3
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone
import paramiko

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE.parents[1]
STATE = ROOT / "data" / "platform_gateway"
REMOTE = "/root/pyWRF-automation/wind-platform-api"
REMOTE_WRF = "/root/pyWRF-automation/data/wrf_platform_cache_10min"
BASE_IMAGE = "wind-platform-api:py311-v1"
IMAGE = "wind-platform-api:py31118-v2"
# 20261124 / CPython 3.11.18 / x86_64 GNU Linux, install-only stripped archive.
PYTHON_URL = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/assets/788324772?download=1"
PYTHON_SHA256 = "d873f435e58d396a18858d4f52a335f1abe8cea385cb9d411ec511f958249d54"


def execute(client, command, timeout=240):
    channel_in, out, err = client.exec_command(command, timeout=timeout)
    channel_in.close()
    message = out.read().decode(errors="replace")
    errors = err.read().decode(errors="replace")
    if out.channel.recv_exit_status():
        raise RuntimeError(errors[-900:] or message[-900:] or "远程命令失败")
    return message.strip()


def transfer(sftp, client, path, target):
    tmp = target + ".upload"
    sftp.put(str(path), tmp)
    with path.open("rb") as stream:
        expected = hashlib.file_digest(stream,"sha256").hexdigest()
    if execute(client,"sha256sum " + shlex.quote(tmp)).split()[0] != expected:
        raise ValueError("上传哈希不一致")
    execute(client, "mv -- " + shlex.quote(tmp) + " " + shlex.quote(target))


def ensure_image(sftp, client, tmp):
    if execute(client, f"docker image ls -q {IMAGE}"):
        return
    if not execute(client, f"docker image ls -q {BASE_IMAGE}"):
        execute(client, f"mkdir -p {REMOTE}/build")
        transfer(sftp, client, BASE/"deploy/platform-node.Dockerfile", REMOTE+"/build/Dockerfile")
        transfer(sftp, client, BASE/"requirements.txt", REMOTE+"/build/requirements.txt")
        execute(client, f"cd {REMOTE}/build && docker build --network host --pull=false -t {BASE_IMAGE} . >../logs/build.log 2>&1", timeout=1200)
    # Keep the existing numerical wheels and upgrade the interpreter that parses
    # numpy headers concurrently in the two departure-time searches (CPython #106905).
    build = REMOTE+"/build-python31118"
    execute(client, f"mkdir -p {build}")
    archive = tmp/"cpython.tar.gz"
    if not archive.is_file():
        request = urllib.request.Request(PYTHON_URL, headers={"Accept":"application/octet-stream"})
        with urllib.request.urlopen(request, timeout=120) as response, archive.open("wb") as target:
            shutil.copyfileobj(response, target)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream,"sha256").hexdigest() != PYTHON_SHA256:
            raise ValueError("Python 运行时文件哈希不一致")
    transfer(sftp, client, archive, build+"/cpython.tar.gz")
    transfer(sftp, client, BASE/"deploy/platform-runtime.Dockerfile", build+"/Dockerfile")
    execute(client, f"cd {build} && docker build --pull=false -t {IMAGE} . >../logs/build-python31118.log 2>&1", timeout=1200)


def deploy(args):
    state = STATE / "acceptance" if args.trial else STATE
    state.mkdir(parents=True, exist_ok=True)
    secret = state / "node.key"
    if not secret.exists():
        with secret.open("x",encoding="ascii") as f:
            f.write(secrets.token_hex(32))
    channel = "acceptance" if args.trial else "primary"
    port = 18083 if args.trial else 18081
    shared = f"{REMOTE}/shared/{channel}"
    ct = "wind-platform-" + channel
    release = f"{REMOTE}/releases/" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    client = paramiko.SSHClient()
    client.load_system_host_keys(str(Path.home()/".ssh/known_hosts"))
    client.connect(args.host, username="root", key_filename=str(args.key),timeout=10, allow_agent=False, look_for_keys=False)
    with client, client.open_sftp() as sftp, tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        execute(client, f"umask 077; mkdir -p {release} {shared}/exports {shared}/forecast {REMOTE}/shared/gfs {REMOTE}/logs {REMOTE}/shared/tiles")
        ensure_image(sftp, client, tmp)
        cache=f"{shared}/forecast/{release.split('/')[-1]}"
        execute(client,f"mkdir -p {cache}")
        archive=tmp/"backend.tgz"
        with tarfile.open(archive,"w:gz") as tar:
            for folder in ("app","config","planners","native"):
                for f in sorted((BASE/folder).rglob("*")):
                    if f.is_file() and "__pycache__" not in f.parts and f.suffix not in (".pyc",".pyd"):
                        tar.add(f, "backend/"+str(f.relative_to(BASE)).replace(os.sep,"/"))
            for name in ("download_gfs_hourly_70vars_realtime.py","gfs_s3_fallback.py"):
                tar.add(ROOT/name,name)
        transfer(sftp, client, archive,release+"/backend.tgz")
        execute(client,f"tar xzf {release}/backend.tgz -C {release}")
        # Seed a new database only. Redeployment always reuses existing history.
        if execute(client, f"test -f {shared}/routes.sqlite3 && echo yes || echo no") == "no":
            dbpath=tmp/"routes.sqlite3"
            with closing(sqlite3.connect(dbpath)) as dest:
                if not args.trial:
                    with closing(sqlite3.connect((BASE/"routes.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)) as src:
                        src.backup(dest)
                else:
                    dest.execute("PRAGMA user_version=1")
            if not args.trial:
                for file in (BASE/"data/exported_routes").iterdir():
                    if file.is_file() and file.suffix in (".json",".waypoints"):
                        transfer(sftp,client,file,shared+"/exports/"+file.name)
            transfer(sftp,client,dbpath,shared+"/routes.sqlite3")
        env=dict(PLATFORM_NODE_ROLE="server",PLATFORM_CLUSTER=channel,PLATFORM_SERVER_RETENTION="0" if args.trial else "1",PLATFORM_NODE_TOKEN=secret.read_text().strip(),
                 ROUTE_DB_PATH="/state/routes.sqlite3", ROUTE_EXPORT_DIR="/state/exports",MAP_TILE_CACHE_DIR="/tiles",
                 FORECAST_DERIVED_CACHE_DIR="/cache",FORECAST_DISK_RESERVE_GIB="100", WRF_CACHE_DIR="/wrf", WRF_NATIVE_10MIN_REQUIRED="1",
                 WRF_CACHE_AUTO_SYNC_INDEX="0",WRF_CACHE_SYNC_ON_STARTUP="0",WRF_V3_AUTO_SYNC="0",
                 GFS_DATA_DIRS="/gfs",GFS_REALTIME_DOWNLOAD_DIR="/gfs/hourly",GFS_REALTIME_LOG_DIR="/logs",
                 GFS_DOWNLOADER_SCRIPT="/srv/platform/download_gfs_hourly_70vars_realtime.py",GFS_AUTO_DOWNLOAD="0" if args.trial else "1",
                 GFS_REALTIME_CHECK_INTERVAL_SECONDS="1800",ROUTE_PLAN_TIMEOUT_SECONDS="7200",
                 ROUTE_PLAN_MAX_TEMPORAL_LABELS="600000",ROUTE_PLAN_MEMORY_RESERVE_MB="32768",
                 ROUTE_PLAN_PROCESS_MEMORY_MB="8192",ROUTE_PLAN_CGROUP_RESERVE_MB="6144",
                 ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS="120",ROUTE_PLAN_DIRECTION_PROCESSES="2",
                 ROUTE_PLAN_WORKERS="1",ROUTE_PLAN_DEPARTURE_CONCURRENCY="2",ROUTE_PLAN_RISK_BACKEND="scalar",
                 OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",MKL_NUM_THREADS="1",NUMEXPR_NUM_THREADS="1",TZ="Asia/Shanghai")
        envfile=shared+"/node.env"
        with sftp.open(envfile,"w") as target:
            target.write("".join(f"{key}={val}\n" for key,val in env.items()))
        sftp.chmod(envfile,0o600)
        name = execute(client, f"docker ps -a --filter 'name=^{ct}$' --format '{{{{.Names}}}}'")
        retired = ct + "-previous-" + release.split("/")[-1]
        if name==ct:
            execute(client,f"docker stop -t 65 {ct} && docker rename {ct} {retired}")
        try:
            execute(client,f"docker run -d --name {ct} --restart unless-stopped --cpus 16 --memory 48g --memory-swap 48g "
                f"--health-cmd='curl -fsS --max-time 4 http://127.0.0.1:{port}/api/health >/dev/null' "
                f"--health-interval=60s --log-opt max-size=16m --log-opt max-file=3 --env-file {envfile} --network host "
                f"-v {release}:/srv/platform:ro -v {cache}:/cache -v {shared}:/state -v {REMOTE}/shared/gfs:/gfs "
                f"-v {REMOTE_WRF}:/wrf:ro -v {REMOTE}/shared/tiles:/tiles -v {REMOTE}/logs:/logs "
                f"-e PYTHONDONTWRITEBYTECODE=1 -w /state {IMAGE} python -m uvicorn app.main:app "
                f"--app-dir /srv/platform/backend --host 127.0.0.1 --port {port}")
            execute(client,f"for i in $(seq 1 50); do if curl -fsS --max-time 3 http://127.0.0.1:{port}/api/health >/dev/null; then exit 0; fi; sleep 1; done; docker logs --tail 20 {ct}; exit 1")
        except Exception:
            if name==ct:
                execute(client,f"docker stop {ct}; docker rename {ct} {ct}-failed-{port}; docker rename {retired} {ct} && docker start {ct}")
            raise
        transfer(sftp,client,BASE/"scripts/prune_platform_cache.py",REMOTE+"/prune_platform_cache.py")
        execute(client,f"/opt/miniconda3/bin/python {REMOTE}/prune_platform_cache.py --apply")
        print(json.dumps(dict(channel=channel,release=release,port=port,container=ct)))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--trial",action="store_true")
    parser.add_argument("--host",default="10.129.59.14")
    keys=[Path.home()/".ssh"/n for n in ("pywrf_server_ed25519","gdex_proxy_ed25519")]
    parser.add_argument("--key",type=Path,default=next((p for p in keys if p.exists()),keys[0]))
    deploy(parser.parse_args())

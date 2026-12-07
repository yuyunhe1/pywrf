"""Loopback operations for the VPN gateway. Never mounted under the public /api proxy."""
import base64
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import RLock
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from . import route_storage as storage
from .forecast_store import STORE_SCHEMA
from .grid_coverage import SPATIAL_RISK_MODEL
from .models import RouteRecord
from .wrf_timeline import get_dataset, load_dataset, load_gfs_dataset
from . import wrf_cache_provider as wrf, gfs_provider as gfs

history_lock = RLock()


async def authorize(x_platform_key: str = Header(default="")):
    key = os.getenv("PLATFORM_NODE_TOKEN")
    if not key or not hmac.compare_digest(key, x_platform_key):
        raise HTTPException(403, "节点身份验证失败")


router = APIRouter(prefix="/internal/platform", dependencies=[Depends(authorize)], include_in_schema=False)


@router.get("/ready")
async def ready():
    return {"ok": True, "protocol": 1, "node": os.environ["PLATFORM_NODE_ROLE"],
            "cluster": os.environ.get("PLATFORM_CLUSTER","primary")}


def digest(value):
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(body).hexdigest()


@router.post("/pin")
def pin(body: dict):
    identifier = body.get("dataset_id")
    source, cycle, level = body.get("source"), body.get("cycle"), body.get("level")
    if not identifier and (source not in (None,"wrf","gfs") or not level):
        raise HTTPException(422, "缺少预报来源或高度")
    try:
        if identifier:
            data = get_dataset(identifier)
            source, level = source or data.source, level or data.level
        else:
            source = source or "wrf"
            if not cycle and body.get("valid_time"):
                cycle = (wrf._find_record_by_valid_time(body["valid_time"])["cycle"] if source == "wrf"
                         else gfs.find_file_by_valid_time(body["valid_time"]).cycle)
            data = (load_dataset if source == "wrf" else load_gfs_dataset)(level, datetime.now(timezone.utc), cycle)
        if not data.frames or not data.source_hashes or data.level != level or data.source != source:
            raise ValueError(data.error or "所选预报不可用")
        identity = [source, data.cycle, level, data.time_model, STORE_SCHEMA, SPATIAL_RISK_MODEL, sorted(data.source_hashes)]
        return dict(dataset_id=data.dataset_id, fingerprint=digest(identity), cycle=data.cycle, source=source, level=level)
    except (ValueError, KeyError, OSError, AttributeError) as exc:
        raise HTTPException(409, str(exc)) from exc


def tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS platform_receipts (id TEXT PRIMARY KEY, digest TEXT NOT NULL, pending INTEGER NOT NULL)")


def pending_ids(db):
    tables(db)
    return {r[0] for r in db.execute("SELECT id FROM platform_receipts WHERE pending=1")}


def export_files():
    from .main import EXPORT_DIR
    return [p for p in EXPORT_DIR.iterdir() if p.is_file() and p.suffix in (".json", ".waypoints")]


def pack_file(path):
    raw = path.read_bytes()
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": base64.b64encode(raw).decode("ascii")}


def unpack_files(files):
    result = {}
    for name, item in files.items():
        if not name or "/" in name or "\\" in name or ":" in name or Path(name).suffix not in (".json", ".waypoints"):
            raise ValueError("航线导出文件名无效")
        raw = base64.b64decode(item["bytes"], validate=True)
        if hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError("航线导出文件校验失败")
        result[name] = raw
    return result


def write_files(files):
    from .main import EXPORT_DIR
    for name, raw in files.items():
        path = EXPORT_DIR / name
        if path.is_file() and path.read_bytes() == raw:
            continue
        tmp = path.with_name(uuid4().hex + ".part")
        try:
            tmp.write_bytes(raw)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


@router.get("/history")
def history():
    with history_lock, storage._connect() as db:
        return dict(routes=storage.list_routes(), files={p.name: pack_file(p) for p in export_files()},
                    pending=sorted(pending_ids(db)))


@router.get("/history-version")
def history_version():
    with history_lock, storage._connect() as db:
        rows=[tuple(row) for row in db.execute("SELECT route_id,updated_at FROM routes ORDER BY route_id")]
        files=[]
        for f in export_files():
            stat=f.stat()
            files.append((f.name,stat.st_size,stat.st_mtime_ns))
        return digest([rows,sorted(files)])


@router.get("/pending")
def pending():
    with history_lock, storage._connect() as db:
        return sorted(pending_ids(db))


def new_export_path(record, rid):
    from .main import EXPORT_DIR, _safe_export_name
    return EXPORT_DIR / f"{_safe_export_name(record.name)[:48]}_{rid}.json"


@router.put("/save/{operation}")
def save(operation: UUID, record: RouteRecord):
    from . import main
    rid, signature = str(operation), digest(record.model_dump(mode="json"))
    main.v3_service.validate_record(record)
    with history_lock, storage._connect() as db:
        tables(db)
        db.execute("BEGIN IMMEDIATE")
        receipt = db.execute("SELECT digest,pending FROM platform_receipts WHERE id=?", (rid,)).fetchone()
        if receipt and receipt[0] != signature:
            raise HTTPException(409, "此保存编号已用于另一份航线")
        if not receipt:
            if db.execute("SELECT 1 FROM routes WHERE route_id=?", (rid,)).fetchone():
                raise HTTPException(409, "航线编号冲突")
            row = storage.save_route(record.model_dump(), rid, transaction=db)
            db.execute("INSERT INTO platform_receipts VALUES(?,?,1)", (rid, signature))
        else:
            row = storage._row(db.execute("SELECT * FROM routes WHERE route_id=?", (rid,)).fetchone())
            if not row:
                raise HTTPException(409, "航线已删除")
        path = new_export_path(record, rid)
        existing=main._export_files_for_route(rid) if receipt else []
        if existing and existing[0].with_suffix(".waypoints").is_file():
            path=existing[0]
            exported=main._exported_route_record(path)
        else:
            exported=main.export_route_to_json(record, rid, destination=path)
        return {**row, "exported_json": exported, "exported_waypoints": {"file_name": path.with_suffix(".waypoints").name}}


@router.get("/pending/{operation}")
def pending_record(operation: UUID):
    from .main import _export_files_for_route
    rid = str(operation)
    with history_lock, storage._connect() as db:
        if rid not in pending_ids(db):
            raise HTTPException(404, "记录已同步")
        route = storage.get_route(rid)
        files = {}
        for path in _export_files_for_route(rid):
            for file in (path, path.with_suffix(".waypoints")):
                files[file.name] = pack_file(file)
        if not route or not files:
            raise HTTPException(409, "离线保存尚未完整")
        return {"route": route, "files": files}


@router.put("/replica/{operation}")
def import_pending(operation: UUID, body: dict):
    rid, route = str(operation), body["route"]
    if route["route_id"] != rid:
        raise HTTPException(409, "航线编号不一致")
    files = unpack_files(body["files"])
    signature = digest(body)
    with history_lock, storage._connect() as db:
        tables(db)
        db.execute("BEGIN IMMEDIATE")
        receipt = db.execute("SELECT digest FROM platform_receipts WHERE id=?", (rid,)).fetchone()
        if receipt:
            if receipt[0] != signature:
                raise HTTPException(409, "服务器记录内容冲突")
        else:
            if db.execute("SELECT 1 FROM routes WHERE route_id=?", (rid,)).fetchone():
                raise HTTPException(409, "服务器已有此航线编号")
            storage.save_route(route, rid, transaction=db, preserve_times=True)
            write_files(files)
            db.execute("INSERT INTO platform_receipts VALUES(?,?,0)", (rid,signature))
    return {"digest": signature}


@router.post("/ack/{operation}")
def acknowledge(operation: UUID):
    with history_lock, storage._connect() as db:
        tables(db)
        db.execute("UPDATE platform_receipts SET pending=0 WHERE id=?", (str(operation),))
    return {"ok": True}


@router.put("/mirror")
def mirror(body: dict):
    if os.getenv("PLATFORM_NODE_ROLE") != "local":
        raise HTTPException(403, "镜像仅用于本机副本")
    from .main import _export_files_for_route
    files = unpack_files(body["files"])
    rows = {r["route_id"]: r for r in body["routes"]}
    with history_lock, storage._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        keep = pending_ids(db)
        keep_files = set()
        for rid in keep:
            for file in _export_files_for_route(rid):
                keep_files.update((file.name, file.with_suffix(".waypoints").name))
        for rid, row in rows.items():
            if rid not in keep:
                storage.save_route(row, rid, transaction=db, preserve_times=True)
        for (rid,) in db.execute("SELECT route_id FROM routes").fetchall():
            if rid not in keep and rid not in rows:
                db.execute("DELETE FROM routes WHERE route_id=?", (rid,))
        write_files({n:raw for n,raw in files.items() if n not in keep_files})
        for file in export_files():
            if file.name not in files and file.name not in keep_files:
                file.unlink(missing_ok=True)
    return {"ok":True}


@lru_cache(maxsize=512)
def file_hash(path, size, modified):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def published_gfs():
    rows = gfs.discover_files()
    cycles = set(sorted({r.cycle for r in rows})[-2:])
    return {r.path.name:r.path for r in rows if r.cycle in cycles}


@router.get("/gfs")
def gfs_manifest():
    files = {}
    for name, path in published_gfs().items():
        stat = path.stat()
        files[name] = [stat.st_size, file_hash(path, stat.st_size, stat.st_mtime_ns)]
    return files


@router.post("/refresh-gfs")
def refresh_gfs():
    gfs.refresh_file_index()
    return {"ok": True}


@router.post("/restore-local-downloads")
def restore_local_downloads():
    if os.getenv("PLATFORM_NODE_ROLE")!="local":
        raise HTTPException(403,"此操作仅适用于本机回退")
    from . import gfs_downloader
    os.environ.pop("PLATFORM_GFS_MIRROR",None)
    os.environ["GFS_AUTO_DOWNLOAD"]="1"
    gfs.refresh_file_index()
    gfs_downloader.start_polling(check_on_startup=True)
    return {"ok":True}


@router.get("/gfs/{name}")
def read_gfs(name: str):
    path = published_gfs().get(name)
    if path is None:
        raise HTTPException(404, "GFS 文件不可用")
    return FileResponse(path)

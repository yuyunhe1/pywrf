"""Stage and verify every updated GFS frame before publishing or refreshing the local index."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote


def matches(path, size, sha):
    if not path.is_file() or path.stat().st_size!=size: return False
    with path.open("rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()==sha


async def synchronize_gfs(g,folder):
    from app.forecast_retention import _enabled, _try_lock
    if not _enabled():
        return await _synchronize_gfs(g, folder, coordinated=False)
    folder.mkdir(parents=True, exist_ok=True)
    guard = _try_lock(folder/'.retention.lock', True)
    if guard is None:
        return
    with guard:
        return await _synchronize_gfs(g, folder, coordinated=True)


async def _synchronize_gfs(g,folder,coordinated):
    from app.forecast_store import check_cache_space
    manifest=await g.internal("server","GET","gfs")
    folder.mkdir(parents=True,exist_ok=True)
    index=folder/"published.json"
    current=json.loads(index.read_text(encoding="utf8")) if index.exists() else {}
    updated=current.copy()
    batches={}
    for name,info in manifest.items():
        m=re.fullmatch(r"(?:\d{4}_)?gfs_(\d{8})_(\d{2})z_f(\d{3})_[\w-]+\.grib2",name)
        if not m: continue
        batches.setdefault(m[1]+m[2],{})[int(m[3])]=(name,info)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y%m%d%H")
    required=set(range(1,37))
    with tempfile.TemporaryDirectory(dir=folder) as staging:
        for cycle,rows in batches.items():
            if cycle < cutoff or not required.issubset(rows): continue
            if coordinated and current and (datetime.strptime(cycle,'%Y%m%d%H').replace(tzinfo=timezone.utc)
                    + timedelta(hours=max(rows)) < datetime.now(timezone.utc)):
                continue
            files=[]
            for name,(size,sha) in rows.values():
                if not re.fullmatch("[a-f0-9]{64}",sha): raise ValueError("GFS 文件哈希无效")
                relative=sha+"/"+name
                files.append(relative)
                target=folder/relative
                if await asyncio.to_thread(matches,target,size,sha): continue
                check_cache_space(size,folder)
                await download(g,Path(staging)/name,target,name,size,sha)
            updated[cycle]=sorted(files)
        if not coordinated:
            updated={c:files for c,files in updated.items() if c >= cutoff}
        if updated!=current:
            tmp=Path(staging)/"published.json"
            tmp.write_text(json.dumps(updated,sort_keys=True),encoding="utf8")
            os.replace(tmp,index)
        # Also invalidate after a previous acknowledgement was lost, e.g. a
        # crash between atomic index publication and the API refresh.
        if updated or current: await g.internal("local","POST","refresh-gfs")
        if coordinated:
            return  # The local backend also checks saved routes and active readers.
        # Remove only verified mirror objects whose cycle is past retention.
        for path in folder.glob("*/*.grib2"):
            if not re.fullmatch(r"[a-f0-9]{64}", path.parent.name) or path.resolve().parent.parent != folder.resolve():
                continue
            match = re.fullmatch(r"(?:\d{4}_)?gfs_(\d{8})_(\d{2})z_f\d{3}_[\w-]+\.grib2", path.name)
            if match and match[1] + match[2] < cutoff:
                path.unlink(missing_ok=True)
                if not any(path.parent.iterdir()):
                    path.parent.rmdir()


async def download(g,tmp,target,name,size,sha):
    async with g.http.stream("GET",g.urls["server"]+"/internal/platform/gfs/"+quote(name),
                             headers={"X-Platform-Key":g.token}) as r:
        r.raise_for_status()
        with tmp.open("wb") as stream:
            async for part in r.aiter_bytes(): stream.write(part)
    if not await asyncio.to_thread(matches,tmp,size,sha): raise ValueError("GFS 文件校验失败")
    target.parent.mkdir(exist_ok=True)
    os.replace(tmp,target)

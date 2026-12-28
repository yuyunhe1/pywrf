"""Local HTTP/WebSocket gateway. Node selection and task ownership are independent."""
import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import gzip
import json
import logging
import os
from pathlib import Path
import re
import struct
from time import monotonic
from urllib.parse import quote
from uuid import UUID, uuid4
from collections import OrderedDict
import sqlite3

import httpx
import websockets
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.websockets import WebSocketDisconnect

from .downscale import router as downscale_router
from .sync import synchronize_gfs
from .weather_views import WeatherViews
from app.route_jobs import POLL_OWNER_HEADER
from app.planning_http import job_response

log = logging.getLogger("uvicorn.error")
JOB = re.compile(r"(/api/route/(?:recommendation|plan)/jobs)(?:/([\w-]+)(?:/(finish|owner|future-decision))?)?$")
STATE = Path(os.getenv("PLATFORM_STATE_DIR", Path(__file__).resolve().parents[3] / "data/platform_gateway"))
TERMINAL = {"completed","cancelled","timed_out","failed"}
VERSIONS = ("revision","progress_revision","workflow_revision")
NETWORK = (httpx.TransportError, asyncio.TimeoutError)
PROBE_INTERVAL = 2
PROBE_TIMEOUT = 2
NODE_FAILOVER_SECONDS = 18
SERVER_RECOVERY_SECONDS = 30
JOB_RECONNECT_SECONDS = 40


@dataclass
class Job:
    path: str
    body: dict
    node: str
    pin: dict
    id: str = field(default_factory=lambda: str(uuid4()))
    real: str = ""
    generation: int = 0
    retried_ack: bool = False
    cancelled: bool = False
    last_seen: float = field(default_factory=monotonic)
    lost_at: float | None = None
    last_contact: float | None = None
    last: dict = field(default_factory=dict)
    error: str = ""
    created: float = field(default_factory=monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def snapshot(self, **changes):
        base=self.generation*1_000_000
        return dict(dict(job_id=self.id, status="running", revision=base, progress_revision=base,
                         workflow_revision=base,timeout_seconds=7200, feasible=False, compute_finished=False),
                    **{**self.last,**changes,"job_id":self.id,"execution_node":self.node,"fallback_count":self.generation})


class Gateway:
    def __init__(self):
        self.urls = {n: os.getenv("PLATFORM_"+n.upper()+"_URL", default) for n,default in
                     (("local","http://127.0.0.1:8001"),("server","http://127.0.0.1:18081"))}
        self.weather_views = WeatherViews(self)
        self.token = (STATE/"node.key").read_text().strip()
        self.http = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(125,connect=2, pool=5))
        # Readiness must not wait behind GRIB synchronization, map bodies or planning requests.
        self.probes = httpx.AsyncClient(trust_env=False, timeout=PROBE_TIMEOUT,
                                        limits=httpx.Limits(max_connections=4, max_keepalive_connections=2))
        self.active = "local"
        self.healthy = False
        self.since = None
        self.off_since = monotonic()
        self.local_ready = False
        self.jobs, self.sequences, self.pins, self.cancel_queue = {}, {}, OrderedDict(), {}
        self.registry=sqlite3.connect(STATE/"forecasts.sqlite3")
        with self.registry:
            self.registry.execute("CREATE TABLE IF NOT EXISTS pins (id TEXT PRIMARY KEY,node TEXT,info TEXT,seen INTEGER)")
            self.registry.execute("DELETE FROM pins WHERE seen < unixepoch()-259200")
        self.work = set()
        self.history_lock = asyncio.Lock()
        self.last_mirror = None
        self.pending = 0
        self.sync_error = ""
        self.last_sync = None
        self.last_gfs = 0.

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.work.add(task)
        task.add_done_callback(self.work.discard)
        return task

    async def call(self,node,method,path,**kw):
        return await self.http.request(method,self.urls[node]+path,**kw)

    async def internal(self,node,method,path,**kw):
        if path!="pin": kw.setdefault("timeout",5)
        r = await self.call(node,method,"/internal/platform/"+path,headers={"X-Platform-Key":self.token},**kw)
        if r.is_error:
            try: detail = r.json().get("detail")
            except ValueError: detail = None
            raise HTTPException(r.status_code,detail or "节点请求失败")
        return r.json()

    async def ping(self,node):
        try:
            response = await asyncio.wait_for(self.probes.get(self.urls[node]+"/internal/platform/ready",
                                              headers={"X-Platform-Key":self.token}), PROBE_TIMEOUT)
            if not response.is_success:
                return False
            state = response.json()
            return (state.get("node")==node and state.get("protocol")==1
                    and state.get("cluster")==os.getenv("PLATFORM_CLUSTER","primary"))
        except (*NETWORK, HTTPException, ValueError):
            return False

    def record_probes(self, local_ready, good, forced, started):
        previous = self.active
        self.local_ready = local_ready
        if self.healthy and not good:
            self.off_since = started
            log.warning("Server readiness probe failed; waiting for reconnection")
        elif good and not self.healthy:
            log.info("Server readiness restored after %.1fs", started - self.off_since)
        self.healthy = good
        if good and not forced:
            if self.since is None:
                self.since = started
            if started - self.since >= SERVER_RECOVERY_SECONDS:
                self.active = "server"
        else:
            self.since = None
            if forced or (local_ready and started - self.off_since >= NODE_FAILOVER_SECONDS):
                self.active = "local"
        if self.active != previous:
            log.info("New-job routing %s -> %s (forced=%s, local_ready=%s, server_reachable=%s)",
                     previous, self.active, forced, local_ready, good)

    async def watch(self):
        while True:
            started=monotonic()
            local, good = await asyncio.gather(self.ping("local"),self.ping("server"))
            self.record_probes(local, good, (STATE/"force-local").exists(), started)
            for key,job in list(self.jobs.items()):
                if started-job.last_seen>1800 and not job.lock.locked():
                    self.jobs.pop(key,None)
            for key,(_,seen) in list(self.sequences.items()):
                if started-seen>7500: self.sequences.pop(key,None)
            await asyncio.sleep(max(.05,PROBE_INTERVAL-(monotonic()-started)))

    def status(self):
        return dict(active=self.active, local_ready=self.local_ready,server_reachable=self.healthy,
                    server_reconnecting=self.active=="server" and not self.healthy,
                    failover_seconds=NODE_FAILOVER_SECONDS, job_reconnect_seconds=JOB_RECONNECT_SECONDS,
                    local_forced=(STATE/"force-local").exists(),pending_saves=self.pending,
                    active_jobs=sum(not j.cancelled and not j.error and j.last.get("status") not in TERMINAL
                                    and monotonic()-j.last_seen<65 for j in self.jobs.values()),
                    history_busy=self.history_lock.locked(),sync_error=self.sync_error,last_sync=self.last_sync)

    async def pin(self,node,body):
        result=await self.internal(node,"POST","pin",json={k:body[k] for k in
            ("source","cycle","level","valid_time","dataset_id") if body.get(k) is not None})
        identifier=result["dataset_id"]
        if identifier not in self.pins:
            with self.registry:
                self.registry.execute("INSERT OR REPLACE INTO pins VALUES(?,?,?,unixepoch())",
                                      (identifier,node,json.dumps(result)))
        self.pins[identifier] = (node,result)
        if len(self.pins)>256: self.pins.popitem(last=False)
        return result

    def lookup(self,identifier):
        if identifier in self.pins: return self.pins[identifier]
        row=self.registry.execute("SELECT node,info FROM pins WHERE id=?",(identifier,)).fetchone()
        return (row[0],json.loads(row[1])) if row else None

    async def equivalent(self,node,pin):
        other=await self.pin(node,{k:pin[k] for k in ("source","cycle","level")})
        if other["fingerprint"]!=pin["fingerprint"]:
            raise HTTPException(409,"本机与原任务的预报文件不一致，请选择本机已有的完整预报批次")
        return other

    async def flush_one(self,key):
        package=await self.internal("local","GET","pending/"+key)
        received=await self.internal("server","PUT","replica/"+key,json=package)
        expected=hashlib.sha256(json.dumps(package,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        if received.get("digest")!=expected: raise ValueError("航线补传校验失败")
        await self.internal("local","POST","ack/"+key)

    async def sync_history(self):
        pending=await self.internal("local","GET","pending")
        self.pending=len(pending)
        if self.active!="server" or not self.healthy: return
        for key in pending:
            await self.flush_one(key)
            self.pending-=1
        signature=await self.internal("server","GET","history-version")
        if self.last_mirror!=signature:
            bundle=await self.internal("server","GET","history",timeout=20)
            await self.internal("local","PUT","mirror",json=bundle,timeout=20)
            self.last_mirror=signature
        self.last_sync=datetime.now(timezone.utc).isoformat()
        self.sync_error=""

    async def maintenance(self):
        while True:
            try:
                async with self.history_lock: await self.sync_history()
                if self.healthy:
                    for client,through in list(self.cancel_queue.items()):
                        await self.cancel_page("server",client,through)
                        if self.cancel_queue.get(client)==through: del self.cancel_queue[client]
                if self.active=="server" and monotonic()-self.last_gfs>1800 and os.getenv("PLATFORM_GFS_MIRROR"):
                    await synchronize_gfs(self,Path(os.environ["PLATFORM_GFS_MIRROR"]))
                    self.last_gfs=monotonic()
            except (httpx.HTTPError, HTTPException, OSError, ValueError) as exc:
                self.sync_error=str(exc)[:180]
            await asyncio.sleep(10)

    async def cancel_page(self,node,client,through):
        res=await self.call(node,"DELETE","/api/route/planning-clients/"+quote(client,safe=""),
                            params=dict(through=through,forget="true"),timeout=2)
        res.raise_for_status()

    def abandon(self,job):
        job.cancelled=True
        client=job.body.get("client_instance_id")
        seq=job.body.get("client_request_sequence")
        if job.node=="server" and client and seq is not None:
            self.cancel_queue[client]=max(seq,self.cancel_queue.get(client,-1))

    async def cancel_job(self, j):
        # A normal stop can reveal a better route retained during the animation.
        # Retrieve it before queuing the owner cleanup that may erase the result.
        j.cancelled = True
        node, generation, real = j.node, j.generation, j.real
        try:
            if real:
                response = await self.call(node, "DELETE", j.path+"/"+real, timeout=3)
                if response.is_success and j.generation == generation and self.jobs.get(j.id) is j:
                    state = response.json()
                    result = state.get("result") or {}
                    if (state.get("job_id") == real and state.get("status") in TERMINAL
                            and (not result or result.get("dataset_id") == j.pin["dataset_id"])):
                        self.remember(j, state)
                        return j.snapshot()
        except (*NETWORK, ValueError):
            pass
        finally:
            self.abandon(j)
        return j.snapshot(status="cancelled",compute_finished=True)

    async def server_read(self, operation):
        """Retry only pre-submission reads. Stop an in-flight read on a confirmed switch."""
        retry_until = None
        while self.active == "server":
            request = asyncio.create_task(operation())
            try:
                while not request.done():
                    await asyncio.wait((request,), timeout=.5)
                    if self.active != "server":
                        raise httpx.ConnectError("Server is no longer the selected node")
                return request.result()
            except NETWORK:
                if retry_until is None:
                    retry_until = monotonic() + NODE_FAILOVER_SECONDS + 2 * PROBE_INTERVAL
                if self.active != "server" or monotonic() >= retry_until:
                    raise
            finally:
                if not request.done():
                    request.cancel()
                await asyncio.gather(request, return_exceptions=True)
            await asyncio.sleep(1)
        raise httpx.ConnectError("Server is no longer the selected node")

    async def create(self,path,body):
        owner=body.get("client_instance_id")
        seq=body.get("client_request_sequence")
        if owner and seq is not None:
            previous=self.sequences.get(owner,(-1,0))[0]
            if seq<previous: raise HTTPException(409,"旧规划请求已取消")
            for j in self.jobs.values():
                if j.body.get("client_instance_id")==owner and j.body.get("client_request_sequence")==seq:
                    if j.cancelled: raise HTTPException(409,"旧规划请求已取消")
                    return j.snapshot()
                if (j.body.get("client_instance_id")==owner and (j.body.get("client_request_sequence") or 0)<seq
                        and not j.cancelled and (j.last.get("status") not in TERMINAL or not j.last.get("compute_finished"))):
                    self.abandon(j)
                    if j.node=="local" and j.real:
                        self.spawn(self.cancel_page("local",owner,seq-1))
            self.sequences[owner]=(seq,monotonic())
        node=self.active
        if not body.get("departure_at") and body.get("mode","specified_time")=="specified_time":
            body["departure_at"]=datetime.now(timezone.utc).isoformat()
        known=self.lookup(body["dataset_id"]) if body.get("dataset_id") else None
        async def prepare(target):
            pin = (await self.equivalent(target,known[1]) if known and known[0]!=target
                   else await self.pin(target,body))
            if body.get("map_revision"):
                await self.weather_views.match_plan(target,pin,body["map_revision"])
            return pin
        try:
            pinned = await self.server_read(lambda: prepare("server")) if node=="server" else await prepare(node)
        except NETWORK:
            if node!="server" or self.active!="local" or not self.local_ready: raise
            # No planning POST was sent. Preserve an explicitly selected cycle or
            # fingerprint; an unresolved remote valid-time label alone is ambiguous.
            if not known and not body.get("cycle"):
                raise HTTPException(409,"原预报批次尚未确认，请选择本机已有预报")
            pinned=await prepare("local")
            node="local"
        if owner and seq is not None and self.sequences.get(owner,(-1,0))[0]!=seq:
            raise HTTPException(409,"请求已由新规划替代")
        if owner and seq is not None:
            for previous_job in self.jobs.values():
                if previous_job.body.get("client_instance_id")==owner and previous_job.body.get("client_request_sequence")==seq:
                    if previous_job.cancelled: raise HTTPException(409,"规划已取消")
                    return previous_job.snapshot()
        job=Job(path,body,node,pinned)
        self.jobs[job.id]=job
        self.spawn(self.launch(job))
        state = job.snapshot(status="queued")
        if (body.get('mode') == 'specified_time' and body.get('optimize_during_display')
                and pinned.get('source') == 'wrf' and body.get('departure_at')):
            # Only an immutable frame hint. No route may be shown before validation.
            state['first_frame_hint'] = {'dataset_id': pinned['dataset_id'], 'departure_at': body['departure_at']}
        return state

    async def launch(self,j):
        generation=j.generation
        node=j.node
        try:
            r=await self.call(node,"POST",j.path,json={**j.body,"cycle":j.pin["cycle"],"dataset_id":j.pin["dataset_id"]})
            if r.is_error:
                raise HTTPException(r.status_code,r.json().get("detail","规划请求失败"))
            state=r.json()
            if j.cancelled or j.generation!=generation:
                await self.call(node,"DELETE",j.path+"/"+state["job_id"],timeout=3)
                return
            j.real=state["job_id"]
            self.remember(j,state)
        except NETWORK:
            if generation==j.generation: j.lost_at=j.lost_at or monotonic()
        except (HTTPException,ValueError,KeyError) as exc:
            if generation==j.generation: j.error=str(exc)

    def remember(self,j,state):
        j.last_contact=monotonic()
        j.lost_at=None
        for key in VERSIONS:
            state[key]=state.get(key,0)+j.generation*1_000_000
        state["job_id"]=j.id
        state["execution_node"]=j.node
        state["fallback_count"]=j.generation
        if state.get("result_expired") or (state.get("workflow") or {}).get("stage")=="forecast_changed":
            j.last.pop("result",None)
        # Conditional polls omit unchanged fields. Keep verified results for disconnection.
        j.last={**j.last,**{k:v for k,v in state.items() if v is not None or k not in ("result","workflow")}}
        return state

    async def poll(self,j,params,owner=None):
        j.last_seen=monotonic()
        if j.cancelled: return j.snapshot(status="cancelled",compute_finished=True)
        if j.error: return j.snapshot(status="failed",message=j.error,compute_finished=True)
        if j.last.get("status") in TERMINAL and j.last.get("compute_finished"):
            state = j.snapshot()
            for revision, field in (('revision', 'result'), ('progress_revision', 'search_progress'),
                                    ('workflow_revision', 'workflow')):
                if revision in state and params.get('since_' + revision) == str(state[revision]):
                    state[field] = None
                    if field == 'result':
                        state.pop('display_updates', None)
            return state
        if monotonic()-j.created>=7200:
            self.abandon(j)
            return j.snapshot(status="timed_out",compute_finished=True,message="规划达到总时限")
        async with j.lock:
            generation=j.generation
            if (not j.real and j.lost_at and j.node=="server" and self.healthy and
                    not j.retried_ack and j.body.get("client_instance_id") and j.body.get("client_request_sequence") is not None):
                # An acknowledged or pending POST with this owner/sequence is
                # idempotent at the original node even if the HTTP reply was lost.
                j.retried_ack=True
                self.spawn(self.launch(j))
            if j.real:
                try:
                    query={k:max(-1,int(v)-generation*1_000_000) for k,v in params.items() if k in
                           ("since_revision","since_progress_revision","since_workflow_revision")}
                    query={k:v for k,v in query.items() if v>=0}
                    # Only forward what this reader supplied, never the owner from the stored POST.
                    r=await self.call(j.node,"GET",j.path+"/"+j.real,params=query,timeout=5,
                                      headers={POLL_OWNER_HEADER:owner} if owner else {})
                    if r.is_success:
                        if j.cancelled: return j.snapshot(status="cancelled",compute_finished=True)
                        j.lost_at=None
                        return self.remember(j,r.json())
                    if r.status_code not in (404,502,503,504): return public_response(r)
                except NETWORK: pass
                if j.lost_at is None:
                    j.lost_at = (max(j.last_contact or j.created,self.off_since) if j.node=="server" and not self.healthy
                                 else monotonic())
            if j.node=="server" and (not self.healthy or (j.lost_at is not None)):
                if j.lost_at is None:
                    j.lost_at = max(j.last_contact or j.created,self.off_since)
                if monotonic()-j.lost_at>=JOB_RECONNECT_SECONDS:
                    if j.last.get("has_result") or j.last.get("feasible"):
                        j.last.update(status="completed",compute_finished=True,message="服务器连接中断，保留已验收路线")
                    elif self.local_ready:
                        try:
                            copy=await self.equivalent("local",j.pin)
                            if j.cancelled: return j.snapshot(status="cancelled",compute_finished=True)
                            self.abandon(j)
                            j.cancelled=False
                            j.node,j.real,j.pin,j.generation="local","",copy,1
                            j.last={}
                            j.lost_at=None
                            self.spawn(self.launch(j))
                            log.info("Planning job %s resumed locally after server disconnection",j.id)
                        except NETWORK:
                            return j.snapshot(server_reconnecting=True,message="正在等待可用的本机备用节点")
                        except HTTPException as exc:
                            j.error="本机无法使用原预报重新规划："+str(exc)
                if j.node=="server" and not j.error and j.last.get("status") not in TERMINAL:
                    return j.snapshot(server_reconnecting=True,message="正在重连服务器上的原规划任务")
            elif j.node=="local" and j.lost_at and monotonic()-j.lost_at>=15:
                j.error="本机任务已失联，请检查本机后端"
        return j.snapshot()

    async def decide_future_search(self, job, body, owner):
        client, sequence = job.body.get('client_instance_id'), job.body.get('client_request_sequence')
        if not client or sequence is None or owner != f'{client}:{sequence}':
            raise HTTPException(403, '请在创建该规划的页面确认')
        async with job.lock:
            if (job.cancelled or self.jobs.get(job.id) is not job
                    or self.sequences.get(client, (-1, 0))[0] != sequence):
                raise HTTPException(409, '该规划已失效，请重新规划')
            if not job.real:
                raise HTTPException(503, '规划正在连接后端，请稍后重试')
            response = await self.call(job.node, 'POST', job.path+'/'+job.real+'/future-decision',
                                       json=body, headers={POLL_OWNER_HEADER:owner}, timeout=6)
            if not response.is_success:
                return public_response(response)
            if job.cancelled or self.jobs.get(job.id) is not job:
                return JSONResponse(job.snapshot(status='cancelled', compute_finished=True), status_code=409)
            return JSONResponse(self.remember(job, response.json()), status_code=202)

    async def history_request(self,request,path,body):
        async with self.history_lock:
            if (STATE/"freeze-history").exists():
                raise HTTPException(503,"正在切换航线存储，请稍后重试")
            if path=="/api/routes" and request.method=="POST":
                try: key=str(UUID(request.headers["idempotency-key"])) if "idempotency-key" in request.headers else str(uuid4())
                except ValueError: raise HTTPException(422,"保存编号无效")
                saved=await self.internal("local","PUT","save/"+key,json=body)
                pending=await self.internal("local","GET","pending")
                if key in pending and self.active=="server":
                    try: await self.flush_one(key)
                    except (*NETWORK, HTTPException, ValueError) as exc: self.sync_error=str(exc)[:180]
                pending=await self.internal("local","GET","pending")
                self.pending=len(pending)
                return JSONResponse({**saved,"sync_status":"pending" if key in pending else "synced"},status_code=201)
            if self.active!="server":
                raise HTTPException(409,"本机接管期间可新增和导出航线，改名和删除将在 VPN 恢复后开放")
            # A remote edit must not race the upload of the same offline route.
            await self.sync_history()
            result=await self.call("server",request.method,path,json=body)
            if result.is_success:
                self.last_mirror=None
                await self.sync_history()
            return public_response(result)


def public_response(r):
    headers={k:v for k,v in r.headers.items() if k in ("content-type","content-disposition","cache-control","etag","last-modified","retry-after","vary")}
    return Response(r.content,status_code=r.status_code,headers=headers)


def equivalent_response(r, physical, original, if_none_match=""):
    """Expose the original verified dataset identity to existing replay consumers."""
    if r.is_error or physical==original: return public_response(r)
    a,b=physical.encode("ascii"),original.encode("ascii")
    data=r.content
    mime=r.headers.get("content-type","")
    if data.startswith(b"WFRM001\0"):
        length=struct.unpack_from("<I",data,8)[0]
        header=data[12:12+length].replace(b'"'+a+b'"',b'"'+b+b'"')
        start=(12+length+7)//8*8
        prefix=data[:8]+struct.pack("<I",len(header))+header
        data=prefix+b"\0"*(-len(prefix)%8)+data[start:]
    elif "json" in mime:
        data=data.replace(b'"'+a+b'"',b'"'+b+b'"')
    headers={k:v for k,v in r.headers.items() if k in ("content-type","cache-control","vary","x-wind-frame-codec")}
    compressed=r.headers.get("content-encoding")=="gzip"
    if "etag" in r.headers:
        tag='"'+hashlib.sha256(data).hexdigest()+('-gzip' if compressed else '')+'"'
        headers["etag"]=tag
        if tag in [part.strip() for part in if_none_match.split(",")]:
            return Response(status_code=304, headers=headers)
    if compressed:
        data=gzip.compress(data,compresslevel=4,mtime=0)
        headers["content-encoding"]="gzip"
    return Response(data,status_code=r.status_code,headers=headers)


@asynccontextmanager
async def lifespan(app):
    g=Gateway()
    app.state.gateway=g
    tasks=[asyncio.create_task(g.watch()),asyncio.create_task(g.maintenance())]
    if os.getenv("PLATFORM_MANAGE_SSH")=="1":
        from .tunnel import supervise
        tasks.append(asyncio.create_task(supervise(STATE)))
    try: yield
    finally:
        active=tasks+list(g.work)
        for task in active: task.cancel()
        await asyncio.gather(*active,return_exceptions=True)
        await g.http.aclose()
        await g.weather_views.http.aclose()
        await g.probes.aclose()
        g.registry.close()


app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
app.include_router(downscale_router(STATE))


@app.get("/api/platform/status")
async def platform_status(request:Request):
    return request.app.state.gateway.status()


@app.api_route("/api/{tail:path}",methods=["GET","POST","PUT","DELETE","HEAD","PATCH"])
async def proxy(tail:str,request:Request):
    if any(p in (".","..") for p in tail.split("/")) or "\\" in tail: raise HTTPException(400,"无效路径")
    path="/api/"+tail
    g=request.app.state.gateway
    method=request.method
    params=request.query_params
    raw=await request.body()
    try:
        body=json.loads(raw) if raw and "application/json" in request.headers.get("content-type","") else None
        if g.weather_views.handles(path,method,params):
            return await g.weather_views.serve(request,path,body,equivalent_response,public_response)
        match=JOB.fullmatch(path)
        if match:
            base,identifier,action=match.groups()
            if not identifier and method=="POST" and isinstance(body,dict) and body.get("planner_type")!="wrf_v3":
                return JSONResponse(await g.create(base,body),status_code=202)
            if action=='future-decision' and method=='POST':
                job = g.jobs.get(identifier)
                if job is None or job.path != base or base != '/api/route/recommendation/jobs':
                    raise HTTPException(404, '推荐任务不存在或已过期')
                return await g.decide_future_search(job, body, request.headers.get(POLL_OWNER_HEADER))
            if identifier in g.jobs:
                j=g.jobs[identifier]
                if base!=j.path: raise HTTPException(404,"任务不存在")
                if method=="GET" and not action:
                    state = await g.poll(j,params,request.headers.get(POLL_OWNER_HEADER))
                    if isinstance(state, Response): return state
                    # Encoding a long profile must not stall the gateway's heartbeat loop.
                    return await asyncio.to_thread(job_response, request, state)
                if method=="DELETE":
                    return await g.cancel_job(j)
                if action=="finish" and method=="POST":
                    if j.real and (j.node=="local" or g.healthy):
                        upstream = await g.call(j.node,"POST",base+"/"+j.real+"/finish")
                        if not upstream.is_success: return public_response(upstream)
                        state = g.remember(j,upstream.json())
                    else:
                        state = j.snapshot()
                    # The drawing client already holds the final geometry and
                    # polls for terminal state independently of this notification.
                    if params.get('view') == 'ack':
                        return {'job_id':j.id, 'status':state['status'], 'revision':state.get('revision', 0)}
                    return await asyncio.to_thread(job_response, request, state)
        if tail.startswith("route/planning-clients/") and method=="DELETE":
            client=tail.split("/")[-1]
            through=int(params.get("through",g.sequences.get(client,(-1,0))[0]))
            # A request still pinning its dataset must also see this cancellation.
            g.sequences[client]=(max(through+1,g.sequences.get(client,(-1,0))[0]),monotonic())
            for job in list(g.jobs.values()):
                if job.body.get("client_instance_id")==client and (job.body.get("client_request_sequence") or 0)<=through:
                    g.abandon(job)
                    if params.get("forget")=="true":
                        job.last.clear()
                        g.jobs.pop(job.id,None)
            replies=await asyncio.gather(*(g.call(n,"DELETE",path,params=params,timeout=2) for n in
                 (("local","server") if g.healthy else ("local",))),return_exceptions=True)
            if not g.healthy or any(isinstance(x,Exception) for x in replies):
                g.cancel_queue[client]=max(through,g.cancel_queue.get(client,-1))
            return dict(compute_finished=all(x.json().get("compute_finished",False) for x in replies if isinstance(x,httpx.Response) and x.is_success))
        if (method=="POST" and tail=="routes" or method in ("PUT","DELETE") and tail.startswith(("routes/","exported-routes/"))):
            return await g.history_request(request,path,body)
        node=g.active
        if path=="/api/times" and method=="GET" and params.get("auto_download")=="false" and params.get("refresh","false")=="false" and node=="server":
            # Planning checks the forecast version before submitting a job.
            async def read_times(target):
                return await g.call(target,"GET",path,params=list(params.multi_items()),timeout=5)
            try:
                result=await g.server_read(lambda: read_times("server"))
            except NETWORK:
                if g.active!="local" or not g.local_ready: raise
                result=await read_times("local")
            return public_response(result)
        query=list(params.multi_items())
        payload=body if isinstance(body,dict) else {}
        dataset=payload.get("dataset_id") or params.get("dataset_id")
        replacement=None
        pinned=g.lookup(dataset) if dataset else None
        if pinned:
            owner,pin=pinned
            if owner=="local" or g.healthy: node=owner
            else:
                pin=await g.equivalent("local",pin)
                node="local"
                replacement=pin["dataset_id"]
                if "dataset_id" in payload: payload["dataset_id"]=pin["dataset_id"]
                query=[(k,pin["dataset_id"] if k=="dataset_id" else v) for k,v in query]
        # History reads are served by the durable local mirror, including unsent saves.
        if method=="GET" and (tail=="routes" or tail.startswith(("routes/","exported-"))):
            node="local"
        if method=="POST" and tail.endswith(("/flight-profile","/departure-windows")) and not dataset:
            settings=dict(payload)
            if tail.startswith("routes/"):
                record=(await g.call("local","GET","/api/routes/"+quote(tail.split("/")[1],safe="")))
                if record.is_error: return public_response(record)
                row=record.json()
                settings={"level":row["level"],"source":row["source"],**settings}
                if tail.split("/")[1] in await g.internal("local","GET","pending"): node="local"
            if settings.get("level"):
                pin=await g.pin(node,settings)
                if settings.get("map_revision"):
                    await g.weather_views.match_plan(node,pin,settings["map_revision"])
                payload["dataset_id"]=pin["dataset_id"]
        headers={k:request.headers[k] for k in ("accept","content-type","if-none-match","range") if k in request.headers}
        if method=="GET" and match and match.group(2) and not match.group(3) and POLL_OWNER_HEADER in request.headers:
            headers[POLL_OWNER_HEADER]=request.headers[POLL_OWNER_HEADER]
        url_path="/api/"+quote(tail,safe="/")
        if method=="GET" and not replacement:
            headers["accept-encoding"]=request.headers.get("accept-encoding","identity")
            req=g.http.build_request(method,g.urls[node]+url_path,params=query,headers=headers)
            r=await g.http.send(req,stream=True)
            allowed=("content-type","content-disposition","cache-control","content-encoding","content-length","etag","vary","x-wind-frame-codec")
            return StreamingResponse(r.aiter_raw(),status_code=r.status_code,
                headers={k:v for k,v in r.headers.items() if k in allowed},background=BackgroundTask(r.aclose))
        if replacement: headers.pop("if-none-match",None)
        result=await g.call(node,method,url_path,params=query,headers=headers,
                            **({"json":payload} if isinstance(body,dict) else {"content":raw}))
        return equivalent_response(result,replacement,dataset) if replacement else public_response(result)
    except NETWORK as exc:
        raise HTTPException(503,"后端连接暂不可用，正在检查本机接管状态") from exc


@app.websocket("/api/route/{kind}/jobs/{identifier}/owner")
async def owner_ws(ws:WebSocket,kind:str,identifier:str):
    g=ws.app.state.gateway
    j=g.jobs.get(identifier)
    if not j or j.cancelled or j.path!="/api/route/"+kind+"/jobs":
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        hello=await asyncio.wait_for(ws.receive_text(),10)
        if json.loads(hello).get("client_instance_id")!=j.body.get("client_instance_id"): return
        while not j.real and not j.error and not j.cancelled:
            await asyncio.sleep(.2)
        if not j.real or j.cancelled: return
        uri=g.urls[j.node].replace("http://","ws://")+j.path+"/"+j.real+"/owner"
        async with websockets.connect(uri,open_timeout=3,close_timeout=1) as upstream:
            await upstream.send(hello)
            async for message in upstream:
                await ws.send_text(message)
                await upstream.send(await asyncio.wait_for(ws.receive_text(),12))
    except (OSError,ValueError,RuntimeError,TimeoutError,WebSocketDisconnect,websockets.WebSocketException):
        pass
    finally:
        with suppress(Exception): await ws.close()

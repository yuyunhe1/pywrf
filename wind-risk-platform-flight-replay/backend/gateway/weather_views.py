"""Route map reads independently of planning, preserving forecast identities."""
import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
from time import monotonic

import httpx
import anyio
from fastapi import HTTPException
from starlette.responses import StreamingResponse


FRAME_PATHS = {"/api/wind/frame", "/api/wind/frames", "/api/flight-replay/wind"}
SNAPSHOT_PATHS = {"/api/wind", "/api/heatmap", "/api/point", "/api/route/analyze"}
RETRY_STATUSES = {400, 404, 409, 502, 503, 504}
HEADERS = {"content-type","content-disposition","content-encoding","content-length","cache-control",
           "etag","vary","last-modified","retry-after","x-wind-frame-codec"}


async def close_upstream(result):
    with anyio.CancelScope(shield=True):
        await result.aclose()


async def read_and_release(result):
    try:
        await result.aread()
    finally:
        await close_upstream(result)


class WeatherStream(StreamingResponse):
    def __init__(self, result, node):
        self.upstream=result
        headers={k:v for k,v in result.headers.items() if k in HEADERS}
        headers["x-weather-node"]=node
        super().__init__(result.aiter_raw(),status_code=result.status_code,headers=headers)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope,receive,send)
        finally:
            # A disconnect can happen on response.start, before the body
            # iterator runs, or during send(), before a background task runs.
            await close_upstream(self.upstream)


class WeatherViews:
    def __init__(self, gateway):
        self.gateway = gateway
        self.http = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(65,connect=2,pool=5),
                                      limits=httpx.Limits(max_connections=48,max_keepalive_connections=16))
        self.revisions = OrderedDict()
        self.aliases = OrderedDict()
        self.snapshot_aliases = OrderedDict()
        self.pending = {}
        self.misses = OrderedDict()

    @staticmethod
    def handles(path, method, params):
        if method == "POST":
            return path in ("/api/route/analyze","/api/route/v3/snapshot")
        return method == "GET" and (path.startswith("/api/map-tiles/") or path in FRAME_PATHS | SNAPSHOT_PATHS
                                     or path == "/api/times" and params.get("purpose") != "planning")

    @staticmethod
    def retain(cache, key, value):
        cache[key] = value
        cache.move_to_end(key)
        if len(cache) > 256:
            cache.popitem(last=False)

    def note_catalog(self, node, source, catalog):
        revision = catalog.get("forecast_revision")
        if revision:
            self.retain(self.revisions,(source,revision),node)

    async def catalog(self, node, source, params=None):
        query = dict(params or {}, source=source)
        if node == "local":
            query["auto_download"] = "false"
        result = await self.http.get(self.gateway.urls[node]+"/api/times",params=query,timeout=8)
        if result.is_success:
            self.note_catalog(node,source,result.json())
        return result

    async def display_catalog(self, source, params, public_response):
        chosen=None
        selected="local"
        for node in ("local","server"):
            if node=="server" and chosen is not None and not self.gateway.healthy:
                break
            try:
                result=await self.catalog(node,source,params)
            except httpx.PoolTimeout:
                raise
            except httpx.TransportError:
                if chosen is None and node=="server": raise
                continue
            if chosen is None:
                chosen,selected=result,node
            if result.is_success:
                times=result.json().get("valid_times") or []
                if times:
                    # Keep locally available history if the peer is offline.
                    # A stale-only mirror need not hide a current remote forecast.
                    latest=times[-1].get("valid_time","")
                    now=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                    if node=="local" or latest>=now or not chosen.is_success or not chosen.json().get("valid_times"):
                        chosen,selected=result,node
                    if latest>=now:
                        break
            elif result.status_code==422:
                break
        response=public_response(chosen)
        response.headers["x-weather-node"]=selected
        return response

    async def match_plan(self, node, pin, revision):
        """The catalogue revision is node-local; the pinned batch fingerprint is portable."""
        source = pin["source"]
        owner = self.revisions.get((source,revision))
        if owner is None:
            # A browser may retain its catalogue across a gateway restart.
            for candidate in ("local","server"):
                if candidate=="server" and not self.gateway.healthy:
                    continue
                try:
                    result = await self.catalog(candidate,source,{"auto_download":"false"})
                except httpx.TransportError:
                    continue
                if result.is_success and result.json().get("forecast_revision")==revision:
                    owner=candidate
                    break
        if owner is None:
            raise HTTPException(409,"地图预报版本已变化，请刷新风场时刻后重新规划")
        if owner != node:
            other = await self.gateway.pin(owner,{k:pin[k] for k in ("source","cycle","level")})
            if other["fingerprint"]!=pin["fingerprint"]:
                raise HTTPException(409,"地图与计算节点所选批次的风场文件不同，请刷新或选择已同步的批次")
            for n,identity in ((owner,other),(node,pin)):
                key=(n,pin["fingerprint"])
                self.retain(self.aliases,key,identity["dataset_id"])
                self.misses.pop(key,None)
        # Verify the display revision after pinning so replacing an input file
        # between rendering and planning cannot silently change the forecast.
        result = await self.catalog(owner,source,{"auto_download":"false", "purpose":"planning"})
        if not result.is_success or result.json().get("forecast_revision")!=revision:
            raise HTTPException(409,"地图预报版本已更新，请刷新风场时刻后重新规划")

    async def peer_dataset(self, node, pin):
        key = (node,pin["fingerprint"])
        if key in self.aliases:
            return self.aliases[key]
        if self.misses.get(key,0) > monotonic():
            return None
        async def resolve():
            try:
                equivalent = await self.gateway.equivalent(node,pin)
                self.retain(self.aliases,key,equivalent["dataset_id"])
                return equivalent["dataset_id"]
            except HTTPException as exc:
                if exc.status_code!=409:
                    raise
                # Coalesce speculative frame loads; retry when a new mirror arrives.
                self.retain(self.misses,key,monotonic()+10)
                return None
            finally:
                self.pending.pop(key,None)
        if key not in self.pending:
            self.pending[key] = self.gateway.spawn(resolve())
        return await asyncio.shield(self.pending[key])

    async def fetch(self, node, request, path, query, body, alias=None):
        headers = {k:request.headers[k] for k in ("accept","if-none-match","accept-encoding","range") if k in request.headers}
        headers.setdefault("accept-encoding","identity")
        if alias:
            key,original,physical=alias
            query=[(k,physical if k==key else v) for k,v in query]
            if key=="revision" and body and body.get("map_revision"):
                body={**body,"map_revision":physical}
            headers.pop("if-none-match",None)
        upstream=self.http.build_request(request.method,self.gateway.urls[node]+path,params=query,headers=headers,
                                         **({"json":body} if body is not None else {}))
        return await self.http.send(upstream,stream=True)

    async def replay_targets(self, dataset):
        known=self.gateway.lookup(dataset)
        if known is None and not dataset.startswith("v3_"):
            for node in ("local","server"):
                try:
                    known=node,await self.gateway.pin(node,{"dataset_id":dataset})
                    break
                except (HTTPException,httpx.TransportError):
                    continue
        for node in ("local","server"):
            if not known or known[0]==node:
                # Existing local or legacy frozen snapshots have their original ID.
                yield node,None
                continue
            try:
                physical=await self.peer_dataset(node,known[1])
            except httpx.TransportError:
                continue
            if physical:
                yield node,("dataset_id",dataset,physical) if physical!=dataset else None

    async def alternate_revision(self, owner, peer, source, cycle, level, revision):
        """Prove one selected run's bytes before translating two machine-local catalogue IDs."""
        key=(owner,peer,source,cycle,level,revision)
        if key in self.snapshot_aliases:
            return self.snapshot_aliases[key]
        if not cycle or self.misses.get(key,0)>monotonic():
            return None
        async def resolve():
            try:
                before=await self.catalog(peer,source,{"auto_download":"false"})
                if not before.is_success: return None
                listing=before.json()
                if cycle not in listing.get("cycles",[]):
                    self.retain(self.misses,key,monotonic()+10)
                    return None
                expected=listing.get("forecast_revision")
                settings={"source":source,"cycle":cycle,"level":level}
                origin_pin,peer_pin=await asyncio.gather(self.gateway.pin(owner,settings),self.gateway.pin(peer,settings))
                # Unlike replay, a selection by cycle/minute reads the peer's
                # current files. A previously pinned but superseded copy cannot
                # establish equivalence for this operation.
                if not expected or origin_pin["fingerprint"]!=peer_pin["fingerprint"]:
                    self.retain(self.misses,key,monotonic()+10)
                    return None
                local,remote=await asyncio.gather(
                    self.catalog(owner,source,{"auto_download":"false"}),
                    self.catalog(peer,source,{"auto_download":"false"}))
                if (local.is_success and remote.is_success and local.json().get("forecast_revision")==revision
                        and remote.json().get("forecast_revision")==expected):
                    self.retain(self.snapshot_aliases,key,expected)
                    return expected
            except (HTTPException,httpx.TransportError):
                pass
            finally:
                self.pending.pop(key,None)
            self.retain(self.misses,key,monotonic()+10)
            return None
        if key not in self.pending:
            self.pending[key]=self.gateway.spawn(resolve())
        return await asyncio.shield(self.pending[key])

    async def snapshot_targets(self, source, revision, params):
        owner=self.revisions.get((source,revision))
        for node in ("local","server"):
            if node=="server" and not self.gateway.healthy and owner!="server":
                continue
            if not owner or node==owner or not revision:
                yield node,None
                continue
            other=await self.alternate_revision(owner,node,source,params.get("cycle"),params.get("level","100m AGL"),revision)
            if other:
                yield node,("revision",revision,other) if other!=revision else None

    async def serve(self, request, path, body, equivalent_response, public_response):
        # The outer proxy consumed the request body. Listen for cancellation
        # until upstream headers arrive; StreamingResponse owns disconnects after that.
        async def disconnected():
            while (await request.receive())["type"] != "http.disconnect":
                pass
        read=asyncio.create_task(self.read(request,path,body,equivalent_response,public_response))
        closed=asyncio.create_task(disconnected())
        try:
            try:
                await asyncio.wait((read,closed),return_when=asyncio.FIRST_COMPLETED)
                if not read.done():
                    raise HTTPException(499,"风场请求已取消")
            finally:
                for task in (read,closed):
                    if not task.done(): task.cancel()
                await asyncio.gather(read,closed,return_exceptions=True)
            return read.result()
        except httpx.TransportError as exc:
            raise HTTPException(503,"风场数据连接暂不可用，请稍后重试") from exc
        except BaseException:
            # The child may already own headers when the request task itself is
            # cancelled. Until the response is returned ASGI cannot close it.
            if read.done() and not read.cancelled() and read.exception() is None:
                response=read.result()
                if isinstance(response,WeatherStream):
                    await close_upstream(response.upstream)
            raise

    async def read(self, request, path, body, equivalent_response, public_response):
        params=request.query_params
        query=list(params.multi_items())
        source=params.get("source") or (body or {}).get("source") or "gfs"
        if path=="/api/times":
            return await self.display_catalog(source,params,public_response)
        if path.startswith("/api/map-tiles/"):
            # A failed upstream tile should never fan out into the server's worker pool.
            return WeatherStream(await self.fetch("local",request,path,query,body),"local")
        dataset=params.get("dataset_id")
        revision=params.get("revision") or (body or {}).get("map_revision")
        targets=(self.replay_targets(dataset) if dataset else self.snapshot_targets(source,revision,body or params))
        error=None
        async for node,alias in targets:
            try:
                if revision and path!="/api/wind/frame":
                    catalog=await self.catalog(node,source,{"auto_download":"false"})
                    if not catalog.is_success or catalog.json().get("forecast_revision")!=(alias[2] if alias else revision):
                        error=HTTPException(409,"预报版本已更新，请刷新风场时刻")
                        continue
                result=await self.fetch(node,request,path,query,body,alias)
                if result.status_code==409 and dataset and not dataset.startswith("v3_"):
                    known=self.gateway.lookup(dataset)
                    if known:
                        # The in-process dataset cache is bounded. Reopen the
                        # same forecast on this node before forwarding a frame
                        # just because several rapid level changes evicted it.
                        await read_and_release(result)
                        key=(node,known[1]["fingerprint"])
                        self.aliases.pop(key,None)
                        physical=await self.peer_dataset(node,known[1])
                        if physical:
                            alias=("dataset_id",dataset,physical) if physical!=dataset else None
                            result=await self.fetch(node,request,path,query,body,alias)
            except httpx.PoolTimeout:
                raise
            except httpx.TransportError as exc:
                error=error or exc
                continue
            if result.status_code in RETRY_STATUSES:
                await read_and_release(result)
                if error is None or not isinstance(error,httpx.Response): error=result
                if dataset and alias and result.status_code==409:
                    known=self.gateway.lookup(dataset)
                    if known: self.aliases.pop((node,known[1]["fingerprint"]),None)
                elif revision and result.status_code==409:
                    self.snapshot_aliases.pop((self.revisions.get((source,revision)),node,source,
                        (body or params).get("cycle"),(body or params).get("level","100m AGL"),revision),None)
                continue
            if alias and result.is_success:
                await read_and_release(result)
                response=equivalent_response(result,alias[2],alias[1],request.headers.get("if-none-match",""))
                response.headers["x-weather-node"]=node
                return response
            return WeatherStream(result,node)
        if isinstance(error,httpx.Response): return public_response(error)
        if error is not None: raise error
        raise HTTPException(409,"本机没有匹配的风场快照，请刷新风场时刻")

import asyncio
import gzip
import json
import struct
from unittest.mock import AsyncMock

import httpx
import numpy as np
import pytest
from fastapi import HTTPException
from starlette.requests import ClientDisconnect

from app.wind_frames import packet
from gateway import service
from gateway.weather_views import WeatherStream
from test_platform_gateway import gateway


def raw_response(body, status=200, **headers):
    return httpx.Response(status,stream=httpx.ByteStream(body),headers=headers)


class TrackingStream(httpx.AsyncByteStream):
    def __init__(self):
        self.closed=0

    async def __aiter__(self):
        yield b"first"
        yield b"second"

    async def aclose(self):
        await asyncio.sleep(0)
        self.closed+=1


@pytest.mark.parametrize("failure_at", ["http.response.start","http.response.body"])
@pytest.mark.parametrize("cancel", [True,False])
def test_disconnected_map_transfer_releases_upstream_even_before_body(failure_at,cancel):
    async def run():
        upstream=TrackingStream()
        response=WeatherStream(httpx.Response(200,stream=upstream),"local")
        reached=asyncio.Event()
        async def send(msg):
            if msg["type"]==failure_at:
                reached.set()
                if cancel: await asyncio.Event().wait()
                raise OSError("downstream closed")
        task=asyncio.create_task(response({"type":"http","asgi":{"spec_version":"2.4"}},None,send))
        await asyncio.wait_for(reached.wait(),2)
        if cancel: task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else ClientDisconnect): await task
        assert upstream.closed==1
    asyncio.run(run())


def test_cancel_after_upstream_headers_before_asgi_handoff_releases_stream(gateway):
    async def run():
        cleanup=asyncio.Event()
        upstream=TrackingStream()
        gateway.weather_views.read=AsyncMock(return_value=WeatherStream(httpx.Response(200,stream=upstream),"local"))
        class Request:
            async def receive(self):
                try: await asyncio.Event().wait()
                finally:
                    cleanup.set()
                    await asyncio.Event().wait()
        task=asyncio.create_task(gateway.weather_views.serve(Request(),"/api/wind/frame",None,None,None))
        await asyncio.wait_for(cleanup.wait(),2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert upstream.closed==1
    asyncio.run(run())


def test_cancel_during_expired_dataset_error_body_releases_upstream(gateway):
    async def run():
        reached=asyncio.Event()
        class IncompleteErrorBody(TrackingStream):
            async def __aiter__(self):
                reached.set()
                yield b"expired"
                await asyncio.Event().wait()
        stream=IncompleteErrorBody()
        gateway.lookup=lambda _:("local",{"dataset_id":"id","fingerprint":"known"})
        gateway.weather_views.fetch=AsyncMock(return_value=httpx.Response(409,stream=stream))
        class Request:
            query_params=httpx.QueryParams(dataset_id="id",at="now")
        task=asyncio.create_task(gateway.weather_views.read(Request(),"/api/wind/frame",None,None,None))
        await asyncio.wait_for(reached.wait(),2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert stream.closed==1
    asyncio.run(run())


async def request_map(g, handler, method, path, **kw):
    g.urls={"local":"http://local","server":"http://server"}
    service.app.state.gateway=g
    await g.weather_views.http.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as g.weather_views.http:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service.app),base_url="http://gateway") as c:
            return await c.request(method,path,**kw)


def catalog(revision, year="2099"):
    return {"forecast_revision":revision,"valid_times":[{"valid_time":year+"-01-01 00:00 UTC"}]}


def test_map_and_planning_catalogues_are_independent(gateway):
    g=gateway
    g.healthy=True; g.active="server"
    async def get(req):
        assert str(req.url.host)=="local" and req.url.params.get("auto_download")=="false"
        return httpx.Response(200,json=catalog("local-revision"))
    r=asyncio.run(request_map(g,get,"GET","/api/times?source=wrf"))
    assert r.headers["x-weather-node"]=="local" and r.json()["forecast_revision"]=="local-revision"
    assert g.weather_views.revisions[("wrf","local-revision")]=="local"
    g.call=AsyncMock(return_value=httpx.Response(200,json=catalog("server-revision")))
    r=asyncio.run(request_map(g,get,"GET","/api/times?source=wrf&auto_download=false&purpose=planning"))
    assert r.json()["forecast_revision"]=="server-revision"
    assert g.call.call_args.args[0]=="server"


def test_stale_local_catalog_uses_fresh_server_revision_and_routes_frame_to_its_owner(gateway):
    g=gateway;g.healthy=True
    hosts=[]
    async def get(req):
        node=req.url.host;hosts.append(node)
        if req.url.path.endswith("times"):
            return httpx.Response(200,json=catalog(node,"2025" if node=="local" else "2099"))
        assert req.url.params["revision"]=="server"
        return raw_response(b"frame",**{"content-type":"application/vnd.wind-frame.v1"})
    r=asyncio.run(request_map(g,get,"GET","/api/times?source=gfs"))
    assert r.json()["forecast_revision"]=="server"
    r=asyncio.run(request_map(g,get,"GET","/api/wind/frame?source=gfs&revision=server&cycle=example"))
    assert hosts==["local","server","local","server"] and r.content==b"frame"


def test_failed_local_tile_never_fans_out_to_server_or_changes_planning_node(gateway):
    g=gateway;g.healthy=True;g.active="server"
    calls=[]
    async def get(req):
        calls.append(req.url.host)
        return raw_response(b"bad tile",502)
    r=asyncio.run(request_map(g,get,"GET","/api/map-tiles/8/28/17.png"))
    assert r.status_code==502 and calls==["local"] and g.active=="server" and g.healthy


def test_explicit_snapshot_without_revision_can_use_available_server(gateway):
    g=gateway;g.healthy=True;g.active="server"
    async def get(req):
        assert req.url.params.get("cycle")=="cycle" and req.url.params.get("forecast_minutes")=="70"
        if req.url.host=="local": return raw_response(b"missing",400)
        return raw_response(b"frame",**{"etag":'"native"',"x-wind-frame-codec":"1","cache-control":"no-cache"})
    r=asyncio.run(request_map(g,get,"GET","/api/wind/frame?cycle=cycle&forecast_minutes=70"))
    assert r.content==b"frame" and r.headers["x-weather-node"]=="server" and r.headers["etag"]=='"native"'


def test_unknown_replay_resolves_owner_and_coalesces_equivalent_local_pin(gateway):
    g=gateway; original="abcdef0123456789"*2; physical="abc"*8
    pin={"source":"wrf","cycle":"cycle","level":"100m AGL","fingerprint":"same","dataset_id":original}
    async def resolve(node,body):
        if node=="local": raise HTTPException(409,"unavailable")
        assert body=={"dataset_id":original}
        return pin
    g.pin=AsyncMock(side_effect=resolve)
    g.equivalent=AsyncMock(return_value={**pin,"dataset_id":physical})
    nums=np.arange(4,dtype=float)
    source=packet([{"metadata":{"dataset_id":physical,"frame_id":"f"},"header":{},"available":True,"u":nums,"v":nums}]*2)
    async def get(req):
        assert req.url.host=="local" and req.url.params.get_list("at")==["t1","t2"] and req.url.params["dataset_id"]==physical
        return raw_response(gzip.compress(source),**{"content-encoding":"gzip","etag":'"physical-gzip"',
            "vary":"Accept-Encoding","cache-control":"public, max-age=86400, immutable",
            "content-type":"application/vnd.wind-frame.v1","x-wind-frame-codec":"1"})
    async def run():
        g.urls={"local":"http://local","server":"http://server"}
        service.app.state.gateway=g
        await g.weather_views.http.aclose()
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as g.weather_views.http:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service.app),base_url="http://gateway") as c:
                path="/api/wind/frames?dataset_id="+original+"&at=t1&at=t2"
                r,s=await asyncio.gather(c.get(path),c.get(path))
                assert r.content==s.content
                g.equivalent.assert_awaited_once()
                assert r.headers["content-encoding"]=="gzip" and r.headers["vary"]=="Accept-Encoding"
                assert r.headers["x-wind-frame-codec"]=="1" and r.headers["x-weather-node"]=="local"
                size=struct.unpack_from("<I",r.content,8)[0]
                assert [f["metadata"]["dataset_id"] for f in json.loads(r.content[12:12+size])["frames"]]==[original]*2
                old=struct.unpack_from("<I",source,8)[0]
                assert r.content[(12+size+7)//8*8:]==source[(12+old+7)//8*8:]
                fresh=await c.get(path,headers={"if-none-match":r.headers["etag"]})
                assert fresh.status_code==304 and not fresh.content
    asyncio.run(run())


def test_replay_mismatch_returns_only_original_dataset(gateway):
    g=gateway;g.lookup=lambda key:("server",{"dataset_id":key,"fingerprint":"original"})
    g.equivalent=AsyncMock(side_effect=HTTPException(409,"mismatch"))
    async def get(req):
        assert req.url.host=="server" and req.url.params["dataset_id"]=="original"
        return raw_response(b"original frame")
    r=asyncio.run(request_map(g,get,"GET","/api/wind/frame?dataset_id=original&at=time"))
    assert r.content==b"original frame" and r.headers["x-weather-node"]=="server"


def test_evicted_local_alias_is_repinned_before_remote_frame_is_tried(gateway):
    g=gateway
    g.lookup=lambda _:("server",{"dataset_id":"original","fingerprint":"same"})
    g.weather_views.aliases[("local","same")]="evicted"
    g.equivalent=AsyncMock(return_value={"dataset_id":"reopened","fingerprint":"same"})
    calls=[]
    async def get(req):
        calls.append((req.url.host,req.url.params["dataset_id"]))
        if req.url.params["dataset_id"]=="evicted":return raw_response(b"expired",409)
        return raw_response(b'{"dataset_id":"reopened"}',**{"content-type":"application/json"})
    r=asyncio.run(request_map(g,get,"GET","/api/flight-replay/wind?dataset_id=original&at=time"))
    assert r.json()["dataset_id"]=="original" and r.headers["x-weather-node"]=="local"
    assert calls==[("local","evicted"),("local","reopened")]


def test_revisioned_map_fallback_requires_equal_batch_fingerprints_and_rewrites_metadata(gateway):
    g=gateway;g.healthy=True
    views=g.weather_views
    source,cycle,level="gfs","2026-12-01 00:00 UTC","100m AGL"
    views.note_catalog("local",source,catalog("local-rev"))
    pin={"source":source,"cycle":cycle,"level":level,"dataset_id":"local-id","fingerprint":"same-content"}
    async def get(req):
        node=req.url.host
        if req.url.path.endswith("times"):
            return httpx.Response(200,json={**catalog(node+"-rev"),"cycles":[cycle]})
        if node=="local": return raw_response(b"missing",409)
        assert req.url.params["cycle"]==cycle and req.url.params["revision"]=="server-rev"
        return raw_response(packet([{"metadata":{"forecast_revision":"server-rev"},"available":False}]),
                            **{"content-type":"application/vnd.wind-frame.v1"})
    path="/api/wind/frame?source=gfs&cycle=2026-12-01%2000:00%20UTC&forecast_minutes=70&revision=local-rev"
    views.aliases[("server","same-content")]="old-snapshot-still-valid-for-replay"
    g.pin=AsyncMock(side_effect=[pin,{**pin,"fingerprint":"changed-content"}])
    r=asyncio.run(request_map(g,get,"GET",path))
    assert r.status_code==409
    views.misses.clear()
    g.pin=AsyncMock(side_effect=[pin,{**pin,"dataset_id":"server-id"}])
    r=asyncio.run(request_map(g,get,"GET",path))
    assert r.status_code==200 and r.headers["x-weather-node"]=="server"
    size=struct.unpack_from("<I",r.content,8)[0]
    assert json.loads(r.content[12:12+size])["frames"][0]["metadata"]["forecast_revision"]=="local-rev"
    assert views.snapshot_aliases and g.pin.await_count==2


def test_cross_node_plan_validates_the_displayed_revision_and_fingerprint_before_submit(gateway):
    g=gateway;g.active="server";g.healthy=True
    g.weather_views.note_catalog("local","wrf",catalog("original"))
    pin={"source":"wrf","cycle":"chosen","level":"100m AGL","dataset_id":"server-id","fingerprint":"same"}
    body=dict(source="wrf",cycle="chosen",level="100m AGL",map_revision="original")
    g.launch=AsyncMock()
    async def run():
        g.pin=AsyncMock(side_effect=[pin,{**pin,"dataset_id":"local-id","fingerprint":"other"}])
        with pytest.raises(HTTPException,match="风场文件不同"):await g.create("/api/route/plan/jobs",body.copy())
        g.weather_views.catalog=AsyncMock(return_value=httpx.Response(200,json=catalog("replaced")))
        g.pin=AsyncMock(side_effect=[pin,{**pin,"dataset_id":"local-id"}])
        with pytest.raises(HTTPException,match="已更新"):await g.create("/api/route/plan/jobs",body.copy())
        g.launch.assert_not_called()
        g.pin=AsyncMock(side_effect=[pin,{**pin,"dataset_id":"local-id"}])
        g.weather_views.catalog=AsyncMock(return_value=httpx.Response(200,json=catalog("original")))
        j=await g.create("/api/route/plan/jobs",body.copy())
        await asyncio.sleep(0)
        assert j["execution_node"]=="server" and g.jobs[j["job_id"]].pin==pin
        g.launch.assert_awaited_once()
    asyncio.run(run())

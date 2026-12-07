import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from gateway import service
from app.wind_frames import packet


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    monkeypatch.setattr(service,"STATE",tmp_path)
    (tmp_path/"node.key").write_text("test-identity")
    g=service.Gateway()
    yield g
    g.registry.close()
    asyncio.run(g.http.aclose())
    asyncio.run(g.probes.aclose())
    asyncio.run(g.weather_views.http.aclose())


def job(g):
    j=service.Job("/api/route/recommendation/jobs",{"client_instance_id":"page","client_request_sequence":1,
        "departure_at":"2026-11-29T23:35:00+08:00"},"server",{"fingerprint":"original","source":"wrf","level":"100m AGL","cycle":"cycle"})
    j.real="remote-job"
    g.jobs[j.id]=j
    g.healthy=False
    g.local_ready=True
    g.call=AsyncMock(side_effect=httpx.ConnectError("offline"))
    g.off_since=service.monotonic()-service.JOB_RECONNECT_SECONDS-1
    j.created=g.off_since-2
    return j


def test_probe_grace_requires_continuous_outage_and_ready_standby(gateway):
    g=gateway
    g.active="server"
    g.healthy=True
    g.record_probes(True,False,False,100)
    g.record_probes(True,False,False,117)
    assert g.status()["server_reconnecting"] and g.active=="server"
    g.record_probes(True,True,False,118)
    assert not g.status()["server_reconnecting"] and g.active=="server"
    g.record_probes(True,False,False,119)
    g.record_probes(False,False,False,140)
    assert g.active=="server"
    g.record_probes(True,False,False,141)
    assert g.active=="local"
    g.record_probes(True,True,False,142)
    g.record_probes(True,True,False,171)
    assert g.active=="local"
    g.record_probes(True,True,False,172)
    assert g.active=="server"
    g.record_probes(True,True,True,173)
    assert g.active=="local"


def test_readiness_uses_separate_connections_and_no_shared_sync_worker(gateway, monkeypatch):
    from threading import Event
    import anyio
    from fastapi import FastAPI
    from app import platform_node

    monkeypatch.setenv("PLATFORM_NODE_TOKEN", gateway.token)
    monkeypatch.setenv("PLATFORM_NODE_ROLE", "server")
    node = FastAPI()
    node.include_router(platform_node.router)
    gateway.call = AsyncMock(side_effect=AssertionError("shared transport used for readiness"))
    entered, release = Event(), Event()

    def occupy_worker():
        entered.set()
        release.wait(4)

    async def run():
        await gateway.probes.aclose()
        gateway.probes = httpx.AsyncClient(transport=httpx.ASGITransport(app=node))
        workers = anyio.to_thread.current_default_thread_limiter()
        capacity = workers.total_tokens
        workers.total_tokens = 1
        job = asyncio.create_task(anyio.to_thread.run_sync(occupy_worker))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert await asyncio.wait_for(gateway.ping("server"), 1)
        finally:
            release.set()
            await job
            workers.total_tokens = capacity
    asyncio.run(run())


def test_local_default_does_not_migrate_server_job_during_reconnect(gateway):
    g=gateway
    j=job(g)
    j.lost_at=service.monotonic()-35
    g.launch=AsyncMock()
    async def run():
        state=await g.poll(j,{})
        assert state["server_reconnecting"] and state["execution_node"]=="server"
        g.call=AsyncMock(return_value=httpx.Response(200,json={"status":"running","revision":2}))
        await g.poll(j,{})
        assert j.real=="remote-job" and j.lost_at is None
        g.call=AsyncMock(side_effect=httpx.ConnectError("second interruption"))
        state=await g.poll(j,{})
        assert state["execution_node"]=="server" and service.monotonic()-j.lost_at<1
        g.launch.assert_not_called()
    asyncio.run(run())


def test_disconnected_job_waits_if_local_is_unavailable(gateway):
    j=job(gateway)
    gateway.local_ready=False
    gateway.equivalent=AsyncMock()
    state=asyncio.run(gateway.poll(j,{}))
    assert state["server_reconnecting"] and not state["compute_finished"]
    gateway.equivalent.assert_not_called()


@pytest.mark.parametrize("returned_dataset,expected", [("pinned",80), ("different",100), (None,100)])
def test_stopping_retains_only_this_jobs_verified_final_route(gateway, returned_dataset, expected):
    g=gateway
    j=job(g)
    j.pin["dataset_id"]="pinned"
    j.last.update(has_result=True, feasible=True, result={"dataset_id":"pinned","objective_cost":100})
    async def stop(node, method, path, **kwargs):
        assert g.cancel_queue=={} and path.endswith("/remote-job") and j.cancelled
        if returned_dataset is None: raise httpx.ConnectError("offline")
        return httpx.Response(200,json={"job_id":j.real,"status":"cancelled","result":{
            "dataset_id":returned_dataset,"objective_cost":80},"feasible":True,"has_result":True})
    g.call=stop
    state=asyncio.run(g.cancel_job(j))
    assert state["result"]["objective_cost"]==expected and state["job_id"]==j.id
    assert g.cancel_queue=={"page":1}


def test_mismatch_fails_closed_and_never_launches_another_job(gateway):
    g=gateway
    j=job(g)
    g.pin=AsyncMock(return_value={"fingerprint":"new","dataset_id":"changed"})
    g.launch=AsyncMock()
    async def run():
        await g.poll(j,{})
        state=await g.poll(j,{})
        assert state["status"]=="failed" and "不一致" in state["message"]
        g.launch.assert_not_called()
    asyncio.run(run())


def test_same_forecast_restarts_once_and_keeps_departure(gateway):
    g=gateway
    j=job(g)
    g.pin=AsyncMock(return_value={**j.pin,"dataset_id":"local"})
    g.launch=AsyncMock()
    async def run():
        await asyncio.gather(g.poll(j,{}),g.poll(j,{}))
        await asyncio.sleep(0)
        assert j.node=="local" and j.generation==1
        assert j.body["departure_at"]=="2026-11-29T23:35:00+08:00"
        assert g.cancel_queue=={"page":1}
        g.launch.assert_awaited_once()
    asyncio.run(run())


def test_verified_geometry_is_retained_after_vpn_loss(gateway):
    j=job(gateway)
    j.last={"has_result":True,"result":{"points":[[1,1],[2,2]]}}
    state=asyncio.run(gateway.poll(j,{}))
    assert state["compute_finished"] and state["result"]==j.last["result"] and j.generation==0


def test_owner_cancel_during_pin_cannot_resubmit(gateway):
    j=job(gateway)
    async def while_pinning(node,pin):
        gateway.abandon(j)
        return {**pin,"dataset_id":"unused"}
    gateway.equivalent=while_pinning
    state=asyncio.run(gateway.poll(j,{}))
    assert state["status"]=="cancelled" and j.node=="server" and j.generation==0


def test_replay_alias_preserves_packet_and_frame_alignment():
    import struct
    import json
    a,b="a"*24,"b"*24
    data=packet([dict(metadata={"dataset_id":a},available=False,reason="missing")])
    r=httpx.Response(200,content=data,headers={"content-type":"application/vnd.wind-frame.v1"})
    body=service.equivalent_response(r,a,b).body
    size=struct.unpack_from("<I",data,8)[0]
    assert len(body)==len(data) and body[12+size:]==data[12+size:]
    assert json.loads(body[12:12+size])["frames"][0]["metadata"]["dataset_id"]==b


def test_disconnect_before_submit_pins_explicit_cycle_locally_once(gateway):
    g=gateway
    g.active="server"
    pin={"source":"wrf","cycle":"fixed cycle","level":"100m AGL","fingerprint":"sha","dataset_id":"local-id"}
    async def prepare(node, body):
        if node=="server":
            g.active="local"
            g.local_ready=True
            raise httpx.ConnectError("confirmed disconnection")
        return pin
    g.pin=AsyncMock(side_effect=prepare)
    g.launch=AsyncMock()
    async def run():
        created=await g.create("/api/route/recommendation/jobs",{"source":"wrf","level":"100m AGL","cycle":"fixed cycle"})
        await asyncio.sleep(0)
        assert created["execution_node"]=="local"
        j=g.jobs[created["job_id"]]
        assert j.pin==pin and j.body["departure_at"]
        g.launch.assert_awaited_once()
    asyncio.run(run())


def test_transient_pin_failure_retries_server_without_submitting_twice(gateway):
    g=gateway
    g.active="server"
    g.pin=AsyncMock(side_effect=[httpx.ConnectError("jitter"),{"cycle":"cycle","dataset_id":"remote"}])
    g.launch=AsyncMock()
    async def run():
        state=await g.create("/api/route/plan/jobs",{"cycle":"cycle"})
        await asyncio.sleep(0)
        assert state["execution_node"]=="server"
        assert [call.args[0] for call in g.pin.await_args_list]==["server","server"]
        g.launch.assert_awaited_once()
    asyncio.run(run())


def test_lost_upload_ack_cannot_duplicate_or_resurrect_history(tmp_path, monkeypatch):
    from uuid import uuid4
    from app import main,platform_node as node,route_storage
    from app.models import RouteRecord
    from fastapi import HTTPException
    rid=uuid4()
    record=RouteRecord(name="offline",start=(119,30),end=(119.1,30),points=[(119,30),(119.1,30)],level="100m AGL")
    result=node.save(rid,record)
    assert result["route_id"]==str(rid)
    package=node.pending_record(rid)
    assert str(rid) in node.pending()
    monkeypatch.setattr(route_storage,"DB_PATH",tmp_path/"server.sqlite3")
    exports=tmp_path/"server-exports";exports.mkdir()
    monkeypatch.setattr(main,"EXPORT_DIR",exports)
    first=node.import_pending(rid,package)
    assert node.import_pending(rid,package)==first and len(route_storage.list_routes())==1
    assert len(list(exports.iterdir()))==2
    changed={**package,"route":{**package["route"],"name":"different"}}
    with pytest.raises(HTTPException,match="冲突"): node.import_pending(rid,changed)
    main.delete_route(str(rid))
    assert node.import_pending(rid,package)==first and not route_storage.list_routes()


def test_gfs_index_only_publishes_complete_checked_batch(tmp_path):
    import hashlib
    import json
    from types import SimpleNamespace
    from gateway.sync import synchronize_gfs
    from datetime import datetime,timezone
    day=datetime.now(timezone.utc).strftime("%Y%m%d")
    files={f"gfs_{day}_06z_f{n:03d}_china_windcheck.grib2":str(n).encode() for n in range(1,37)}
    manifest={k:[len(v),hashlib.sha256(v).hexdigest()] for k,v in files.items()}
    g=SimpleNamespace(urls={"server":"http://test"},token="test")
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r:httpx.Response(200,content=files[r.url.path.split("/")[-1]]))) as client:
            g.http=client
            g.internal=AsyncMock(side_effect=lambda node,method,path:manifest if path=="gfs" else True)
            missing=next(iter(files)); complete=manifest.pop(missing)
            await synchronize_gfs(g,tmp_path)
            assert not (tmp_path/"published.json").exists()
            manifest[missing]=complete
            await synchronize_gfs(g,tmp_path)
            before=(tmp_path/"published.json").read_bytes()
            assert len(json.loads(before)[day+"06"])==36
            manifest[missing]=[1,"f"*64]
            with pytest.raises(ValueError,match="校验失败"): await synchronize_gfs(g,tmp_path)
            assert (tmp_path/"published.json").read_bytes()==before
    asyncio.run(run())

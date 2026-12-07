"""Exercise only the acceptance gateway; do not write to the production route DB."""
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import threading
from websockets.sync.client import connect
from uuid import uuid4
import argparse
import struct
import subprocess
import httpx

STATE=Path(__file__).resolve().parents[3]/"data/platform_gateway/acceptance"
BASE="http://127.0.0.1:18084"
local="http://127.0.0.1:18082"
remote="http://127.0.0.1:18085"


def wait_for(check,seconds):
    begin=time.monotonic()
    while time.monotonic()-begin<seconds:
        result=check()
        if result:return result
        time.sleep(.4)
    raise AssertionError(f"timeout after {seconds}s")


def maintain_owner(path, client_id):
    stopped=threading.Event()
    def heartbeat():
        while not stopped.is_set():
            try:
                with connect(path.replace("http:","ws:")+"/owner",open_timeout=3,close_timeout=1) as ws:
                    ws.send(json.dumps({"client_instance_id":client_id}))
                    while not stopped.is_set():
                        try: message=json.loads(ws.recv(timeout=1))
                        except TimeoutError: continue
                        ws.send(json.dumps({"type":"ack","seq":message["seq"]}))
            except Exception: stopped.wait(.3)
    threading.Thread(target=heartbeat,daemon=True).start()
    return stopped


def run(quick=False, restart=False):
    since=time.monotonic()
    result={}
    key=(STATE/"node.key").read_text().strip()
    headers={"X-Platform-Key":key}
    with httpx.Client(timeout=150,trust_env=False) as http:
        def status():return http.get(BASE+"/api/platform/status").raise_for_status().json()
        assert http.get(local+"/internal/platform/ready",headers=headers).json()["cluster"]=="acceptance"
        wait_for(lambda: status()["active"]=="server",50)
        assert http.get(remote+"/internal/platform/ready",headers=headers).json()["cluster"]=="acceptance"
        body={"source":"wrf","level":"100m AGL","cycle":"2026-11-29 06:00 UTC",
              "departure_at":"2026-11-29T23:35:00+08:00","start":[119.4805,30.07202],"end":[119.79902,30.68368],
              "planner_type":"wa_lpa_star","planning_strategy":"wind_avoidance","average_ground_speed_mps":10,
              "client_instance_id":"isolated-"+uuid4().hex,"client_request_sequence":1,
              "mode":"specified_time","stop_on_first_feasible":True,"prefer_simple_route":True}
        p={}
        long_end=body["end"]
        if quick:
            body["end"]=[119.486,30.077]
        for n,url in [("server",remote),("local",local)]:
            begin=time.monotonic()
            p[n]=http.post(url+"/internal/platform/pin",headers=headers,json=body).raise_for_status().json()
            result[n+"_pin_seconds"]=round(time.monotonic()-begin,3)
        assert p["server"]["fingerprint"]==p["local"]["fingerprint"]
        path=BASE+"/api/route/recommendation/jobs"
        begin=time.monotonic()
        jid=http.post(path,json=body).raise_for_status().json()["job_id"]
        owner=maintain_owner(path+"/"+jid,body["client_instance_id"])
        def completed():
            v=http.get(path+"/"+jid).raise_for_status().json()
            return v if (v.get("has_result") or v.get("compute_finished") or
                         (v.get("workflow") or {}).get("stage")=="future_search") else None
        v=wait_for(completed,180)
        result["first_or_finish_seconds"]=round(time.monotonic()-begin,3)
        result["specified_summary"]=v.get("first_search_summary")
        if v.get("result"):
            route=v["result"]
            assert route["analysis"]["navigation_allowed"]
            result["route_km"]=route["distance_km"]
            result["arrival"]=route["arrival_at"]
        if quick:
            assert v.get("result"), "short reference must produce a verified route"
        http.delete(path+"/"+jid)
        owner.set()
        body["client_request_sequence"]=2
        body["end"]=long_end
        jid=http.post(path,json=body).raise_for_status().json()["job_id"]
        owner=maintain_owner(path+"/"+jid,body["client_instance_id"])
        # Disconnect only the dedicated trial SSH process immediately after acknowledgement.
        flag=STATE/"pause-forward"
        flag.touch()
        try:
            begin=time.monotonic()
            wait_for(lambda:status()["active"]=="local",27)
            result["switch_seconds"]=round(time.monotonic()-begin,3)
            def local_job():
                r=http.get(path+"/"+jid).raise_for_status().json()
                if r.get("status")=="failed":raise AssertionError(r.get("message"))
                return r if r.get("revision",0)>=1_000_000 or r.get("has_result") else None
            resumed=wait_for(local_job,55)
            result["recovered_revision"]=resumed["revision"]
            assert resumed["revision"]>=1_000_000
            http.delete(path+"/"+jid)
            owner.set()
            rid=str(uuid4())
            record={k:body[k] for k in ("source","level","cycle","start","end")}
            record.update(name="接管隔离验收",points=[record["start"],record["end"]])
            def save():
                return http.post(BASE+"/api/routes",json=record,headers={"Idempotency-Key":rid}).raise_for_status().json()
            assert save()["sync_status"]=="pending" and save()["route_id"]==rid
            assert http.delete(BASE+"/api/routes/"+rid).status_code==409
            assert len([x for x in http.get(BASE+"/api/routes").json() if x["route_id"]==rid])==1
            file=http.get(BASE+"/api/exported-routes").json()
            file=next(f for f in file if f["route_id"]==rid)
            assert http.get(BASE+"/api/exported-routes/"+file["file_name"]).json()["route_id"]==rid
            result["offline_save"]=rid
            if restart:
                scripts=Path(__file__).resolve().parent
                for component in ("gateway","backend"):
                    pid=(STATE/(component+".pid")).read_text()
                    subprocess.run(["pwsh","-NoProfile","-File",str(scripts/"stop_platform_process.ps1"),"-RootPid",pid],check=True)
                subprocess.run(["pwsh","-NoProfile","-File",str(scripts/"start_platform_gateway.ps1"),"-Trial","-StartLocal"],check=True)
                def restarted():
                    try: return status().get("local_ready")
                    except httpx.HTTPError: return False
                wait_for(restarted,35)
                assert save()["sync_status"]=="pending" and http.get(BASE+"/api/routes/"+rid).json()["route_id"]==rid
                result["offline_restart"]=True
            if v.get("result"):
                frame=http.get(BASE+"/api/wind/frame",params={"dataset_id":route["dataset_id"],"at":route["departure_at"]}).raise_for_status().content
                size=struct.unpack_from("<I",frame,8)[0]
                header=json.loads(frame[12:12+size])["frames"][0]
                assert header["available"] and header["metadata"]["dataset_id"]==route["dataset_id"]
                result["offline_replay"]=True
        finally: flag.unlink(missing_ok=True)
        wait_for(lambda:status()["active"]=="server",55)
        wait_for(lambda:http.get(remote+"/api/routes/"+rid).status_code==200,30)
        assert save()["sync_status"]=="synced"
        assert len([x for x in http.get(remote+"/api/routes").json() if x["route_id"]==rid])==1
        assert http.delete(BASE+"/api/routes/"+rid).status_code==204
        assert http.get(local+"/api/routes/"+rid).status_code==404
        result.update(reconciled=True,finished=datetime.now(timezone.utc).isoformat(),seconds=round(time.monotonic()-since,2))
        (STATE/("restart-acceptance.json" if restart else "acceptance.json")).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps(result,ensure_ascii=True),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--quick",action="store_true")
    parser.add_argument("--restart",action="store_true")
    args=parser.parse_args()
    run(args.quick,args.restart)

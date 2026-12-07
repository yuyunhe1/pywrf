"""Read-only product validation; test planning jobs are ephemeral and never saved."""
from datetime import datetime,timezone,timedelta
import argparse
import json
from pathlib import Path
import struct
from time import monotonic,sleep
from uuid import uuid4
import httpx


def check(base, source, algorithm, cycle, level, departure, start, end):
    point=dict(source=source,level=level,cycle=cycle,forecast_hour=1)
    body=dict(mode="specified_time",source=source,cycle=cycle,level=level,start=start,end=end,departure_at=departure,
              planner_type=algorithm,planning_strategy="wind_avoidance",average_ground_speed_mps=10 if source=="wrf" else 50,
              stop_on_first_feasible=True,prefer_simple_route=True,client_instance_id="release-check-"+uuid4().hex,
              client_request_sequence=1)
    with httpx.Client(base_url=base,trust_env=False,timeout=120) as h:
        assert h.get("/api/platform/status").raise_for_status().json()["active"]=="server"
        before=monotonic()
        job=h.post("/api/route/recommendation/jobs",json=body).raise_for_status().json()["job_id"]
        api="/api/route/recommendation/jobs/"+job
        try:
            while monotonic()-before<55:
                state=h.get(api).raise_for_status().json()
                if state.get("result") or state.get("compute_finished") or (state.get("workflow") or {}).get("stage")=="future_search":break
                sleep(.2)
            if not state.get("result"): raise RuntimeError(str({k:state.get(k) for k in ("status","message","first_search_summary")}))
            elapsed=monotonic()-before
            route=state["result"]
            assert state["execution_node"]=="server" and route["analysis"]["navigation_allowed"]
            at=route["departure_at"]
            dataset=route["dataset_id"]
            frame=h.get("/api/wind/frame",params=dict(dataset_id=dataset,at=at)).raise_for_status().content
            size=struct.unpack_from("<I",frame,8)[0]
            header=json.loads(frame[12:12+size])["frames"][0]
            assert header["metadata"]["dataset_id"]==dataset and header["available"]
            profile=h.post("/api/route/flight-profile",json={**body,"points":route["points"],"dataset_id":dataset}).raise_for_status().json()
            assert profile["decision"]["status"]=="allowed" and profile["dataset_id"]==dataset
            windows=h.post("/api/route/departure-windows",json={**body,"points":route["points"],"dataset_id":dataset}).raise_for_status().json()
            assert windows["dataset_id"]==dataset
            return dict(source=source,level=level,algorithm=algorithm,elapsed_seconds=round(elapsed,3),
                        first_seconds=state["first_feasible_elapsed_seconds"],km=route["distance_km"],dataset_id=dataset,
                        limits=state.get("first_search_summary"), phases=route["planning_diagnostics"].get("first_solution_phases"),
                        windows=len(windows.get("departure_windows",[])),verified_frame=True)
        finally:
            h.delete("/api/route/planning-clients/"+body["client_instance_id"],params={"through":1,"forget":"true"})


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--base",default="http://127.0.0.1:5174")
    p.add_argument("--source",choices=["wrf","gfs"],default="wrf")
    p.add_argument("--algorithm",default="wa_lpa_star")
    p.add_argument("--level",default="100m AGL")
    p.add_argument("--cycle",required=True)
    p.add_argument("--departure",required=True)
    p.add_argument("--start",nargs=2,type=float,default=[119.4805,30.07202])
    p.add_argument("--end",nargs=2,type=float,default=[119.486,30.077])
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    result=check(a.base,a.source,a.algorithm,a.cycle,a.level,a.departure,a.start,a.end)
    with a.output.open("a",encoding="utf8") as f: print(json.dumps(result,ensure_ascii=False),file=f)
    print({k:v for k,v in result.items() if k not in ("phases","limits")})

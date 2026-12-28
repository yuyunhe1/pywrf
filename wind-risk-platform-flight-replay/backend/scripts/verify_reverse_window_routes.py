"""Compare historical unseeded first routes against the archived WRF file hashes."""
import argparse
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from threading import Event
from time import monotonic
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parents[1]
DATA = ROOT / "data"
LEVEL = "100m AGL"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def cases():
    saved = read(DATA/"route_example_20261108_1600/north-request.json")
    hard = read(DATA/"route_example_20261108_1600/long-request.json")
    quality = read(BACKEND/"tests/fixtures/route_quality_user_20261115.json")
    return {
        "nov04": ("2026110400","2026-11-04T17:00:00+08:00",[117.17468,30.91165],[118.13049,30.39657],"original"),
        "anomaly1": ("2026111000","2026-11-10T16:42:18.775+08:00",[118.75397,30.39420],[119.13025,30.08811],"anomaly"),
        "first-turn": ("2026111000","2026-11-10T16:37:04.845+08:00",[119.56970,31.22689],[119.96521,30.55753],"first"),
        "saved": ("2026110800",saved["departure_at"],saved["start"],saved["end"],"saved"),
        "hard": ("2026110800",hard["departure_at"],hard["start"],hard["end"],"hard"),
        "nov20": ("2026112000","2026-11-20T15:11:41.567169+08:00",[119.19551,30.41124],[119.79421,30.24531],"b5c8abe79af030a0e7ce43b5"),
        "saved20": ("2026112000","2026-11-20T14:10:00+08:00",[119.4805,30.07202],[119.79902,30.68368],"b5c8abe79af030a0e7ce43b5"),
        "nov15": ("2026111500",quality["departure_at"],quality["points"][0],quality["points"][-1],quality["dataset_id"]),
        "nov15-later": ("2026111500","2026-11-15T19:54:00+08:00",quality["points"][0],quality["points"][-1],quality["dataset_id"]),
        "barrier": ("2026112000","2026-11-20T14:10:00+08:00",[119.89799,31.68629],[119.84379,30.46663],"b5c8abe79af030a0e7ce43b5"),
        "nov29": ("2026112906","2026-11-29T23:35:00+08:00",[119.4805,30.07202],[119.79902,30.68368],"e7bf770a50daf773fbe05b8f"),
        "nov29-plus1": ("2026112906","2026-11-30T00:35:00+08:00",[119.4805,30.07202],[119.79902,30.68368],"e7bf770a50daf773fbe05b8f"),
        "nov29-plus2": ("2026112906","2026-11-30T01:35:00+08:00",[119.4805,30.07202],[119.79902,30.68368],"e7bf770a50daf773fbe05b8f"),
    }


def forecast(cycle, key):
    from app.forecast_store import IOStats, wrf_product
    from app.wrf_timeline import ForecastDataset, epoch
    native = len(key)==24
    os.environ["WRF_NATIVE_10MIN_REQUIRED"]="1" if native else "0"
    cache=BACKEND.parent/"data"/("wrf_platform_cache_10min" if native else "wrf_platform_cache")
    os.environ["WRF_CACHE_DIR"]=str(cache)
    if native:
        manifest=BACKEND.parent/"data/forecast_derived/datasets"/(key+".json")
        if not manifest.is_file(): manifest=DATA/"first_solution_diagnosis_20261120/weather/datasets"/(key+".json")
        expected=[(r["valid_time"],r["sha256"]) for r in read(manifest)["sources"]]
    else:
        expected=[tuple(row) for row in read(DATA/"route_refinement_tests"/(key+"-serial-report.json"))["source_hashes"]]
    stats=IOStats()
    frames=[]
    hashes=[]
    paths=sorted((cache/cycle).glob("*.npz"))
    assert len(paths)==len(expected) and paths, (cycle,len(paths),len(expected))
    label=datetime.strptime(cycle,"%Y%m%d%H").strftime("%Y-%m-%d %H:%M UTC")
    for path,(valid,digest) in zip(paths,expected):
        grid,actual=wrf_product({"path":str(path),"sha256":digest},LEVEL,stats)
        assert (grid.valid_time,actual,grid.cycle)==(valid,digest,label)
        frames.append((epoch(valid),grid))
        hashes.append((valid,digest))
    version=hashlib.sha256(json.dumps(hashes).encode()).hexdigest()
    return ForecastDataset(key if native else version[:24],label,LEVEL,tuple(frames),frames[0][0],frames[-1][0],
                           io_stats=stats,source_hashes=tuple(hashes)),version


def inspect_refinement(name, req, data):
    from app import route_refinement as refinement
    from app.local_weather import LocalWeather
    from app.route_options import build_strategy_cost_config
    if name == "nov15":
        points=read(BACKEND/"tests/fixtures/route_quality_user_20261115.json")["points"]
    elif name == "nov20":
        points=read(DATA/"first_solution_diagnosis_20261120/ui-api-release.json")["points"]
    elif name == "anomaly1":
        points=read(DATA/"route_refinement_tests/anomaly-cleaned-reference.json")["points"]
    else:
        raise ValueError("No frozen geometry for "+name)
    weather=LocalWeather(data,req,build_strategy_cost_config(req.planning_strategy))
    with patch.object(refinement,"cycle_proposals",wraps=refinement.cycle_proposals) as scans, \
         patch.object(refinement,"shape_quality",wraps=refinement.shape_quality) as shapes:
        actual,cost,stats=refinement.RouteRefiner(weather,points,prefer_simple=True).finish()
    assert math.isfinite(cost) and math.isclose(weather.route_cost(actual,scalar=True),cost,rel_tol=1e-10)
    assert stats["after"]==refinement.shape_quality(actual)
    return dict(case=name,points=actual,cost=cost,shape=stats["after"],cycle_scans=scans.call_count,shape_calls=shapes.call_count)


def run(args):
    from app.direction_pool import shutdown_direction_pool
    from app.flight_replay import build_profile
    from app.local_weather import LocalWeather
    from app.models import RecommendationJobRequest, FlightProfileRequest
    from app.planning_control import planning_scope
    from app.recommendations import Workflow
    from app.route_options import build_strategy_cost_config
    from app.route_quality import assess_route_quality
    catalog=cases()
    for name in args.cases:
        cycle,stamp,start,end,key=catalog[name]
        data,fingerprint=forecast(cycle,key)
        dt=datetime.fromisoformat(stamp)
        for algorithm in args.algorithms:
            req=RecommendationJobRequest(start=start,end=end,level=LEVEL,source="wrf",cycle=data.cycle,departure_at=dt,
                planning_strategy="wind_avoidance",planner_type=algorithm,average_ground_speed_mps=10,
                prefer_simple_route=True,stop_on_first_feasible=True)
            if args.refine_only:
                item=inspect_refinement(name,req,data)
                with args.output.open("a",encoding="utf-8") as stream:
                    print(json.dumps(item,ensure_ascii=False),file=stream)
                continue
            for rep in range(args.repeat):
                began=monotonic()
                first=[]
                def publish(value):
                    first.append(monotonic()-began)
                def observe(update):
                    if not args.trace:
                        return
                    progress=update.get("search_progress") or {}
                    if "statistics" not in progress:
                        return
                    with args.trace.open("a",encoding="utf-8") as stream:
                        entry={k:progress.get(k) for k in ("forward","backward","statistics")}
                        print(json.dumps(dict(case=name,elapsed=monotonic()-began,**entry)),file=stream)
                with planning_scope(began+135,Event()):
                    work=Workflow(req,data,observe,publish,now=lambda:dt)
                    route=work.attempt(dt,initial=True)
                attempt=work.attempts[0]
                stats=attempt.get("statistics") or {}
                item=dict(case=name,algorithm=algorithm,rep=rep,cycle=data.cycle,model=data.time_model,departure=stamp,
                    start=start,end=end,sha256=fingerprint,frames=len(data.frames),status=attempt["status"],
                    reason=attempt.get("stop_reason"),first_s=first[0] if first else None,
                    total_s=monotonic()-began,load_s=attempt.get("preparation_seconds"),
                    stats={k:v for k,v in stats.items() if k in ("forward_labels","backward_labels","connection_attempts",
                        "complete_candidates","corridor_candidates","forward_expanded","backward_expanded",
                        "forward_expanded_bbox","backward_expanded_bbox","reverse_windows_enabled") or k.startswith("window_hint")})
                if route:
                    points=route["points"]
                    assert tuple(points[0])==tuple(start) and tuple(points[-1])==tuple(end) and first
                    weather=LocalWeather(data,req,build_strategy_cost_config(req.planning_strategy),loading_mode="local")
                    cost=weather.route_cost(points,scalar=True)
                    profile=build_profile(route["route_context"],FlightProfileRequest(departure_at=dt,
                        average_ground_speed_mps=10,thresholds=req.thresholds,wind_shear=req.wind_shear),data)
                    assert math.isfinite(cost) and math.isclose(cost,route["objective_cost"],rel_tol=1e-10)
                    assert profile["decision"]["status"]=="allowed" and assess_route_quality(points,10)["acceptable"]
                    from app.route_refinement import shape_quality
                    assert route["shape_quality"]==shape_quality(points)
                    assert profile["dataset_id"]==data.dataset_id and math.isclose(profile["flight_duration_seconds"],route["distance_km"]*100,abs_tol=1e-5)
                    item.update(distance_km=route["distance_km"],objective=cost,phase=route["search_phase"],
                        max_wind=weather.contact_peak(points),max_shear=profile["analysis"]["wind_shear"]["max_horizontal_wind_shear"],
                        checks=route.get("refinement"),points=points)
                else:
                    assert not first
                with args.output.open("a",encoding="utf-8") as stream:
                    print(json.dumps(item,ensure_ascii=False),file=stream)
                print(name,algorithm,rep,item["status"],item["first_s"],item.get("distance_km"),item["stats"],flush=True)
        shutdown_direction_pool()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend",type=Path,default=BACKEND)
    parser.add_argument("--cases",nargs="+",required=True,choices=cases())
    parser.add_argument("--algorithms",nargs="+",default=["wa_lpa_star"])
    parser.add_argument("--repeat",type=int,default=1)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--trace",type=Path)
    parser.add_argument("--refine-only",action="store_true")
    args=parser.parse_args()
    # Children spawned by multiprocessing receive this same import root.
    sys.path.insert(0,str(args.backend.resolve()))
    os.environ.update(FORECAST_DERIVED_CACHE_DIR=str(DATA/"reverse_window_20261130/cache"),GFS_AUTO_DOWNLOAD="0",
        WRF_CACHE_AUTO_SYNC_INDEX="0",WRF_CACHE_REMOTE_HOST="", ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS="120",
        ROUTE_PLAN_MAX_TEMPORAL_LABELS="600000",ROUTE_PLAN_DIRECTION_PROCESSES="2",ROUTE_PLAN_RISK_BACKEND="scalar",
        OMP_NUM_THREADS="1",OPENBLAS_NUM_THREADS="1")
    from app.direction_pool import shutdown_direction_pool
    try:run(args)
    finally:shutdown_direction_pool()

"""Measure the specified-time first solution against one pinned local WRF cycle.

Run in a separate process per implementation. Use a fresh derived-cache directory
for each cold comparison. JSON lines are flushed after every case, including failures.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sys
from threading import Event
from time import monotonic


BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get("FIRST_ROUTE_CODE_DIR", str(BACKEND)))
from app.direction_pool import shutdown_direction_pool
from app.local_weather import LocalWeather
from app.models import RecommendationJobRequest
from app.planning_control import planning_scope
from app.recommendations import Workflow
from app.route_options import build_strategy_cost_config
from app.wrf_timeline import load_dataset


# Coordinates from saved/regression routes. Offsets are in hours from cycle UTC.
CASES = {
    "short": ((119.2430128174, 30.1684951782), (119.2520128174, 30.1684951782), 8),
    "long": ((117.17468, 30.91165), (118.13049, 30.39657), 2),
    "wind": ((119.4805, 30.07202), (119.79902, 30.68368), 2),
    "wind-west": ((117.36145, 30.45341), (118.05908, 30.63319), 12),
    "wind-barrier": ((119.4805, 30.07202), (119.79902, 30.68368), 18),
}


def measure(case, algorithm, cycle, repetition):
    start, end, offset = CASES[case]
    departure = datetime.strptime(cycle, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc) + timedelta(hours=offset)
    request = RecommendationJobRequest(mode="specified_time", start=start, end=end, source="wrf",
        cycle=cycle, level="100m AGL", time_aware=True, departure_at=departure, average_ground_speed_mps=10,
        planning_strategy="wind_avoidance", planner_type=algorithm, prefer_simple_route=True, stop_on_first_feasible=True)
    begin = monotonic()
    data = load_dataset(request.level, departure, cycle)
    if not data.frames:
        raise ValueError(f"No frames for {cycle}: {data.error}")
    snapshot = monotonic() - begin
    published = []
    with planning_scope(monotonic() + 180, Event()):
        work = Workflow(request, data, lambda change: None, lambda route: published.append(monotonic()-begin),
                        now=lambda: departure)
        result = work.attempt(departure, initial=True)
    attempt = work.attempts[0]
    total = monotonic() - begin
    checked_cost = None
    if result is not None:
        reference = LocalWeather(data, request, build_strategy_cost_config(request.planning_strategy), loading_mode="local")
        checked_cost = reference.route_cost(result["points"])
        if not math.isfinite(checked_cost) or not math.isclose(checked_cost, result["objective_cost"], rel_tol=1e-10, abs_tol=1e-9):
            raise AssertionError("Retimed scalar hazard/strategy check disagrees with published route")
    stats = attempt.get("statistics") or {}
    diag = (result or {}).get("planning_diagnostics", {})
    return dict(case=case, algorithm=algorithm, repetition=repetition, cycle=cycle, dataset_id=data.dataset_id,
                departure=departure.isoformat(), start=start, end=end, snapshot_seconds=snapshot,
                queue_seconds=attempt["queue_wait_seconds"], load_seconds=attempt["preparation_seconds"],
                search_seconds=attempt["search_seconds"], first_seconds=published[0] if published else None,
                within_120=bool(published and attempt.get("first_feasible_seconds", float("inf")) <= 120),
                total_seconds=total, status=attempt["status"], independent_cost=checked_cost,
                accepted=bool(result and result["analysis"]["navigation_allowed"]), distance_km=(result or {}).get("distance_km"),
                cost=(result or {}).get("objective_cost"), diagnostics=diag.get("first_solution_phases"),
                workers={k:v.get("weather", {}).get("risk_batch") for k,v in stats.get("direction_workers", {}).items()},
                source_io=data.io_stats.snapshot())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycle", required=True)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--algorithms", nargs="+", choices=["astar","lpa_star","wa_lpa_star"], default=["wa_lpa_star"])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with args.output.open("x",encoding="utf-8") as out:
            for rep in range(args.repeat):
                for case in args.cases:
                    for algorithm in args.algorithms:
                        row = measure(case, algorithm, args.cycle, rep)
                        print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
                        print(case, algorithm, rep, row["status"], row["first_seconds"], flush=True)
    finally:
        shutdown_direction_pool()


if __name__ == "__main__":
    main()

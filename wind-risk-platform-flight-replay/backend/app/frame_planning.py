"""Fast fixed-frame planning, also runnable as a loopback-only V3 worker."""
import asyncio
import math
from threading import Event, BoundedSemaphore
from time import monotonic

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from .models import RoutePlanRequest
from .planning_control import planning_scope, PlanningTimedOut, PlanningCancelled
from .weather_revision import forecast_revision

router = APIRouter()
slots = BoundedSemaphore(2)


class FramePlan(RoutePlanRequest):
    map_revision: str | None = None


def solve(model, cancelled):
    from .main import compute_route_plan
    if (model.source not in ('wrf', 'gfs') or model.planner_type not in ('astar', 'lpa_star', 'wa_lpa_star')
            or model.departure_at or model.time_aware or model.valid_time or not model.cycle
            or model.forecast_hour is None or model.required_waypoints or model.sample_interval_km < .05
            or not all(-180 <= lon <= 180 and -90 < lat < 90 for lon, lat in (model.start, model.end))):
        raise HTTPException(422, '请选择有效的风场、算法及起终点')
    minutes = model.forecast_hour * 60
    if not math.isclose(minutes, round(minutes)) or round(minutes) % (10 if model.source == 'wrf' else 60):
        raise HTTPException(422, '风场时次无效')
    if not slots.acquire(blocking=False):
        raise HTTPException(503, '规划资源繁忙，请稍后重试')
    try:
        started = monotonic()
        with planning_scope(started + 60, cancelled):
            if model.map_revision and forecast_revision(model.source) != model.map_revision:
                raise HTTPException(409, '风场已更新，请重新加载')
            result = compute_route_plan(model)
            if model.map_revision and forecast_revision(model.source) != model.map_revision:
                raise HTTPException(409, '风场已更新，请重新加载')
            if result.get('wind_shear_fallback') or not result['analysis'].get('navigation_allowed'):
                raise HTTPException(400, result['analysis'].get('navigation_decision_reason') or '未找到符合限制的航线')
            result['elapsed_seconds'] = round(monotonic() - started, 4)
            return result
    except PlanningTimedOut:
        raise HTTPException(408, '规划超时，未找到符合限制的航线')
    except PlanningCancelled:
        raise HTTPException(499, '规划已取消')
    finally:
        slots.release()


@router.post('/api/route/plan-frame')
async def plan_frame(model: FramePlan, request: Request):
    cancelled = Event()
    task = asyncio.create_task(asyncio.to_thread(solve, model, cancelled))
    try:
        while not task.done():
            if await request.is_disconnected():
                cancelled.set()
                break
            await asyncio.wait([task], timeout=.2)
        return await task
    finally:
        cancelled.set()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1500, compresslevel=2)
app.include_router(router)

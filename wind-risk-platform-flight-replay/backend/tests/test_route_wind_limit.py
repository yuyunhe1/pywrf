from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.departure_windows import evaluate_saved_route
from app.flight_replay import build_profile
from app.models import FlightProfileRequest, Thresholds
from app.route_service import risk_name
from app.temporal_plan_service import compute_temporal_plan
from test_native_wrf_time import native_dataset
from test_temporal_routing import BASE, request


@pytest.mark.parametrize("algorithm", ["astar", "lpa_star", "wa_lpa_star"])
def test_same_start_wind_can_be_blocked_or_allowed_without_reclassifying_it(algorithm):
    data = native_dataset(lambda minute, u, v: u.fill(8))
    def plan(limit):
        req = request(planner_type=algorithm, stop_on_first_feasible=True,
                      thresholds={"max_route_wind_speed_mps": limit}).model_copy(update={"end": (.01, 0.)})
        return compute_temporal_plan(req, data, [-.01, -.02, .06, .02], 20000)
    assert plan(8)["reason_code"] == "origin_wind_limit"
    result = plan(8.1)
    assert result["analysis"]["navigation_allowed"]
    assert result["analysis"]["samples"][0]["risk"] == "大于四级"


def test_arrival_checks_and_cached_windows_use_limit_below_fourth_band():
    def winds(minute, u, v):
        if minute == 10:
            u[:, -1] = 4
    data = native_dataset(winds)
    route = dict(route_id="limit-test", name="limit", source="wrf", level=data.level,
                 points=[(0., 0.), (.06, 0.)])
    for limit, allowed in ((4, False), (4.1, True), (4, False)):
        req = FlightProfileRequest(departure_at=BASE, average_ground_speed_mps=10,
                                   thresholds={"max_route_wind_speed_mps": limit})
        assert build_profile(route, req, data)["analysis"]["navigation_allowed"] is allowed
        windows = evaluate_saved_route(route, req, BASE, data)
        assert windows["wind_speed_limit_mps"] == limit
        assert (windows["current_departure"]["status"] == "allowed") is allowed
        assert evaluate_saved_route(route, req, BASE + timedelta(minutes=20), data)["current_departure"]["status"] == "allowed"


def test_limit_is_independent_and_old_clients_keep_their_previous_limit():
    assert Thresholds().max_route_wind_speed_mps == 7.9
    assert Thresholds(danger=9).max_route_wind_speed_mps == 9
    limits = Thresholds(max_route_wind_speed_mps=.5)
    assert risk_name(7.8, limits) == "四级风"
    for invalid in (0, -1, float("inf"), float("nan"), None):
        with pytest.raises(ValidationError):
            Thresholds(max_route_wind_speed_mps=invalid)

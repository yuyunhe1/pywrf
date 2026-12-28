from datetime import timedelta
from threading import Event
from time import monotonic

import pytest

from app.direction_pool import shutdown_direction_pool
from app.local_weather import LocalWeather, preserves_waypoints
from app.parallel_routing import ParallelPlanner
from app.planning_control import planning_scope
from app.route_options import build_strategy_cost_config
from app.segmented_routing import Forward, LocalKernel, SegmentedPlanner
from test_native_wrf_time import native_dataset
from test_temporal_routing import BASE, profile, request


DOMAIN = [0., -.02, .06, .02]


def make_planner(data, req, planner_class=SegmentedPlanner):
    weather = LocalWeather(data, req, build_strategy_cost_config(req.planning_strategy))
    return planner_class(weather, req.start, req.end, DOMAIN)


def start_frontier(planner, algorithm):
    planner.algorithm = algorithm
    planner.kernel = LocalKernel(algorithm)
    planner.accept = None
    planner.calibration_scores = {}
    planner.corridor.close()
    planner.corridor = None
    label = Forward(planner.graph.start, planner.start, planner.departure, 0., 0.)
    planner._offer_f(label)
    return label


def extend(planner, label, node):
    point = planner.graph.point(node)
    edge = planner.weather.edge(label.point, point)
    assert edge.allowed(label.stamp)
    return Forward(node, point, label.stamp + edge.duration,
                   label.cost + planner.weather.cost(edge, label.stamp),
                   label.distance + edge.distance_km, label)


@pytest.mark.parametrize('algorithm', ['astar', 'lpa_star', 'wa_lpa_star'])
def test_deep_search_prefers_near_goal_frontier_without_merging_arrival_times(algorithm):
    req = request().model_copy(update={'start': (.001, 0.), 'end': (.055, 0.)})
    planner = make_planner(native_dataset(), req)
    root = start_frontier(planner, algorithm)
    near_goal = (2, 4)
    earlier = extend(planner, root, near_goal)
    later = extend(planner, extend(planner, root, (1, 2)), near_goal)
    for label in (earlier, later):
        planner._offer_f(label)
    assert earlier.stamp < later.stamp
    assert set(planner.kernel.records) >= {planner._forward_key(earlier), planner._forward_key(later)}

    planner.deep_search_at = monotonic() - 1
    assert planner.expand_forward()
    used = planner.front_f[-1]
    assert used is earlier or used is later
    unused = later if used is earlier else earlier
    assert planner.kernel.records[planner._forward_key(unused)] is unused
    assert any(label.parent is used for label in planner.kernel.records.values())
    assert planner.stats['deep_search_pops'] == 1


def test_deep_search_keeps_cross_frame_limits_on_near_goal_tail():
    def strong_wind_at_destination(minute, u, _):
        if minute >= 10:
            u[:, 5:] = 12.

    req = request().model_copy(update={'start': (.001, 0.), 'end': (.055, 0.),
                                       'departure_at': BASE + timedelta(seconds=70)})
    data = native_dataset(strong_wind_at_destination)
    planner = make_planner(data, req)
    root = start_frontier(planner, 'wa_lpa_star')
    prefix = extend(planner, root, (2, 4))
    planner._offer_f(prefix)
    planner.deep_search_at = monotonic() - 1

    tail = planner.weather.edge(prefix.point, req.end)
    frame_change = BASE.timestamp() + 600
    assert prefix.stamp < frame_change < prefix.stamp + tail.duration
    assert tail.allowed(BASE.timestamp())
    assert not tail.allowed(prefix.stamp)
    for _ in range(12):
        if not planner.expand_forward():
            break

    assert planner.stats['deep_search_pops']
    assert planner.best is None
    assert not planner.forward_at.get(planner.graph.goal)
    assert profile(data, {'points': planner.prefix(prefix) + [req.end]}, req)['decision']['status'] == 'blocked'


def test_parallel_deep_search_respects_waypoints_and_uses_safe_full_route(monkeypatch):
    def restricting_direct_path(minute, u, _):
        if minute >= 10:
            u[2, 3] = 12.

    monkeypatch.setenv('ROUTE_PLAN_SEGMENTED_IMPROVEMENT_SECONDS', '1')
    points = [(.001, 0.), (.04, .01), (.059, 0.)]
    req = request().model_copy(update={'start': points[0], 'end': points[-1], 'required_waypoints': points,
                                       'departure_at': BASE + timedelta(minutes=5)})
    data = native_dataset(restricting_direct_path)
    planner = make_planner(data, req, ParallelPlanner)
    planner.deep_search_at = monotonic() - 1
    try:
        with planning_scope(monotonic() + 18, Event()):
            result = planner.search()
        assert preserves_waypoints(result['points'], points)
        assert profile(data, result, req)['decision']['status'] == 'allowed'
        assert result.get('deep_search_pops', 0) or result.get('deep_connection_attempts', 0)
    finally:
        shutdown_direction_pool()


@pytest.mark.parametrize('algorithm', ['astar', 'lpa_star', 'wa_lpa_star'])
def test_bounded_search_releases_indexes_and_verifies_an_indirect_suffix(algorithm):
    def wall(minute, u, _):
        u[2, 4] = 11.

    data = native_dataset(wall)
    req = request().model_copy(update={'start': (.001, 0.), 'end': (.059, 0.),
                                      'stop_on_first_feasible': True})
    planner = make_planner(data, req)
    root = start_frontier(planner, algorithm)
    near = extend(planner, root, (2, 3))
    assert not planner.weather.edge(near.point, req.end).allowed(near.stamp)
    planner._offer_f(near)
    checked = []

    def verify(candidate):
        assert not planner.kernel.records and not planner.forward_at
        assert candidate['points'][:2] == [root.point, near.point]
        assert profile(data, candidate, req)['decision']['status'] == 'allowed'
        checked.append(candidate)
        return candidate

    with planning_scope(monotonic() + 5, Event()):
        result = planner.bounded_suffix_search(planner.kernel.records.values(), verify, 128)
    assert checked and result['points'][-1] == req.end
    assert result['bounded_suffix_searches'] == 1
    assert result['deep_corridor_expanded'] > 0

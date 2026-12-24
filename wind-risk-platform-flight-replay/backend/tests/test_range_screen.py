"""Departure screening is advisory: the scalar flight certificate remains mandatory."""
from dataclasses import replace
from datetime import timedelta
from threading import Event
from time import monotonic
import math

import pytest
from app.departure_range import DepartureRangeWorkflow
from app.local_weather import LocalWeather
from app.planning_control import planning_scope
from app.range_screen import CorridorScreen, diverse_times
from app.range_evaluation import RouteRangeEvaluation
from app.temporal_plan_service import compute_temporal_plan
from test_departure_range import native, req
from test_temporal_routing import BASE, dataset


def screen(data, q):
    return CorridorScreen(data, q, q.departure_start_at.timestamp(), q.departure_end_at.timestamp())


def test_middle_low_wind_slot_wins_before_a_graph_attempt():
    data = native(lambda i,u,v: u.fill(1 if i == 2 else 6))
    q = req(compare_before_drawing=True, end=(.009,0.))
    candidates = []
    with planning_scope(monotonic()+3, Event()):
        flow = DepartureRangeWorkflow(q, data, lambda _:None, candidates.append, now=lambda:BASE)
        flow.screen_minutes(flow.start, flow.end, 1.)
    assert candidates and not flow.attempts
    winner = candidates[0]
    assert winner['max_contact_wind_speed_mps'] == 1.
    assert winner['flight_profile']['analysis']['navigation_allowed']
    assert winner['departure_at'].startswith('2026-11-03T00:20')
    assert winner['points'] == q.required_waypoints


def test_origin_wind_rejection_never_treats_missing_as_excessive():
    q = req(compare_before_drawing=True)
    for speed, blocked in [(10.,True), (math.nan,False)]:
        data = native(lambda i,u,v:u.fill(speed))
        changes = {}
        with planning_scope(monotonic()+3,Event()):
            flow = DepartureRangeWorkflow(q,data,changes.update,lambda _:pytest.fail('unsafe'),now=lambda:BASE)
            order = flow.screen_minutes(flow.start,flow.end,6.4)
        assert (order is None) == blocked
        assert (changes['stage']=='origin_blocked') == blocked


def test_delayed_destination_is_rank_only_not_a_departure_veto():
    def wind(i,u,v):
        if i < 7: u[:,-1]=11
    data=native(wind)
    q=req(departure_end_at=BASE+timedelta(minutes=10))
    gate=screen(data,q)
    options=gate.screen(q.required_waypoints)
    assert gate.anchor_delay(q.required_waypoints,660.)
    assert len(options)==11 and diverse_times({m.at:m for m in options})
    assert all(r.blocked for r in options)


def test_corner_and_required_waypoint_cannot_be_bypassed_by_a_fast_proposal():
    data=native(lambda i,u,v:u.__setitem__((2,3),10.))
    q=req(compare_before_drawing=True, start=(.02,0.), end=(.04,.02))
    rows=screen(data,q).screen(q.required_waypoints)
    assert rows and all(x.blocked for x in rows)
    with planning_scope(monotonic()+2,Event()):
        assert not compute_temporal_plan(q,data,[-1,-1,1,1],0,range_proposal=q.required_waypoints)
        q=req(compare_before_drawing=True, required_waypoints=[(.001,0.),(.03,.01),(.059,0.)])
        assert not compute_temporal_plan(q,native(),[-1,-1,1,1],0,range_proposal=[q.start,q.end])


@pytest.mark.parametrize('source', ['wrf', 'gfs'])
def test_every_minute_agrees_with_scalar_checks_and_window_material(source):
    def wind(i,u,v):
        u[:, 2] = (1, 4, 8.2, 6, 1)[i%5]
        v[2, 3] = (0, 6, 1, 0)[i%4]
    settings = dict(enabled=True,horizontal=dict(enabled=True, hard_constraint_enabled=True, hard_delta_wind_vector_ms=5.4))
    if source == 'wrf':
        data = native(wind,count=40)
        q = req(wind_shear=settings,average_ground_speed_mps=5.)
    else:
        data = replace(dataset(wind),source='gfs')
        q = req(source=source,start=(.01,0.),end=(.59,0.),average_ground_speed_mps=50.,wind_shear=settings)
    q.departure_start_at=BASE+timedelta(minutes=21)
    q.departure_end_at=BASE+timedelta(minutes=113)
    gate=screen(data,q)
    rows = gate.screen(q.required_waypoints)
    assert len(rows) == 93
    weather=LocalWeather(data,q,{},loading_mode='local')
    edge=weather.edge(q.start,q.end)
    for row in rows:
        assert (not row.blocked) == weather.allowed(edge,row.at,scalar=True)
        assert row.peak == pytest.approx(weather.contact_peak(q.required_waypoints,row.at))
    start,end=q.departure_start_at.timestamp(),q.departure_end_at.timestamp()
    ref=RouteRangeEvaluation(q.required_waypoints,data,q,start,end)
    limited=RouteRangeEvaluation(q.required_waypoints,data,q,start,end,current_at=BASE.timestamp())
    assert ref.best_minute(start) == limited.best_minute(start)
    assert ref.windows(7.5,BASE.timestamp()) == limited.windows(7.5,BASE.timestamp())


def test_disconnected_frames_stop_before_graph_but_never_bridge_missing_data(monkeypatch):
    from app.range_grid import reachable_minutes
    q = req(compare_before_drawing=True)
    blocked = native(lambda i, u, v: u.__setitem__((slice(None), 3), 10.))
    changes = {}
    with planning_scope(monotonic()+4, Event()):
        flow = DepartureRangeWorkflow(q, blocked, changes.update, lambda _:pytest.fail('unsafe'), now=lambda:BASE)
        monkeypatch.setattr(flow, 'attempt', lambda *_:pytest.fail('unreachable departure reached graph'))
        assert flow.run() is None
        assert changes['stage'] == 'range_blocked'
        for data in (replace(blocked, frames=blocked.frames[:1]+blocked.frames[2:]),
                     native(lambda i,u,v: u.__setitem__((slice(None),3), math.nan if i==1 else 10.))):
            gate = screen(data,q)
            gate.screen(q.required_waypoints)
            assert reachable_minutes(gate, q.required_waypoints, monotonic()+1)
            assert reachable_minutes(gate, q.required_waypoints, monotonic()-1) is None


def test_reachable_bound_retains_every_verified_minute_on_retimed_detours():
    from app.range_grid import reachable_minutes
    from app.grid_coverage import cell_visits
    import numpy as np
    rng = np.random.default_rng(77)
    for speed in (2., 5., 10., 40.):
        points = [(.001,0.), (.012,.011), (.025,.01), (.035,.015), (.049,0.), (.059,0.)]
        q = req(compare_before_drawing=True, required_waypoints=[points[0],points[2],points[-1]],
                average_ground_speed_mps=speed, departure_start_at=BASE+timedelta(minutes=3))
        data = native(lambda i,u,v:u.fill(11.))
        # Open only the cells the real aircraft visits, at their actual times.
        at = BASE.timestamp()+int(rng.integers(3,30))*60
        for visit in cell_visits(points, data.frames[0][1], speed):
            for k in range(int((at+visit.enter-BASE.timestamp())//600), int((at+visit.leave-BASE.timestamp())//600)+1):
                data.frames[k][1].u[visit.row, visit.col]=1.
        gate = screen(data,q)
        gate.screen(q.required_waypoints)
        possible = reachable_minutes(gate, q.required_waypoints, monotonic()+1)
        weather = LocalWeather(data,q,{},loading_mode='local')
        def accepted(stamp):
            for a,b in zip(points,points[1:]):
                edge = weather.edge(a,b)
                if not weather.allowed(edge,stamp,scalar=True): return False
                stamp += edge.duration
            return True
        valid = {stamp for stamp in gate.times if accepted(float(stamp))}
        assert at in valid and valid <= possible


def test_grid_probe_proposals_pass_independent_checks_and_keep_mandatory_pins():
    from app.range_grid import GridProbe
    from app.local_weather import preserves_waypoints
    data = native(lambda i,u,v:u.__setitem__((2,3),11.))
    q = req(compare_before_drawing=True, required_waypoints=[(.001,0.), (.011,0.), (.059,0.)])
    probe = GridProbe(LocalWeather(data,q,{},loading_mode='local'))
    with planning_scope(monotonic()+5, Event()):
        attempts = list(probe.propose(q.required_waypoints,BASE.timestamp(),monotonic()+2))
        assert attempts and all(preserves_waypoints(path,q.required_waypoints) for path in attempts)
        accepted = [compute_temporal_plan(q,data,[-1,-1,1,1],0,range_proposal=path) for path in attempts]
        assert any(r and r['analysis']['navigation_allowed'] for r in accepted)

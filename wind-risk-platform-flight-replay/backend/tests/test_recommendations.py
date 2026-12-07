from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import math
from threading import Barrier, Event
from time import monotonic, sleep

import pytest

from app import recommendations as module
from app.recommendations import Workflow, RecommendationJobManager, gains
from app.models import RecommendationJobRequest, FlightProfileRequest
from app.planning_control import planning_scope, checkpoint
from app.planning_control import PlanningTimedOut
from app.route_context import geometry_route
from app.flight_replay import build_profile
from app.local_weather import LocalWeather
from app.route_options import build_strategy_cost_config
from app.direction_pool import shutdown_direction_pool
from app.parallel_routing import ParallelPlanner
from test_temporal_routing import BASE, dataset, request


def job_request(**changes):
    values=request().model_dump()
    values.update(changes)
    return RecommendationJobRequest(**values)


def plan(req,data,points=None):
    route=geometry_route(points or [req.start,req.end],req.level,source=req.source)
    flight=build_profile(route,FlightProfileRequest(departure_at=req.departure_at,
        average_ground_speed_mps=req.average_ground_speed_mps,source=req.source,wind_shear=req.wind_shear),data)
    return dict(points=route['points'],analysis=flight['analysis'],flight_profile=flight,route_context=route,
        distance_km=flight['analysis']['total_distance_km'],departure_at=flight['departure_at'],arrival_at=flight['arrival_at'],
        source=req.source,level=req.level,dataset_id=data.dataset_id,objective_cost=100.,planner_type=req.planner_type,
        average_ground_speed_mps=req.average_ground_speed_mps)


def engine(req,data,updates,published):
    state={}
    def report(value):
        state.update(value)
        updates.append(dict(state))
    return Workflow(req,data,report,published.append,now=lambda:BASE)


@pytest.mark.parametrize('initial,budget', [(True,120), (False,60)])
def test_default_first_solution_deadline(monkeypatch, initial, budget):
    monkeypatch.delenv('ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS', raising=False)
    monkeypatch.delenv('ROUTE_PLAN_DEPARTURE_ATTEMPT_SECONDS', raising=False)
    clock = [1000.]
    monkeypatch.setattr(module, 'monotonic', lambda: clock[0])
    def search(*args, **kwargs):
        clock[0] += budget - .01
        checkpoint()
        clock[0] = 1000. + budget
        checkpoint()
        pytest.fail('Unconfirmed attempt ran past its deadline')
    monkeypatch.setattr(module, 'compute_temporal_plan', search)
    with planning_scope(monotonic()+5, Event()):
        work = engine(job_request(end=(.1,0)), dataset(), [], [])
        assert work.attempt(BASE, initial=initial) is None
    assert work.attempts[0]['status'] == 'unconfirmed'
    assert work.attempts[0]['elapsed_seconds'] == budget


def test_specified_budget_scales_by_flight_time_and_caps(monkeypatch):
    for key in ('ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS','ROUTE_PLAN_SPECIFIED_MAX_SECONDS'):
        monkeypatch.delenv(key, raising=False)
    # Endpoints alone are close, but the required detour adds nearly two hours.
    points=[(0.,0.),(.3,0.),(.01,0.)]
    q=job_request(start=points[0],end=points[-1],required_waypoints=points,average_ground_speed_mps=10)
    budget=module.specified_budget(q)
    assert 1.8*3600 < budget['min_flight_seconds'] < 1.9*3600
    assert budget['first_solution_budget_seconds']==math.ceil(budget['min_flight_seconds']/30)
    assert module.specified_budget(q.model_copy(update={'average_ground_speed_mps':50}))['first_solution_budget_seconds']==120
    assert module.specified_budget(job_request(end=(20.,0.)))['first_solution_budget_seconds']==600
    monkeypatch.setenv('ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS','15')
    assert module.specified_budget(q)['first_solution_budget_seconds']==15
    monkeypatch.setenv('ROUTE_PLAN_SPECIFIED_MAX_SECONDS','20')
    assert module.specified_budget(q)['first_solution_budget_seconds']==20


def test_long_route_keeps_original_departure_past_120s(monkeypatch):
    monkeypatch.setenv('ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS','120')
    monkeypatch.setenv('ROUTE_PLAN_SPECIFIED_MAX_SECONDS','600')
    clock=[monotonic()]
    monkeypatch.setattr(module,'monotonic',lambda:clock[0])
    q=job_request(average_ground_speed_mps=10)
    value=plan(q,dataset())
    def search(req, data, bbox, cells, publish, **kw):
        clock[0]+=150
        checkpoint()
        publish(value)
        return value
    monkeypatch.setattr(module,'compute_temporal_plan',search)
    with planning_scope(clock[0]+170, Event()):
        updates=[]; work=engine(q,dataset(),updates,[])
        assert work.run() is value
    assert len(work.attempts)==1 and updates[-1]['requested_status']=='allowed'
    assert work.attempts[0]['first_feasible_seconds']==150
    assert work.attempts[0]['first_solution_budget_seconds']==170


@pytest.mark.parametrize(('initial_result','reason','terminal'),[
    ({'route_status':'resource_limit','planning_diagnostics':{'attempts':[{'limit_type':'arrival_labels'}]}},
        'arrival_labels',None),
    ({'route_status':'no_feasible_route','reason_code':'origin_wind_limit'},'origin_wind_limit',None),
    ({'route_status':'data_insufficient','planning_message':'预报覆盖不足'},'data_insufficient','data_insufficient'),
    ({'route_status':'resource_limit','planning_diagnostics':{'attempts':[{'limit_type':'cgroup_memory'}]}},
        'cgroup_memory','resource_limit'),
])
def test_future_fallback_records_reason(monkeypatch,initial_result,reason,terminal):
    def search(req,data,bbox,cells,publish,**kw):
        if req.departure_at==BASE: return initial_result
        publish(plan(req,data))
        checkpoint()
    monkeypatch.setattr(module,'compute_temporal_plan',search)
    with planning_scope(monotonic()+5,Event()):
        updates=[];work=engine(job_request(),dataset(),updates,[])
        assert work.run() is None
    assert updates[-1]['requested_reason']==reason
    assert updates[-1]['requested_status']==('blocked' if reason=='origin_wind_limit' else 'unknown')
    if terminal:
        assert updates[-1]['stage']==terminal and len(work.attempts)==1
    else:
        assert len(work.attempts)>1 and any(row['stage']=='future_search' for row in updates)


def test_start_wind_limit_is_reported_from_the_actual_wind_check():
    data=dataset(lambda hour,u,v:u.fill(10.))
    with planning_scope(monotonic()+5,Event()):
        work=engine(job_request(),data,[],[])
        assert work.attempt(BASE,initial=True) is None
    assert work.attempts[0]['stop_reason']=='origin_wind_limit'


def test_memory_pressure_after_label_limit_prevents_future_submissions(monkeypatch):
    result={'route_status':'resource_limit','planning_diagnostics':{'attempts':[{'limit_type':'arrival_labels'}]}}
    monkeypatch.setattr(module,'compute_temporal_plan',lambda *a,**kw:result)
    monkeypatch.setattr(module,'memory_pressure',lambda:{'limit_type':'available_memory'})
    with planning_scope(monotonic()+5,Event()):
        updates=[];work=engine(job_request(),dataset(),updates,[])
        work.run()
    assert len(work.attempts)==1 and updates[-1]['stage']=='resource_limit'
    assert updates[-1]['requested_reason']=='arrival_labels'


def test_future_attempts_skip_expired_times_and_use_the_injected_clock(monkeypatch):
    tested=[]
    def search(req,*a,**kw):
        tested.append(req.departure_at)
        return {'route_status':'no_feasible_route','reason_code':'origin_wind_limit'}
    monkeypatch.setattr(module,'compute_temporal_plan',search)
    current=BASE+timedelta(minutes=70,seconds=1)
    with planning_scope(monotonic()+5,Event()):
        work=Workflow(job_request(),dataset(),lambda x:None,lambda x:None,now=lambda:current)
        work.run()
    assert tested[0]==BASE
    assert BASE+timedelta(hours=2) in tested[1:] and BASE+timedelta(minutes=80) in tested[1:]
    assert all(t>=current for t in tested[1:])
    assert all(t.timestamp()+work.specified_budget['min_flight_seconds']<=work.dataset.frames[-1][0] for t in tested)


def test_parent_deadline_stops_before_future_stage(monkeypatch):
    def search(*args,**kw):
        while True:
            checkpoint()
            sleep(.002)
    monkeypatch.setattr(module,'compute_temporal_plan',search)
    with pytest.raises(PlanningTimedOut),planning_scope(monotonic()+.15,Event()):
        updates=[]; work=engine(job_request(),dataset(),updates,[])
        work.run()
    assert len(work.attempts)==1 and work.attempts[0]['status']=='timed_out'
    assert all(u['stage']!='future_search' for u in updates)


def test_specified_timeout_releases_attempt_and_runs_hour_offsets_together(monkeypatch):
    monkeypatch.setenv('ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS','.2')
    barrier=Barrier(2); times=[]
    def compute(req,data,bbox,cells,publish,candidate_validator=None):
        offset=(req.departure_at-BASE).total_seconds()
        times.append(offset)
        if offset==0:
            while True: checkpoint(); sleep(.002)
        barrier.wait(timeout=3)
        publish(plan(req,data))
        checkpoint()
    monkeypatch.setattr(module,'compute_temporal_plan',compute)
    data=dataset();updates=[];published=[]
    with planning_scope(monotonic()+5,Event()):
        work=engine(job_request(),data,updates,published)
        work.run()
    assert times==[0,3600,7200]
    assert not published  # Future cards never become an official route.
    assert updates[-1]['recommendations']
    assert work.attempts[0]['status']=='unconfirmed'
    assert all(row['status']=='found' for row in work.attempts[1:])


def test_first_solution_removes_initial_limit_and_keeps_optimizing(monkeypatch):
    monkeypatch.setenv('ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS','.2')
    def compute(req,data,bbox,cells,publish,candidate_validator=None):
        value=plan(req,data);publish(value)
        sleep(.25);checkpoint()
        return value
    monkeypatch.setattr(module,'compute_temporal_plan',compute)
    updates=[];published=[]
    with planning_scope(monotonic()+3,Event()):
        work=engine(job_request(),dataset(),updates,published)
        assert work.run()['analysis']['navigation_allowed']
    assert len(work.attempts)==1 and published
    assert updates[-1]['requested_status']=='allowed'


def test_page_cleanup_keeps_only_scalar_first_attempt_statistics(monkeypatch):
    from app.planning_control import search_progress
    ready=Event()
    def search(req,data,bbox,cells,publish,candidate_validator=None):
        search_progress(dict(statistics={"forward_labels":19,"pending_connections":3,
            "weather":{"full_field_load_seconds":.2}}, forward=[{"points":[req.start,req.end]}]))
        ready.set()
        while True:
            checkpoint()
            sleep(.005)
    monkeypatch.setattr(module,"compute_temporal_plan",search)
    manager=RecommendationJobManager(workers=1,timeout_seconds=10)
    try:
        job=manager.submit_workflow(job_request(client_instance_id="stats",client_request_sequence=1),dataset())
        assert ready.wait(3)
        manager.cancel_client("stats",1,forget=True)
        manager.jobs[job["job_id"]].future.result(timeout=3)
        state=manager.snapshot(job["job_id"])
        summary=state["first_search_summary"]
        assert summary["status"]=="cancelled" and summary["forward_labels"]==19
        assert summary["pending_connections"]==3 and summary["preparation_seconds"]==.2
        assert all(isinstance(v,(int,float,str,type(None))) for v in summary.values())
        assert not {"start","end","points","client_instance_id","seed_routes"} & summary.keys()
        assert not state["result"] and not state["search_progress"] and not state["workflow"]["recommendations"]
    finally:
        manager.shutdown()


@pytest.mark.parametrize('change', ['replace', 'delete', 'add_frame', 'add_cycle'])
def test_revision_poll_sees_pinned_frame_and_batch_changes(tmp_path, monkeypatch, change):
    from app import wrf_cache_provider
    from app.weather_revision import planning_revision_check
    monkeypatch.setattr(wrf_cache_provider, 'cache_dir', lambda: tmp_path)
    folder = tmp_path / '2026112000'
    folder.mkdir()
    frame = folder / 'd02_m00010.npz'
    frame.write_bytes(b'one')
    check = planning_revision_check('wrf', [frame])
    (folder / 'downloading.part').write_bytes(b'temporary')
    assert check()
    if change == 'replace':
        import os
        before = frame.stat()
        frame.write_bytes(b'two')
        os.utime(frame, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
    elif change == 'delete':
        frame.unlink()
    elif change == 'add_frame':
        (folder / 'd02_m00020.npz').write_bytes(b'next')
    else:
        (tmp_path / '2026112006').mkdir()
    assert not check()


def test_detour_is_bounded_keeps_anchors_and_checks_delayed_suffix():
    def wind(hour,u,v):
        u[1,:]=.5
        u[:,6]=8 if hour==2 else 1
    data=dataset(wind)
    points=[(0.,0.),(.1,0.),(.5,0.),(.6,0.)]
    req=job_request(mode='fixed_route',points=points,segment_index=1,max_detour_ratio=.5)
    full=LocalWeather(data,req,build_strategy_cost_config(req.planning_strategy))
    with planning_scope(monotonic()+5,Event()):
        work=engine(req,data,[],[])
        segment_points=[(.1,0.),(.2,.1),(.4,.1),(.5,0.)]
        segment_req=req.model_copy(update={'start':points[1],'end':points[2],
            'departure_at':BASE+timedelta(seconds=full.edge(points[0],points[1]).duration)})
        segment=plan(segment_req,data,segment_points)
        assert segment['analysis']['navigation_allowed']
        assert full.route_cost(points)<math.inf
        assert work._full_detour(segment,BASE,full) is None
        safe=dataset(lambda hour,u,v: u.__setitem__((1,slice(None)),.5))
        safe_full=LocalWeather(safe,req,build_strategy_cost_config(req.planning_strategy))
        accepted=work.__class__(req,safe,lambda x:None,lambda x:None,now=lambda:BASE)._full_detour(segment,BASE,safe_full)
        assert accepted['points'][0]==points[0] and accepted['points'][-1]==points[-1]
        assert tuple(accepted['points'][1])==points[1] and tuple(accepted['points'][-2])==points[-2]
        too_long={**segment,'points':[(.1,0.),(.1,.2),(.5,.2),(.5,0.)]}
        assert work._full_detour(too_long,BASE,full) is None


def test_tiny_same_cell_detour_finishes_after_baseline_without_searching(monkeypatch):
    req=job_request(mode='fixed_route',points=[(.099,0),(.101,0)],segment_index=0,max_detour_ratio=.5)
    updates=[]
    with planning_scope(monotonic()+5,Event()):
        work=engine(req,dataset(),updates,[])
        monkeypatch.setattr(work,'attempt',lambda *a,**kw:pytest.fail('same-cell search must be skipped'))
        work.run()
    assert updates[-1]['stage']=='completed' and updates[-1]['detour_search_skipped']
    assert updates[-1]['baseline_windows']['departure_windows']
    assert not updates[-1]['recommendations']


def test_window_gains_measure_union_difference_and_unknown_never_claims_benefit():
    def ranges(*pairs):
        return {'coverage_incomplete':False,'departure_windows':[{'start':(BASE+timedelta(minutes=a)).isoformat(),
            'end':(BASE+timedelta(minutes=b)).isoformat()} for a,b in pairs]}
    before,after=ranges((60,90),(120,150)),ranges((30,90),(135,180))
    value=gains(before,after)
    assert value['earlier_minutes']==30
    assert value['gained_minutes']==60 and value['lost_minutes']==15 and value['net_minutes']==45
    assert value['improves']
    assert not gains({**before,'coverage_incomplete':True},after)['benefit_confirmed']


def test_owned_manager_completes_without_automatically_publishing_future_cards(monkeypatch):
    monkeypatch.setattr(module,'_current_utc',lambda:BASE)
    monkeypatch.setenv('ROUTE_PLAN_SPECIFIED_ATTEMPT_SECONDS','.2')
    def compute(req,data,bbox,cells,publish,candidate_validator=None):
        if req.departure_at==BASE:
            while True: checkpoint(); sleep(.002)
        publish(plan(req,data));checkpoint()
    monkeypatch.setattr(module,'compute_temporal_plan',compute)
    manager=RecommendationJobManager(workers=1,timeout_seconds=5)
    try:
        state=manager.submit_workflow(job_request(),dataset())
        end=monotonic()+4
        while state['status'] not in {'completed','failed'}:
            assert monotonic()<end
            sleep(.01);state=manager.snapshot(state['job_id'])
        assert state['status']=='completed',state
        assert state['workflow']['recommendations'] and not state['result']
        assert manager.snapshot(state['job_id'],since_workflow_revision=state['workflow_revision'])['workflow'] is None
    finally: manager.shutdown()


def test_different_departures_use_four_distinct_processes_with_overlap(monkeypatch):
    monkeypatch.setenv('ROUTE_PLAN_SEGMENTED_IMPROVEMENT_SECONDS','1')
    barrier=Barrier(2)
    data=dataset()
    def run(offset):
        req=request().model_copy(update={'departure_at':BASE+timedelta(minutes=offset)})
        weather=LocalWeather(data,req,build_strategy_cost_config(req.planning_strategy))
        barrier.wait(timeout=5)
        with planning_scope(monotonic()+20,Event()):
            return ParallelPlanner(weather,req.start,req.end,[-.1,-.3,.7,.3]).search()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b=list(pool.map(run,[0,10]))
        workers=[v['pid'] for result in [a,b] for v in result['direction_workers'].values()]
        assert len(set(workers))==4
        assert a['observed_parallel_overlap_seconds']>0 and b['observed_parallel_overlap_seconds']>0
    finally: shutdown_direction_pool()


def test_same_geometry_keeps_an_earlier_single_departure_certificate(monkeypatch):
    with planning_scope(monotonic()+5,Event()):
        work=engine(job_request(),dataset(),[],[])
        monkeypatch.setattr(work,'windows',lambda points: (_ for _ in ()).throw(PlanningTimedOut()))
        later=job_request(departure_at=BASE+timedelta(hours=2))
        earlier=job_request(departure_at=BASE+timedelta(hours=1))
        work.add_candidate(plan(later,work.dataset))
        work.add_candidate(plan(earlier,work.dataset))
    assert len(work.cards)==1
    card=next(iter(work.cards.values()))
    assert module.stamp(card['first_departure_at'])==earlier.departure_at.timestamp()
    assert len(card['verified_departures'])==2 and not card['windows']['departure_windows']


@pytest.mark.parametrize('action',['cancel','owner_loss','forecast'])
def test_recommendation_parent_stops_both_future_attempts_and_clears_old_progress(monkeypatch,action):
    monkeypatch.setattr(module,'_current_utc',lambda:BASE)
    monkeypatch.setenv('ROUTE_PLAN_DEPARTURE_ATTEMPT_SECONDS','5')
    ready=Barrier(3);stopped=[];valid=Event();valid.set()
    def compute(req,data,bbox,cells,publish,candidate_validator=None):
        if req.departure_at==BASE:
            return {'route_status':'no_feasible_route','reason_code':'origin_wind_limit'}
        ready.wait(3)
        try:
            while True: checkpoint();sleep(.005)
        finally: stopped.append(req.departure_at)
    monkeypatch.setattr(module,'compute_temporal_plan',compute)
    manager=RecommendationJobManager(workers=1,timeout_seconds=10,owner_timeout_seconds=.15,monitor_interval=.005)
    try:
        state=manager.submit_workflow(job_request(client_instance_id='owned'),dataset(),revision_check=valid.is_set)
        job=manager.jobs[state['job_id']]
        ready.wait(3)
        with planning_scope(monotonic()+2,Event()):
            manager._report(job,{'search_progress':{'corridors':[]}})
            manager._report(job,{'search_progress':None})
        assert job.search_progress is None
        began=monotonic()
        if action=='cancel': manager.cancel_job(job.job_id)
        elif action=='forecast': valid.clear()
        while not job.future.done():
            assert monotonic()-began<2
            sleep(.01)
        state=manager.snapshot(job.job_id)
        assert state['status']=='cancelled' and len(stopped)==2
        if action=='forecast': assert state['workflow']['stage']=='forecast_changed'
    finally: manager.shutdown()


def test_expired_single_certificate_is_not_advertised_as_a_future_window(monkeypatch):
    monkeypatch.setattr(module,'_current_utc',lambda:BASE)
    manager=RecommendationJobManager(workers=1,timeout_seconds=2)
    try:
        monkeypatch.setattr(Workflow,'run',lambda self:None)
        state=manager.submit_workflow(job_request(),dataset())
        job=manager.jobs[state['job_id']]
        while not job.future.done(): sleep(.005)
        card={'id':'same','plan':{'distance_km':1},'first_departure_at':BASE.isoformat(),
            'verified_departure_at':BASE.isoformat(),'verified_departures':[BASE.isoformat()],
            'windows':{'departure_windows':[],'coverage_incomplete':True}}
        job.workflow={'recommendations':[card]}
        monkeypatch.setattr(module,'_current_utc',lambda:BASE+timedelta(minutes=1))
        assert not manager.snapshot(job.job_id)['workflow']['recommendations']
    finally: manager.shutdown()


def test_gfs_recommendation_creation_pins_its_own_source_and_default_speed(monkeypatch):
    from dataclasses import replace
    from app import main
    from fastapi.testclient import TestClient
    data=replace(dataset(),source='gfs')
    monkeypatch.setattr(main,'prepare_temporal_request',lambda req:(req,data))
    monkeypatch.setattr(main.gfs_provider,'discover_files',lambda:[])
    accepted={}
    def submit(req,pinned,*args,**kwargs):
        accepted.update(source=pinned.source,speed=req.average_ground_speed_mps)
        return {'job_id':'gfs-workflow','status':'queued'}
    monkeypatch.setattr(main.recommendation_jobs,'submit_workflow',submit)
    response=TestClient(main.app).post('/api/route/recommendation/jobs',json={
        'start':[0,0],'end':[.6,0],'source':'gfs','level':'100m AGL','cycle':'2026-11-03 00:00 UTC'})
    assert response.status_code==202,response.text
    assert accepted=={'source':'gfs','speed':50}

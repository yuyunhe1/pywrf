from contextlib import nullcontext
from threading import Event

import pytest

from app import planning_control, recommendations, route_jobs
from app.models import FutureSearchDecision
from app.planning_control import checkpoint, search_progress
from app.route_jobs import AWAITING_FUTURE_CONFIRMATION
from test_recommendations import job_request, plan
from test_temporal_routing import BASE, dataset


@pytest.fixture
def scheduled_job(monkeypatch):
    clock = [1000.]
    for module in (planning_control, recommendations, route_jobs):
        monkeypatch.setattr(module, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(recommendations, '_current_utc', lambda: BASE)
    monkeypatch.setattr(recommendations, 'direction_lease', nullcontext)
    monkeypatch.setattr(recommendations, 'memory_pressure', lambda: None)
    manager = recommendations.RecommendationJobManager(
        workers=1, timeout_seconds=240, owner_timeout_seconds=240,
    )
    request = job_request(
        compare_before_drawing=True, require_future_confirmation=True,
        client_instance_id='deep-search-page', client_request_sequence=1,
    )
    forecast = dataset()

    def submit(compute):
        monkeypatch.setattr(recommendations, 'compute_temporal_plan', compute)
        job_id = manager.submit_workflow(request, forecast)['job_id']
        return manager.jobs[job_id]

    try:
        yield clock, manager, submit
    finally:
        manager.shutdown()


@pytest.mark.parametrize('preparation, normal_budget', [(8., 15.), (20., 25.)])
def test_estimated_budget_then_full_deep_minute_and_confirm_before_searching_later(
    scheduled_job, monkeypatch, preparation, normal_budget,
):
    clock, manager, submit = scheduled_job
    ready, release = Event(), Event()
    departures = []

    def compute(req, forecast, _bbox, _cells, _publish, **_options):
        departures.append(req.departure_at)
        if req.departure_at != BASE:
            return plan(req, forecast)
        clock[0] = 1000. + preparation
        search_progress(dict(estimated_search_seconds=4.1, preparation_seconds=preparation))
        ready.set()
        assert release.wait(4.)
        clock[0] = 1000. + normal_budget + 59.9
        checkpoint()
        clock[0] = 1000. + normal_budget + 60.
        checkpoint()
        pytest.fail('Search continued after the estimated budget plus 60 seconds')

    # Only one approved future attempt is needed to exercise the continuation.
    monkeypatch.setattr(
        recommendations.Workflow, 'future_departures', lambda work: [work.reference.timestamp() + 3600.],
    )
    job = submit(compute)
    try:
        assert ready.wait(4.)
        clock[0] = 1000. + normal_budget - .1
        state = manager.snapshot(job.job_id)
        summary = state['first_search_summary']
        assert summary['status'] == 'searching'
        assert summary['estimated_budget_seconds'] == normal_budget
        assert summary['first_solution_budget_seconds'] == normal_budget + 60.
        assert summary['search_elapsed_seconds'] == pytest.approx(normal_budget - .1)

        clock[0] = 1000. + normal_budget
        state = manager.snapshot(job.job_id)
        summary = state['first_search_summary']
        assert state['status'] == 'running'
        assert summary['status'] == 'deep_search'
        assert summary['deep_search_remaining_seconds'] == 60.
        assert state['message'] == '风速太大，正在深度搜索'
        assert 'confirmation_id' not in state['workflow']
    finally:
        release.set()

    # Passing the deadline and releasing the worker require no browser poll.
    job.future.result(timeout=4.)
    assert job.status == AWAITING_FUTURE_CONFIRMATION
    state = manager.snapshot(job.job_id)
    assert state['workflow']['requested_reason'] == 'deep_search_deadline'
    assert not state['feasible']
    assert departures == [BASE]
    manager.decide_future_search(job.job_id, FutureSearchDecision(
        confirmation_id=state['workflow']['confirmation_id'], continue_search=True,
    ), owner='deep-search-page:1')
    job.future.result(timeout=4.)
    assert len(departures) == 2 and departures[1] > BASE
    assert manager.snapshot(job.job_id)['workflow']['recommendations']


def test_verified_route_at_end_of_deep_search_gets_full_five_second_comparison(scheduled_job):
    clock, manager, submit = scheduled_job
    ready, release = Event(), Event()
    departures = []

    def compute(req, forecast, _bbox, _cells, publish, **_options):
        departures.append(req.departure_at)
        search_progress(dict(estimated_search_seconds=4.1, preparation_seconds=0.))
        clock[0] = 1074.5
        search_progress(dict(statistics={'forward_expanded': 42}))
        publish(plan(req, forecast))
        ready.set()
        assert release.wait(4.)
        clock[0] = 1079.4
        checkpoint()
        improved = {**plan(req, forecast), 'objective_cost': 90.}
        publish(improved)
        clock[0] = 1079.5
        checkpoint()
        pytest.fail('Search continued after comparing the verified route for five seconds')

    job = submit(compute)
    try:
        assert ready.wait(4.)
        state = manager.snapshot(job.job_id)
        assert state['feasible']
        assert state['first_search_summary']['status'] == 'found'
        assert state['first_search_summary']['first_feasible_seconds'] == 74.5
        assert state['comparison_remaining_seconds'] == 5.
    finally:
        release.set()

    job.future.result(timeout=4.)
    state = manager.snapshot(job.job_id)
    assert state['status'] == 'completed'
    assert state['result']['objective_cost'] == 90.
    assert state['result']['planning_termination'] == 'comparison_complete'
    assert 'confirmation_id' not in state['workflow']
    assert departures == [BASE]


@pytest.mark.parametrize('interruption', ['cancelled', 'data_insufficient'])
def test_cancel_or_missing_weather_does_not_offer_future_search(scheduled_job, interruption):
    clock, manager, submit = scheduled_job
    ready, release = Event(), Event()

    def compute(req, forecast, _bbox, _cells, publish, **_options):
        if interruption == 'data_insufficient':
            return {'route_status': 'data_insufficient', 'planning_message': '缺少完整预报'}
        search_progress(dict(estimated_search_seconds=4.1, preparation_seconds=0.))
        clock[0] = 1015.
        ready.set()
        assert release.wait(4.)
        checkpoint()
        pytest.fail('Cancelled search was not interrupted')

    job = submit(compute)
    if interruption == 'cancelled':
        try:
            assert ready.wait(4.)
            manager.cancel_job(job.job_id)
        finally:
            release.set()
    job.future.result(timeout=4.)
    state = manager.snapshot(job.job_id)
    assert state['workflow']['stage'] == interruption
    assert 'confirmation_id' not in state['workflow']
    assert not state['feasible']
    assert '风速太大' not in state['message']

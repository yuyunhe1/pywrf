from threading import Event
from time import monotonic

import pytest

from app import recommendations, route_jobs
from app.local_weather import LocalWeather
from app.planning_control import checkpoint
from app.route_options import build_strategy_cost_config
from app.search_estimate import forecast_search_seconds, search_seconds
from test_recommendations import job_request, plan
from test_temporal_routing import BASE, dataset


def test_cutoff_uses_first_verification_without_polling_or_display_ack(monkeypatch):
    monkeypatch.setattr(recommendations, '_current_utc', lambda: BASE)
    clock = [monotonic()]
    monkeypatch.setattr(route_jobs, 'monotonic', lambda: clock[0])
    first, resume, better, release = (Event() for _ in range(4))

    def compute(req, data, bbox, cells, publish, candidate_validator=None):
        publish(plan(req, data))
        first.set()
        assert resume.wait(4)
        clock[0] += 4.9
        publish({**plan(req, data, [req.start, (.2, .1), req.end]), 'objective_cost': 80.})
        better.set()
        assert release.wait(4)
        clock[0] += .11
        checkpoint()
        pytest.fail('should stop even if the page never polls again')

    monkeypatch.setattr(recommendations, 'compute_temporal_plan', compute)
    manager = recommendations.RecommendationJobManager(workers=1, timeout_seconds=20)
    try:
        req = job_request(optimize_during_display=True, compare_before_drawing=True)
        jid = manager.submit_workflow(req, dataset())['job_id']
        assert first.wait(4)
        a = manager.snapshot(jid, 0)
        assert a['result']['objective_cost'] == 100 and a['comparison_remaining_seconds'] == 5
        resume.set()
        assert better.wait(4)
        b = manager.snapshot(jid, a['revision'])
        assert b['comparison_remaining_seconds'] == pytest.approx(.1)
        assert b['result'] is None and 'display_updates' not in b
        release.set()
        manager.jobs[jid].future.result(timeout=4)
        c = manager.snapshot(jid, b['revision'])
        assert c['status'] == c['workflow']['stage'] == 'completed'
        assert c['revision'] > b['revision'] and c['result']['objective_cost'] == 80
        assert c['comparison_remaining_seconds'] == 0 and c['finish_requested']
        assert c['result']['planning_termination'] == 'comparison_complete'
        assert not manager.jobs[jid].cancel.is_set()
    finally:
        release.set(); resume.set(); manager.shutdown()


def test_display_estimate_uses_arrival_wind_and_limit_without_extra_forecast_reads():
    def storm(hour, u, v):
        if hour == 1:
            u[:, -2:] = 10.

    req = job_request()
    weather = LocalWeather(dataset(storm), req, build_strategy_cost_config(req.planning_strategy), loading_mode='full')
    before = dict(weather.stats)
    # Arrival inside the high-wind frame is harder than travelling after it.
    pressure = forecast_search_seconds(weather, BASE.timestamp(), 3600, 36.)
    clear = forecast_search_seconds(weather, BASE.timestamp() + 7200, 3600, 36.)
    req.thresholds.max_route_wind_speed_mps = 16.
    assert forecast_search_seconds(weather, BASE.timestamp(), 3600, 36.) == clear
    assert pressure > 3 > clear
    assert weather.stats == before
    assert search_seconds(120, 12000, 'wrf') > search_seconds(120, 2400, 'gfs')
    assert search_seconds(35, 7000, 'wrf') > search_seconds(35, 3500, 'wrf')


def test_range_freezes_all_cards_at_ten_seconds_even_if_winner_does_not_change(monkeypatch):
    from app import departure_range
    from test_departure_range import checked_plan, native, req

    monkeypatch.setattr(recommendations, '_current_utc', lambda: BASE)
    monkeypatch.setattr(departure_range, '_current_utc', lambda: BASE)
    clock = [monotonic()]
    monkeypatch.setattr(route_jobs, 'monotonic', lambda: clock[0])
    ready, release = Event(), Event()

    def compare(self):
        q = self.request.model_copy(update={'departure_at': BASE})
        self.report({'estimated_search_seconds': 5.})
        self.register(checked_plan(q, self.dataset))
        for shift in (.001, .003):
            clock[0] += 4.9
            self.register(checked_plan(q, self.dataset, [q.start, (.03, shift), q.end]))
        ready.set()
        assert release.wait(4)
        clock[0] += .21
        self.register(checked_plan(q, self.dataset, [q.start, (.03, .0001), q.end]))
        pytest.fail('late route should not be admitted')

    monkeypatch.setattr(departure_range.DepartureRangeWorkflow, 'run', compare)
    manager = recommendations.RecommendationJobManager(workers=1, timeout_seconds=30)
    try:
        jid = manager.submit_workflow(req(compare_before_drawing=True), native())['job_id']
        assert ready.wait(4)
        state = manager.snapshot(jid)
        assert state['comparison_remaining_seconds'] == pytest.approx(.2)
        assert state['first_search_summary']['estimated_search_seconds'] == 5.
        assert manager.snapshot(jid, state['revision'])['workflow'] is None
        release.set()
        manager.jobs[jid].future.result(timeout=4)
        final = manager.snapshot(jid, state['revision'])
        result, workflow = final['result'], final['workflow']
        assert final['status'] == workflow['stage'] == 'completed'
        assert result['range_comparison_complete'] and workflow['range_comparison_complete']
        assert result['selection_revision'] == workflow['selection_revision'] == 3
        cards = workflow['recommendations']
        assert len(cards) == 3 and cards[0]['plan']['points'] == result['points']
        assert all(c['selection_revision'] == 3 for c in cards)
    finally:
        release.set(); manager.shutdown()

from dataclasses import replace
from threading import Event
from time import monotonic, sleep

from fastapi.testclient import TestClient
import pytest

from app import candidate_previews, main, recommendations
from app.candidate_previews import CandidatePreviews
from app.local_weather import LocalWeather
from app.planning_control import checkpoint
from app.recommendations import RecommendationJobManager
from app.route_options import build_strategy_cost_config
from app.segmented_routing import SegmentedPlanner
from app.wrf_native_schema import NATIVE_WRF_TIME_MODEL
from test_recommendations import job_request
from test_temporal_routing import BASE, START, END, dataset, request


def detour(lat):
    return [START, (.12, lat), (.48, lat), END]


def previews(data, **options):
    req = request().model_copy(update=options)
    return CandidatePreviews(LocalWeather(data, req, build_strategy_cost_config(req.planning_strategy)))


@pytest.mark.parametrize('strategy, expected, basis', [
    ('wind_avoidance', [2, 0, 4], ['wind'] * 3),
    ('distance_priority', [0, 1, 2], ['distance'] * 3),
    ('balanced', [2, 0, 1], ['wind', 'wind', 'distance']),
])
def test_rankings_choose_distinct_routes_by_the_requested_metric(strategy, expected, basis):
    def row_winds(hour, u, v):
        u[:, 2:5] = [[5], [9], [2], [1], [3]]

    routes = [[START, END], detour(.06), detour(-.09), detour(.16), detour(-.18)]
    board = previews(dataset(row_winds), planning_strategy=strategy)
    for index in [3, 1, 4, 2, 0]:
        board.consider(routes[index])
    assert [item['points'] for item in board.cards] == [routes[index] for index in expected]
    assert [item['basis'] for item in board.cards] == basis
    assert len({item['id'] for item in board.cards}) == 3
    assert all(item['flight_duration_seconds'] == pytest.approx(item['distance_km'] * 100) for item in board.cards)


def test_corner_touches_count_for_peak_and_horizontal_shear():
    def windy_corner(hour, u, v):
        u[1, 0] = 12  # Touches the route only at (.05, .05).

    board = previews(dataset(windy_corner), planning_strategy='wind_avoidance')
    board.consider([START, (.1, .1)])
    (card,) = board.cards
    assert card['max_wind_speed_mps'] == 12
    assert card['max_horizontal_wind_shear_mps'] == 11


def test_native_boundary_and_missing_or_unreadable_wind_keep_metrics_honest(monkeypatch):
    def wind(step, u, v):
        u[:] = 9 if step == 1 else 1

    initial = dataset(wind, hours=range(3))
    frames = tuple((BASE.timestamp() + step * 600, replace(grid, wind_time_model=NATIVE_WRF_TIME_MODEL))
                   for step, (_, grid) in enumerate(initial.frames))
    native = replace(initial, frames=frames, coverage_end=frames[-1][0])
    start = BASE.replace(minute=5)
    options = dict(departure_at=start, planning_strategy='distance_priority')
    route = [(0., 0.), (.04, 0.)]
    board = previews(native, **options)
    board.consider(route)
    assert board.cards[0]['max_wind_speed_mps'] == 9

    missing = previews(replace(native, frames=(frames[0], frames[2])), **options)
    missing.consider(route)
    assert missing.cards[0]['max_wind_speed_mps'] is None
    assert missing.cards[0]['max_horizontal_wind_shear_mps'] is None
    assert missing.cards[0]['distance_km'] > 0

    def broken_read(*args):
        raise OSError('fixture frame read interrupted')

    monkeypatch.setattr(candidate_previews, 'cell_vector', broken_read)
    unreadable = previews(native, **options)
    unreadable.consider(route)
    assert unreadable.cards[0]['max_wind_speed_mps'] is None
    assert unreadable.weather.stats['missing_cell_vectors'] == 0
    calm = previews(native, departure_at=start, planning_strategy='wind_avoidance')
    calm.consider(route)
    assert calm.cards == ()


def test_running_recommendation_api_publishes_previews_separately_and_clears_them_on_acceptance(monkeypatch):
    def wind(hour, u, v):
        u[2, 3] = 12

    data = dataset(wind)
    manager = RecommendationJobManager(workers=1, timeout_seconds=15)
    rejected_recorded, continue_search = Event(), Event()
    monkeypatch.setenv('ROUTE_PLAN_DIRECTION_PROCESSES', '0')
    monkeypatch.setattr(main, 'recommendation_jobs', manager)
    monkeypatch.setattr(main, 'prepare_temporal_request', lambda req: (req, data))
    monkeypatch.setattr(main.wrf_cache_provider, 'records_for_cycle', lambda _: [])
    monkeypatch.setattr(main, 'planning_revision_check', lambda *_: lambda: True)
    monkeypatch.setattr(recommendations, '_current_utc', lambda: BASE)

    def paced_search(self, algorithm, accept):
        self.accept, self.algorithm = accept, algorithm
        self._candidate([START, END], 'early_temporal_connection')
        self.progress(force=True)
        rejected_recorded.set()
        while not continue_search.wait(.01):
            checkpoint()
        self._candidate(detour(.16), 'forward_goal')
        assert self.best
        return self.best

    monkeypatch.setattr(SegmentedPlanner, 'search', paced_search)
    client = TestClient(main.app)
    try:
        req = job_request(include_candidate_previews=True, planning_strategy='wind_avoidance')
        created = client.post('/api/route/recommendation/jobs', json=req.model_dump(mode='json'))
        assert created.status_code == 202, created.text
        url = '/api/route/recommendation/jobs/' + created.json()['job_id']
        assert rejected_recorded.wait(5)
        running = client.get(url).json()
        assert running['workflow']['stage'] == 'specified_search'
        assert running['status'] == 'running'
        assert not running['feasible'] and running['result'] is None and running['revision'] == 0
        (candidate,) = running['search_progress']['candidate_previews']
        assert candidate['max_wind_speed_mps'] == 12
        assert candidate['points'] == [list(point) for point in (START, END)]
        assert running['search_progress']['statistics']['validation_submissions'] == 1
        unchanged = client.get(url, params={'since_progress_revision': running['progress_revision']}).json()
        assert unchanged['search_progress'] is None

        continue_search.set()
        deadline = monotonic() + 5
        while not (complete := client.get(url).json())['compute_finished']:
            assert monotonic() < deadline, complete
            sleep(.01)
        assert complete['feasible'] and complete['result']['analysis']['navigation_allowed']
        assert complete['result']['points'] != candidate['points']
        assert complete['progress_revision'] > running['progress_revision']
        assert complete['search_progress'] is None
    finally:
        continue_search.set()
        manager.shutdown()

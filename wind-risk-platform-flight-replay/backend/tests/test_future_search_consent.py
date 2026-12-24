from datetime import timedelta
from time import monotonic, sleep

from fastapi.testclient import TestClient
import pytest

from app import main, recommendations
from app.planning_clients import PlanningClients
from app.planning_control import PlanningCancelled
from app.recommendations import RecommendationJobManager
from app.route_jobs import AWAITING_FUTURE_CONFIRMATION, POLL_OWNER_HEADER
from test_recommendations import job_request, plan
from test_temporal_routing import BASE, dataset


@pytest.fixture
def harness(monkeypatch):
    manager = RecommendationJobManager(workers=1, timeout_seconds=10)
    forecast = dataset()
    attempted = []
    current_revision = [True]
    monkeypatch.setattr(main, 'recommendation_jobs', manager)
    monkeypatch.setattr(main, 'planning_clients', PlanningClients(manager))
    monkeypatch.setattr(main, 'prepare_temporal_request', lambda req: (req, forecast))
    monkeypatch.setattr(main.wrf_cache_provider, 'records_for_cycle', lambda _: [])
    monkeypatch.setattr(main, 'planning_revision_check', lambda *_: lambda: current_revision[0])
    monkeypatch.setattr(recommendations, '_current_utc', lambda: BASE)
    monkeypatch.setattr(recommendations, 'memory_pressure', lambda: None)
    client = TestClient(main.app)

    def initial_fails(initial):
        def compute(req, data, _bbox, _cells, _publish, **kwargs):
            assert data is forecast
            attempted.append((req.client_instance_id, req.departure_at))
            if req.client_instance_id == 'another-page' or req.departure_at != BASE:
                # A different page and the approved continuation can both solve.
                return plan(req, data)
            if initial is None:
                raise PlanningCancelled()
            return initial
        monkeypatch.setattr(recommendations, 'compute_temporal_plan', compute)

    def start(**changes):
        parameters = dict(client_instance_id='creating-page', client_request_sequence=1,
                          require_future_confirmation=True)
        response = client.post('/api/route/recommendation/jobs',
            json=job_request(**{**parameters, **changes}).model_dump(mode='json'))
        assert response.status_code == 202, response.text
        return '/api/route/recommendation/jobs/' + response.json()['job_id']

    try:
        yield client, start, initial_fails, attempted, current_revision
    finally:
        manager.shutdown()


def settled(client, url):
    until = monotonic() + 4
    while not (state := client.get(url).json())['compute_finished']:
        assert monotonic() < until, state
        sleep(.01)
    return state


@pytest.mark.parametrize('initial, reason', [
    ({'route_status':'no_feasible_route','reason_code':'origin_wind_limit'}, 'origin_wind_limit'),
    (None, 'first_solution_deadline'),
    ({'route_status':'resource_limit','planning_diagnostics':{'attempts':[{'limit_type':'arrival_labels'}]}}, 'arrival_labels'),
    ({'route_status':'no_feasible_route','planning_diagnostics':{'attempts':[{'limit_type':'exhausted_graph'}]}}, 'exhausted_graph'),
    ({'route_status':'quality_unconfirmed'}, 'quality_unconfirmed'),
])
def test_all_search_fallback_reasons_wait_without_spawning_future_attempts(harness, initial, reason):
    client, start, set_initial, attempted, _ = harness
    set_initial(initial)
    path = start()
    state = settled(client, path)
    assert state['status'] == AWAITING_FUTURE_CONFIRMATION
    assert state['workflow']['requested_reason'] == reason
    assert state['workflow']['requested_reason_message']
    assert not state['feasible'] and not state['has_result']
    assert state['search_progress'] is None
    assert attempted == [('creating-page', BASE)]
    assert settled(client, start(client_instance_id='another-page'))['feasible']
    assert attempted == [('creating-page', BASE), ('another-page', BASE)]


def test_only_the_creating_page_can_continue_once_on_the_same_snapshot(harness):
    client, start, set_initial, attempted, _ = harness
    set_initial({'route_status':'no_feasible_route','reason_code':'origin_wind_limit'})
    path = start()
    state = settled(client, path)
    decision = dict(confirmation_id=state['workflow']['confirmation_id'], continue_search=True)
    endpoint = path+'/future-decision'
    assert client.post(endpoint, json=decision, headers={POLL_OWNER_HEADER:'other:1'}).status_code == 403
    assert client.post(endpoint, json={**decision,'confirmation_id':'0'*32},
                       headers={POLL_OWNER_HEADER:'creating-page:1'}).status_code == 409
    assert attempted == [('creating-page', BASE)]
    creator = {POLL_OWNER_HEADER:'creating-page:1'}
    approved = client.post(endpoint, json=decision, headers=creator)
    assert approved.status_code == 202
    assert approved.json()['workflow']['continue_future_search'] is True
    end = settled(client, path)
    assert end['workflow']['recommendations']
    assert end['workflow']['attempts'][0]['departure_at'] == BASE.isoformat()
    assert end['workflow']['dataset_id'] == state['workflow']['dataset_id']
    assert ('creating-page', BASE + timedelta(hours=1)) in attempted
    before = attempted.copy()
    assert client.post(endpoint, json=decision, headers=creator).status_code == 202
    assert client.post(endpoint, json={**decision,'continue_search':False}, headers=creator).status_code == 409
    assert attempted == before


@pytest.mark.parametrize('action', ['decline', 'cancel', 'forecast_changes'])
def test_declined_or_stale_offer_cannot_start_a_future_search(harness, action):
    client, start, set_initial, attempted, current_revision = harness
    set_initial({'route_status':'no_feasible_route'})
    path = start()
    offer = settled(client, path)['workflow']
    body = dict(confirmation_id=offer['confirmation_id'], continue_search=action!='decline')
    if action == 'cancel':
        assert client.delete(path).json()['status'] == 'cancelled'
    elif action == 'forecast_changes':
        current_revision[0] = False
    response = client.post(path+'/future-decision', json=body, headers={POLL_OWNER_HEADER:'creating-page:1'})
    if action == 'decline':
        assert response.status_code == 202 and response.json()['workflow']['stage'] == 'future_declined'
    else:
        assert response.status_code == 409
    assert attempted == [('creating-page', BASE)]


@pytest.mark.parametrize('initial, stage', [
    ({'route_status':'data_insufficient'}, 'data_insufficient'),
    ({'route_status':'resource_limit','planning_diagnostics':{'attempts':[{'limit_type':'cgroup_memory'}]}}, 'resource_limit'),
])
def test_missing_data_and_memory_limits_keep_their_own_status(harness, initial, stage):
    client, start, set_initial, attempted, _ = harness
    set_initial(initial)
    state = settled(client, start())
    assert state['workflow']['stage'] == stage and 'confirmation_id' not in state['workflow']
    assert attempted == [('creating-page', BASE)]

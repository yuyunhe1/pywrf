from datetime import timedelta

import pytest

from app.local_weather import LocalWeather
from app.route_options import build_strategy_cost_config
from app.search_estimate import forecast_search_seconds, range_seconds, search_seconds
from test_recommendations import job_request
from test_temporal_routing import BASE, dataset


def make_weather(wind_ratio, mode='specified_time'):
    settings = {}
    if mode == 'departure_range':
        settings.update(departure_start_at=BASE, departure_end_at=BASE + timedelta(hours=1))
    request = job_request(mode=mode, **settings)
    limit = request.thresholds.max_route_wind_speed_mps
    forecast = dataset(lambda hour, u, v: u.fill(wind_ratio * limit))
    return LocalWeather(
        forecast, request, build_strategy_cost_config(request.planning_strategy), loading_mode='full',
    )


@pytest.mark.parametrize('ratio', [.55, .9, 1.25])
@pytest.mark.parametrize('flight_seconds', [2400., 4800.])
def test_wind_margin_applies_to_specified_departure_without_extra_weather_reads(ratio, flight_seconds):
    weather = make_weather(ratio)
    before = dict(weather.stats)
    distance = flight_seconds / 100
    old_estimate = search_seconds(
        distance, flight_seconds, 'wrf', peak=ratio, mean=ratio, endpoint=ratio,
        blocked=float(ratio >= 1), nearby=float(ratio >= 1),
    )
    estimate = forecast_search_seconds(weather, BASE.timestamp(), flight_seconds, distance)
    if ratio <= .8:
        assert estimate == old_estimate
    else:
        assert estimate > old_estimate
        assert estimate - old_estimate <= 22.5
    assert weather.stats == before


def test_extreme_wind_estimate_still_has_its_ninety_second_cap():
    assert forecast_search_seconds(make_weather(50), BASE.timestamp(), 4800., 48.) == 90.


def test_departure_range_estimate_keeps_its_existing_wind_allowance():
    weather = make_weather(1.25, mode='departure_range')
    expected_sample = search_seconds(
        48., 4800., 'wrf', peak=1.25, mean=1.25, endpoint=1.25, blocked=1., nearby=1.,
    )
    assert forecast_search_seconds(weather, BASE.timestamp(), 4800., 48.) == range_seconds(
        weather.request, 48., [expected_sample] * 3,
    )

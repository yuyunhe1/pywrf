"""Lightweight estimate of the time to a first verified route."""
import math

from .grid_coverage import point_cells
from .route_service import haversine_km
from .wrf_timeline import bracket


def search_seconds(distance_km, flight_seconds, source, *, peak=0., blocked=0.,
                   endpoint=0., nearby=0., mean=0.):
    # See SPECIFIED_PROGRESS.md for the original estimate calibration.
    # Normalize by both geography and ten-minute legs, including custom speeds.
    span = distance_km / (30 if source == 'gfs' else 6)
    legs = min(120., (flight_seconds / 600 + span) / 2)
    base = .45 + .08 * legs + .32 * max(0., legs - 5)
    exposure = 2.6 * max(0., mean - .60) + 2.0 * max(0., endpoint - .75)
    if peak >= 1:
        exposure += 2.2 + min(2., peak - 1) + 6 * blocked
    # The slowest cases had a hard barrier close to a departure or arrival.
    return round(min(90., base + exposure + 8 * nearby + 9 * blocked * nearby), 2)


def range_seconds(req, distance_km, samples=()):
    """Two time seeds run concurrently. A low-wind slot can avoid a hard detour."""
    base = search_seconds(distance_km, distance_km * 1000 / req.average_ground_speed_mps, req.source)
    # The range experiment included 32 routes with an intermediate waypoint.
    cost = .25 + .20 * min(6, max(0, len(req.required_waypoints) - 2))
    if samples:
        base = .55 * min(samples) + .30 * (sum(samples) / len(samples)) + .15 * max(samples)
    return round(min(90., cost + base), 2)


def _probes(points):
    """Sample the ordered polyline at constant travel-distance increments."""
    lengths = [haversine_km(a, b) for a, b in zip(points, points[1:])]
    length = sum(lengths)
    j, start = 0, 0.
    for index in range(13):
        d = length * index / 12
        while j < len(lengths) - 1 and start + lengths[j] <= d:
            start += lengths[j]
            j += 1
        t = min(1., (d - start) / lengths[j]) if lengths[j] else 0.
        yield tuple(a + (b - a) * t for a, b in zip(points[j], points[j + 1]))


def forecast_search_seconds(weather, departure, flight_seconds, distance_km):
    """13 timed probes plus 8 neighbours at either end; never request extra data."""
    req = weather.request
    fallback = search_seconds(distance_km, flight_seconds, req.source)
    ranged = getattr(req, 'mode', None) == 'departure_range'
    if weather.loading_mode != 'full':
        return range_seconds(req, distance_km) if ranged else fallback
    cells = [point_cells(weather.grid, p, weather.axes)
             for p in _probes(req.required_waypoints or [req.start, req.end])]
    if not ranged:
        return _estimate_at(weather, departure, flight_seconds, distance_km, cells) or fallback
    lo = max(req.departure_start_at.timestamp(), weather.dataset.coverage_start)
    hi = min(req.departure_end_at.timestamp(), weather.dataset.coverage_end - flight_seconds)
    samples = [_estimate_at(weather, at, flight_seconds, distance_km, cells)
               for at in sorted({lo, (lo + hi) / 2, hi})]
    return range_seconds(req, distance_km, [v for v in samples if v is not None])


def _estimate_at(weather, departure, flight_seconds, distance_km, probes):
    req = weather.request
    grid = weather.grid
    limit = req.thresholds.max_route_wind_speed_mps
    line, near = [], []
    for index, cells in enumerate(probes):
        t = index / 12
        pair = bracket(weather.dataset, departure + flight_seconds * t)
        if not cells or not pair:
            return None
        left, right, weight = pair
        u, v = weather.full_fields[left.valid_time]
        u1, v1 = weather.full_fields[right.valid_time]

        def ratio(y, x):
            a, b = float(u[y, x]), float(v[y, x])
            if weight:
                a += weight * (float(u1[y, x]) - a)
                b += weight * (float(v1[y, x]) - b)
            return math.hypot(a, b) / limit

        line.append(max(ratio(row, col) for row, col in cells))
        if index in (0, 12):
            row, col = cells[0]
            patch = [ratio(y, x) for y in range(max(0, row - 1), min(len(grid.lats), row + 2))
                     for x in range(max(0, col - 1), min(len(grid.lons), col + 2)) if (y, x) != (row, col)]
            near.append((sum(s >= 1 for s in patch) + (line[-1] >= 1)) / (len(patch) + 1))
    if not all(math.isfinite(k) for k in line):
        return None
    blocked = sum(ratio >= 1 for ratio in line) / len(line)
    nearby = max(near)
    estimate = search_seconds(distance_km, flight_seconds, req.source, peak=max(line),
                              blocked=blocked, mean=sum(line) / len(line),
                              endpoint=max(line[0], line[-1]), nearby=nearby)
    if getattr(req, 'mode', None) != 'specified_time':
        return estimate

    # Gradually allow for detours as more of the timed transect nears the
    # hard limit. Endpoint barriers and longer flights need extra allowance.
    near_limit = sum(min(1., max(0., (ratio - .8) / .2)) for ratio in line) / len(line)
    wind_margin = 5. * near_limit + 6. * blocked + 4. * nearby
    duration_factor = 1. + min(.5, flight_seconds / 7200)
    return round(min(90., estimate + wind_margin * duration_factor), 2)

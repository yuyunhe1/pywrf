"""Request-local edge oracle for a fixed AGL wind grid, shared by both directions."""
from functools import lru_cache
from math import hypot, inf, isfinite

from .cost_evaluator import _haversine_km


def static_edges(grid, config, environment):
    """Return (directed cost, blocked by shear). No terrain/rain overrides here.

    Keep scalar hypot at the hard thresholds, including for diagonal corners.
    Only compute the expensive diagnostic fields later on the selected route.
    """
    limits, weights = config.thresholds, config.weights
    limit, safe = limits.max_wind_speed, limits.safe_wind_speed
    if limits.min_agl_height > 0 or not 0 <= safe < limit:
        return None
    cfg = environment.config if environment else None
    shear = (cfg.horizontal.hard_delta_wind_vector_ms
             if cfg and cfg.enabled and cfg.horizontal.enabled and cfg.horizontal.hard_constraint_enabled else inf)
    u, v = grid.u, grid.v
    lons, lats = grid.lons.tolist(), grid.lats.tolist()

    @lru_cache(maxsize=24000)
    def wind(row, col):
        x, y = float(u[row, col]), float(v[row, col])
        speed = hypot(x, y)
        return x, y, speed if isfinite(speed) else inf

    def blocked(a, b):
        return hypot(a[0] - b[0], a[1] - b[1]) >= shear

    @lru_cache(maxsize=65536)
    def edge(start, end):
        r, c = start
        y, x = end
        a, b = wind(r, c), wind(y, x)
        if b[2] >= limit or not isfinite(a[2]):
            return inf, False
        if blocked(a, b):
            return inf, True
        dr, dc = y - r, x - c
        samples = (b,)
        if dr and dc:
            left, right = wind(r, x), wind(y, c)
            if max(left[2], right[2]) >= limit:
                return inf, False
            if blocked(a, left) or blocked(left, b) or blocked(a, right) or blocked(right, b):
                return inf, True
            samples = b, left, right
        norm = hypot(dr, dc)
        east, north = dc / norm, -dr / norm
        speed = head = cross = 0.0
        for ux, vy, magnitude in samples:
            speed = max(speed, magnitude)
            head = max(head, -(ux * east + vy * north))
            cross = max(cross, abs(ux * north - vy * east))
        distance = _haversine_km((lons[c], lats[r]), (lons[x], lats[y]))
        cost = (weights.alpha_distance * distance
                + weights.beta_wind * max(0., (speed - safe) / (limit - safe))
                + weights.gamma_headwind * head
                + weights.delta_crosswind * min(1., cross / limit)
                + weights.epsilon_wind_exposure * min(1., speed / limit)**2)
        return cost, False

    return edge

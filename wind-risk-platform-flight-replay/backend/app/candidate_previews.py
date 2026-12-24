"""Bounded, display-only summaries of routes sent for validation."""

import math
from functools import lru_cache
from uuid import uuid4

from .grid_coverage import cell_visits, shear_contacts
from .planning_control import checkpoint
from .route_options import (
    PLANNING_STRATEGY_BALANCED,
    PLANNING_STRATEGY_DISTANCE,
    PLANNING_STRATEGY_WIND_AVOIDANCE,
    normalize_planning_strategy,
)
from .route_service import haversine_km
from .wind_time import frame_boundaries, frame_time
from .wrf_timeline import cell_vector


MAX_PREVIEWS = 3


class CandidatePreviews:
    def __init__(self, weather):
        self.weather = weather
        self.strategy = normalize_planning_strategy(weather.request.planning_strategy)
        self.departure = weather.request.departure_at.timestamp()
        self.by_wind = []
        self.by_distance = []
        self.cards = ()
        # Keep preview reads separate from the planner's data-failure counters.
        # Rejected candidates often share a prefix in the same weather frames.
        dataset = weather.dataset

        @lru_cache(maxsize=8192)
        def vector(stamp, row, col):
            try:
                return cell_vector(dataset, stamp, row, col)
            except (OSError, ValueError, KeyError, IndexError, EOFError):
                return None

        self.vector = vector

    def consider(self, points):
        """Rank rejected candidates without building a replay profile."""
        distance = math.fsum(haversine_km(a, b) for a, b in zip(points, points[1:]))
        duration = distance * 1000 / self.weather.speed
        if not math.isfinite(duration) or duration <= 0:
            return
        distance_slot = self.strategy != PLANNING_STRATEGY_WIND_AVOIDANCE and (
            len(self.by_distance) < MAX_PREVIEWS or distance <= self.by_distance[-1]["distance_km"]
        )
        wind_slot = self.strategy != PLANNING_STRATEGY_DISTANCE
        if not wind_slot and not distance_slot:
            return
        wind_slots = 2 if self.strategy == PLANNING_STRATEGY_BALANCED else MAX_PREVIEWS
        wind_cutoff = self.by_wind[-1]["max_wind_speed_mps"] if len(self.by_wind) == wind_slots else math.inf

        peak, shear = None, None
        try:
            visits = cell_visits(points, self.weather.grid, self.weather.speed, self.weather.axes)
        except ValueError:  # Preserve the distance of a candidate outside coverage.
            visits = ()
        if visits:
            dataset = self.weather.dataset

            def read_vector(at, row, col):
                start, end = dataset.coverage_start, dataset.coverage_end
                if start is None or end is None or not start <= at <= end:
                    return None
                return self.vector(frame_time(at), row, col)

            # Cell and time contacts are evaluated on the submitted geometry.
            # Zero-duration corner contacts count towards the wind peak.
            peak, missing = 0., False
            for visit in visits:
                checkpoint()
                for at in self._times(visit):
                    vector = read_vector(at, visit.row, visit.col)
                    magnitude = math.hypot(*vector) if vector is not None else math.inf
                    if not math.isfinite(magnitude):
                        missing = True
                    else:
                        peak = max(peak, magnitude)
                if not distance_slot and (missing or peak > wind_cutoff):
                    return
            if missing:
                peak = None
            if not distance_slot and (peak is None or peak > wind_cutoff):
                return

            if not missing:
                for first, second, contact in shear_contacts(visits):
                    checkpoint()
                    for at in self._times(contact):
                        left = read_vector(at, *first)
                        right = read_vector(at, *second)
                        if left is None or right is None:
                            missing = True
                            continue
                        delta = math.hypot(right[0] - left[0], right[1] - left[1])
                        if math.isfinite(delta):
                            shear = delta if shear is None else max(shear, delta)
                        else:
                            missing = True
                if missing:
                    shear = None
        elif not distance_slot:
            return

        row = {
            "id": uuid4().hex,
            "points": points,
            "distance_km": distance,
            "flight_duration_seconds": duration,
            "max_wind_speed_mps": peak,
            "max_horizontal_wind_shear_mps": shear,
        }
        if distance_slot:
            self.by_distance = sorted([*self.by_distance, row], key=lambda item: (
                item["distance_km"], math.inf if item["max_wind_speed_mps"] is None else item["max_wind_speed_mps"],
            ))[:MAX_PREVIEWS]
        if wind_slot and peak is not None and peak <= wind_cutoff:
            self.by_wind = sorted([*self.by_wind, row], key=lambda item: (
                item["max_wind_speed_mps"], item["distance_km"],
            ))[:wind_slots]

        if self.strategy == PLANNING_STRATEGY_BALANCED:
            wind = self.by_wind[:2]
            wind_ids = {candidate["id"] for candidate in wind}
            shortest = next((candidate for candidate in self.by_distance if candidate["id"] not in wind_ids), None)
            self.cards = tuple([{**candidate, "basis": "wind"} for candidate in wind]
                               + ([{**shortest, "basis": "distance"}] if shortest else []))
        else:
            basis = "distance" if self.strategy == PLANNING_STRATEGY_DISTANCE else "wind"
            selected = self.by_distance if basis == "distance" else self.by_wind
            self.cards = tuple({**candidate, "basis": basis} for candidate in selected)

    def _times(self, visit):
        start, end = self.departure + visit.enter, self.departure + visit.leave
        return (start, *frame_boundaries(start, end), end) if start != end else (start,)

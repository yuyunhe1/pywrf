"""Rank minute departures on inexpensive ordered corridors. Never issue a certificate."""
from dataclasses import dataclass
import math
import numpy as np

from .grid_coverage import _parts, axes, cell_visits, point_cells, shear_contacts
from .planning_control import checkpoint
from .route_service import haversine_km
from .wind_time import frame_time, WIND_TIME_STEP_SECONDS as STEP
from .wrf_timeline import bracket
from .range_evaluation import PEAK_TOLERANCE


@dataclass(frozen=True)
class Minute:
    at: int
    peak: float
    mean: float
    blocked: int
    pressure: float

    @property
    def rank(self):
        return self.blocked, self.pressure, self.peak, self.mean, self.at


class CorridorScreen:
    """Read only cells on proposed corridors at the frames the flight can touch."""
    def __init__(self, dataset, request, begin, end, progress=None):
        self.dataset = dataset
        self.request = request
        self.grid = dataset.frames[0][1]
        self.axes = axes(self.grid)
        self.times = np.arange(begin, end + 1, 60, dtype=np.int64)
        self.origin = frame_time(begin)
        self.limit = request.thresholds.max_route_wind_speed_mps
        self.speed = request.average_ground_speed_mps
        shear = request.wind_shear
        self.shear_limit = (shear.horizontal.hard_delta_wind_vector_ms if shear.enabled and
                            shear.horizontal.enabled and shear.horizontal.hard_constraint_enabled else None)
        self.progress = progress
        self.loaded = 0
        self.origin_ok = None
        self.origin_missing = False

    def vectors(self, cells, count):
        # The time dimension is common to all points. No full grid copies;
        # an absent frame cannot be made safe by averaging nearby observations.
        out = np.full((count, len(cells), 2), np.nan)
        row, col = np.asarray(cells).T
        for i in range(count):
            checkpoint()
            pair = bracket(self.dataset, self.origin + i * STEP)
            if pair is not None:
                a, b, weight = pair
                out[i, :, 0] = a.u[row, col]
                out[i, :, 1] = a.v[row, col]
                if weight:
                    out[i, :, 0] += weight * (b.u[row, col] - out[i, :, 0])
                    out[i, :, 1] += weight * (b.v[row, col] - out[i, :, 1])
            if self.progress and i >= self.loaded:
                self.progress(i + 1, count)
        self.loaded = max(self.loaded, count)
        return out

    def screen(self, points):
        visits = cell_visits(points, self.grid, self.speed, self.axes)
        if not visits:
            return []
        contacts = shear_contacts(visits) if self.shear_limit else ()
        duration = max(v.leave for v in visits)
        times = self.times[self.times + duration <= self.dataset.frames[-1][0]]
        if not len(times):
            return []
        cells = sorted({(v.row, v.col) for v in visits})
        index = {cell: i for i, cell in enumerate(cells)}
        count = int((times[-1] + duration - self.origin) // STEP) + 1
        if count * len(cells) > 2_000_000 or len(times) > 10_000:
            return []  # Only skip this accelerator; retain the complete search.
        uv = self.vectors(cells, count)
        if self.origin_ok is None:
            starts = [index[k] for k in point_cells(self.grid, points[0], self.axes)]
            initial = uv[((times - self.origin) // STEP)[:, None], starts]
            wind = np.hypot(initial[:, :, 0], initial[:, :, 1]).max(axis=1)
            self.origin_missing = not np.isfinite(wind).all()
            self.origin_ok = set(times[wind < self.limit].tolist())
        peak, pressure, total = (np.zeros(len(times)) for _ in range(3))
        blocked = np.zeros(len(times), dtype=int)
        # Every minute uses its own entry AND exit time, including corner
        # contacts. A long visit may span more than two held frames.
        def sample(visit, key, other=None):
            checkpoint()
            start = ((times + visit.enter - self.origin) // STEP).astype(int)
            end = ((times + visit.leave - self.origin) // STEP).astype(int)
            worst = np.zeros(len(times))
            for offset in range(int((end - start).max()) + 1):
                frames = np.minimum(start + offset, end)
                vec = uv[frames, key]
                if other is not None:
                    vec = vec - uv[frames, other]
                np.maximum(worst, np.hypot(vec[:, 0], vec[:, 1]), out=worst)
            return worst
        for v in visits:
            speed = sample(v, index[v.row, v.col])
            np.maximum(peak, speed, out=peak)
            total += speed * (v.leave - v.enter)
            blocked += speed >= self.limit
            pressure += np.maximum(0., speed / self.limit - 1)
        for a, b, v in contacts:
            shear = sample(v, index[a], index[b])
            blocked += shear >= self.shear_limit
            pressure += np.maximum(0., shear / self.shear_limit - 1)
        return [Minute(int(t), float(p), float(m), int(n), float(d))
                for t, p, m, n, d in zip(times, peak, total / max(duration, 1e-9), blocked, pressure)
                if t in self.origin_ok and math.isfinite(p) and math.isfinite(d)]

    def anchor_delay(self, points, duration):
        """An optimistic lower bound only: do not insert waits or discard late arrivals.

        Is a short flight even plausible? Each anchor needs at least one
        safe frame *after* the earliest possible passage. Check a limited
        horizon, not every unrelated future GFS file.
        """
        if not self.origin_ok:
            return False
        from .wrf_timeline import vector_at
        earliest = min(self.origin_ok)
        latest = max(self.origin_ok)
        extra = min(3600., duration / 2)
        partial = 0.
        for a, b in zip(points, points[1:]):
            leg = haversine_km(a, b) * 1000 / self.speed
            earliest += leg
            partial += leg
            upper = min(latest + partial + extra, self.dataset.frames[-1][0])
            while earliest <= upper:
                checkpoint()
                wind = vector_at(self.dataset, earliest, *b, prepared_axes=self.axes)
                if wind is None:
                    return False  # missing data cannot prove a blocked passage
                if math.hypot(*wind) < self.limit:
                    break
                earliest = frame_time(earliest) + STEP
            if earliest > upper:
                return True
        return False

    def ranked_proposals(self, points, order, eligible, max_seconds, clock):
        """Return diverse low-peak and short options. Keep blocked minutes for graph search."""
        choices = []
        for path in alternate_corridors(points, self.grid):
            checkpoint()
            if clock() >= max_seconds:
                break
            rows = self.screen(path)
            for row in rows:
                if row.at not in order or row.rank < order[row.at].rank:
                    order[row.at] = row
            best = min(rows, key=lambda row: row.rank, default=None)
            if best and not best.blocked:
                length = sum(haversine_km(x, y) for x, y in zip(path, path[1:]))
                choices.append((best.peak, length, best.at, path))
        if not choices:
            return []
        choices.sort()
        cap = min(eligible, choices[0][0]) + PEAK_TOLERANCE
        short = sorted([item for item in choices if item[0] <= cap], key=lambda x: (x[1], x[0]))
        selected = [choices[0]]
        for proposal in short:
            if proposal not in selected:
                selected.append(proposal)
            if len(selected) == 3:
                break
        return selected


def diverse_times(order, spacing=1200, count=8):
    """Prefer distinct weather periods; this order is not a time constraint."""
    picks = []
    for item in sorted(order.values(), key=lambda row: row.rank):
        if all(abs(item.at - chosen) >= spacing for chosen in picks):
            picks.append(item.at)
        if len(picks) == count:
            break
    return picks


def alternate_corridors(points, grid):
    """Try short lateral deviations without skipping or moving any mandatory turn."""
    legs = sorted(range(len(points)-1), key=lambda i: -haversine_km(points[i], points[i+1]))[:4]
    for fraction in (.5, .25, .75):
        for offset in (.035, .075, .13, .21, .32):
            for leg in legs:
                a, b = points[leg:leg+2]
                scale = max(.1, math.cos(math.radians((a[1] + b[1]) / 2)))
                dx, dy = b[0] - a[0], b[1] - a[1]
                for sign in (-1, 1):
                    via = (a[0] + fraction * dx - sign * offset * dy / scale,
                           a[1] + fraction * dy + sign * offset * dx * scale)
                    if point_cells(grid, via):
                        yield [*points[:leg+1], via, *points[leg+1:]]


def bypass(points, weather, departure, until):
    """Bounded any-angle proposals. Never prune the full space-time search.

    A node here carries one tentative arrival, so failure is inconclusive. Test
    shortcuts at the parent's actual timestamp, not the child's arrival time.
    """
    from heapq import heappush, heappop
    from time import monotonic
    from itertools import count
    grid = weather.grid
    serial = count()
    coords = {}
    def coord(cell):
        if cell not in coords:
            coords[cell] = float(grid.lons[cell[1]]), float(grid.lats[cell[0]])
        return coords[cell]

    def connect(label, target):
        source, at, _ = label
        if source == target:
            return label
        end = at + haversine_km(source, target) * factor
        if end > weather.dataset.frames[-1][0]:
            return None
        # Reject blocked destinations before walking all intervening cells.
        if any(weather._danger(end, cell) for cell in point_cells(grid, target, weather.axes)):
            return None
        dx, dy = target[0]-source[0], target[1]-source[1]
        for t in _parts(source, target, weather.axes):
            point = source[0] + t*dx, source[1] + t*dy
            cells = point_cells(grid, point, weather.axes)
            stamp = at + t*(end-at)
            if any(weather._danger(stamp, cell) for cell in cells):
                return None
            if weather.shear_limit and any(weather._danger(stamp, a, b)
                    for i, a in enumerate(cells) for b in cells[:i]):
                return None
        return target, end, label

    start = points[0], departure, None
    factor = 1000 / weather.speed
    path = [points[0]]
    for goal in points[1:]:
        direct = connect(start, goal)
        if direct:
            path.append(goal)
            start = goal, direct[1], None
            continue
        queue, earliest = [], {}
        for cell in point_cells(grid, start[0], weather.axes):
            heappush(queue, (0., next(serial), cell, start))
        answer = None
        while queue and len(earliest) < 2000:
            checkpoint()
            if monotonic() >= until:
                return None
            _, _, cell, here = heappop(queue)
            if here[1] > earliest.get(cell, math.inf):
                continue
            answer = connect(here, goal) if haversine_km(here[0],goal) * factor < 4 * STEP else None
            if answer:
                break
            row, col = cell
            for y in range(max(0, row-1), min(len(grid.lats), row+2)):
                for x in range(max(0, col-1), min(len(grid.lons), col+2)):
                    neighbor = y, x
                    if neighbor == cell:
                        continue
                    target = coord(neighbor)
                    previous = earliest.get(neighbor, math.inf)
                    parent = here[2]
                    reached = None
                    if parent and parent[1] + haversine_km(parent[0], target)*factor < previous - 1e-5:
                        reached = connect(parent, target)
                    if not reached and here[1] + haversine_km(here[0], target)*factor < previous - 1e-5:
                        reached = connect(here, target)
                    if reached and reached[1] < previous - 1e-5:
                        earliest[neighbor] = reached[1]
                        estimate = reached[1] + 1.12 * haversine_km(target, goal) * factor
                        heappush(queue, (estimate, next(serial), neighbor, reached))
        if not answer:
            return None
        start = goal, answer[1], None
        suffix = []
        while answer[2]:
            suffix.append(answer[0])
            answer = answer[2]
        path.extend(reversed(suffix))
    return path

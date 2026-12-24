"""Fast, bounded grid proposals for difficult departure ranges, never certificates."""
from functools import lru_cache
from heapq import heappop, heappush
import math
from time import monotonic

import numpy as np

from .grid_coverage import point_cells
from .planning_control import checkpoint
from .route_service import haversine_km
from .wind_time import WIND_TIME_STEP_SECONDS as STEP
from .wrf_timeline import bracket


class GridProbe:
    """Share frame masks and edge lengths across different departure times.

    The cheap pass takes just one arrival per cell. A miss here never removes
    a departure or a later arrival from the full time-dependent planner.
    """
    def __init__(self, weather):
        self.weather = weather
        grid = weather.grid
        self.cols, self.rows = len(grid.lons), len(grid.lats)
        self.factor = 1000 / weather.speed
        self.end = weather.dataset.frames[-1][0]
        self.coords = {}
        self.steps = {}
        size = max(1, min(192, 16_000_000 // (17*self.cols*self.rows)))
        self.frames = lru_cache(maxsize=size)(lambda number: GridProbe._frame(weather, number))

    @staticmethod
    def _frame(weather, number):
        checkpoint()
        pair = bracket(weather.dataset, number * STEP)
        if pair is None:
            return None
        left, right, weight = pair
        u, v = np.asarray(left.u, dtype=float), np.asarray(left.v, dtype=float)
        if weight:
            u = u + weight * (np.asarray(right.u) - u)
            v = v + weight * (np.asarray(right.v) - v)
        safe = (np.hypot(u, v) < weather.request.thresholds.max_route_wind_speed_mps).tobytes()
        if weather.shear_limit is None:
            return safe, None, None
        return safe, u.ravel(), v.ravel()

    def center(self, cell):
        if cell not in self.coords:
            row, col = divmod(cell, self.cols)
            self.coords[cell] = float(self.weather.grid.lons[col]), float(self.weather.grid.lats[row])
        return self.coords[cell]

    def neighbors(self, cell):
        if cell not in self.steps:
            row, col = divmod(cell, self.cols)
            steps = []
            for y in range(max(0, row-1), min(self.rows, row+2)):
                for x in range(max(0, col-1), min(self.cols, col+2)):
                    dest = y*self.cols + x
                    if dest == cell:
                        continue
                    # A diagonal through a grid vertex touches all four cells.
                    contact = (cell, dest, y*self.cols+col, row*self.cols+x) if y != row and x != col else (cell, dest)
                    steps.append((dest, haversine_km(self.center(cell), self.center(dest))*self.factor, contact))
            self.steps[cell] = steps
        return self.steps[cell]

    def crosses(self, start, end, cells):
        # Between adjacent grid centers the boundary is exactly halfway.
        # Check every occupied held frame on either side, including contact.
        middle = int((start+end)*.5 // STEP)
        frame = self.frames(middle)
        if frame is None:
            return False
        safe, u, v = frame
        for i, cell in enumerate(cells):
            if not safe[cell]:
                return False
            if u is not None:
                for other in cells[:i]:
                    if math.hypot(u[cell]-u[other], v[cell]-v[other]) >= self.weather.shear_limit:
                        return False
        for index in range(int(start//STEP), int(end//STEP)+1):
            if index != middle:
                frame = self.frames(index)
                if frame is None or not frame[0][cells[int(index > middle)]]:
                    return False
        return True

    def leg(self, start, goal, departure, until):
        weather = self.weather
        def link(a, b, at):
            if a == b:
                return at
            edge = weather.edge(a, b)
            if at + edge.duration <= self.end and weather.allowed(edge, at, scalar=True):
                return at + edge.duration
            return None

        direct = link(start, goal, departure)
        if direct is not None:
            return [goal], direct
        sources = point_cells(weather.grid, start, weather.axes)
        targets = point_cells(weather.grid, goal, weather.axes)
        if not sources or not targets:
            return None
        last = {r*self.cols+c for r, c in targets}
        for cell in tuple(last):
            last.update(dest for dest, _, _ in self.neighbors(cell))
        queue, best = [], {}
        def offer(cell, at, parent):
            if at >= best.get(cell, math.inf):
                return
            best[cell] = at
            remaining = haversine_km(self.center(cell), goal)*self.factor
            heappush(queue, (at+1.15*remaining, at, cell, parent))

        initial = {r*self.cols+c for r, c in sources}
        for cell in tuple(initial):
            initial.update(dest for dest, _, _ in self.neighbors(cell))
        for cell in initial:
            at = link(start, self.center(cell), departure)
            if at is not None:
                offer(cell, at, None)
        expanded = 0
        while queue and expanded < 1800:
            if expanded % 32 == 0:
                checkpoint()
                if monotonic() >= until:
                    break
            _, at, cell, parent = heappop(queue)
            if at > best[cell]:
                continue
            expanded += 1
            label = cell, parent
            if cell in last:
                arrival = link(self.center(cell), goal, at)
                if arrival is not None:
                    path = [goal]
                    while label:
                        point = self.center(label[0])
                        if point != path[-1] and point != start:
                            path.append(point)
                        label = label[1]
                    return path[::-1], arrival
            for dest, duration, contact in self.neighbors(cell):
                end = at+duration
                if end > self.end or end >= best.get(dest, math.inf)-1e-5:
                    continue
                if self.crosses(at, end, contact):
                    offer(dest, end, label)
        return None

    def propose(self, anchors, at, until):
        raw, short = [anchors[0]], [anchors[0]]
        short_at = at
        for start, goal in zip(anchors, anchors[1:]):
            checkpoint()
            if monotonic() >= until:
                return
            leg = self.leg(start, goal, at, until)
            if not leg:
                return
            points, at = leg
            raw.extend(points)
            # Shortcuts can change the arrival frame of every following edge.
            # Keep the original as a fallback for the whole-flight recheck.
            index = 0
            while index < len(points):
                checkpoint()
                target = min(len(points)-1, index+10)
                while target > index:
                    edge = self.weather.edge(short[-1], points[target])
                    if self.weather.allowed(edge, short_at, scalar=True):
                        break
                    target = index + (target-index)//2
                short_at += haversine_km(short[-1], points[target])*self.factor
                short.append(points[target])
                index = target+1
        yield short
        if short != raw:
            yield raw


def _box(mask, ry, rx):
    """Optimistic reach: square dilation in grid indices, never an inner radius."""
    for axis, radius in enumerate((ry, rx)):
        n = mask.shape[axis]
        if radius >= n-1:
            mask = np.broadcast_to(mask.any(axis=axis, keepdims=True), mask.shape)
            continue
        # Repeated shifts by 1, 2, 4, ... cover the entire integer interval.
        width = 0
        if axis:
            mask = mask.T
        while width < radius:
            step = min(width+1, radius-width)
            wider = mask.copy()
            wider[step:] |= mask[:-step]
            wider[:-step] |= mask[step:]
            mask, width = wider, width+step
        if axis:
            mask = mask.T
    return mask


def reachable_minutes(screen, anchors, until):
    """Outer bound only. Work backwards through native frames and ordered pins.

    A true path must stay in a connected set of safe cells and at every frame
    boundary be close enough to a later reachable cell (or an earlier landing).
    Allow arbitrary turns, waiting, an entire first frame, zero shear and missing
    cells. This can keep impossible departures; only an empty bound rejects one.
    """
    from .route_service import EARTH_RADIUS_KM
    from .wrf_native_schema import NATIVE_WRF_TIME_MODEL
    dataset, grid = screen.dataset, screen.grid
    if dataset.time_model != NATIVE_WRF_TIME_MODEL or not screen.origin_ok or len(anchors)>12:
        return None
    rows, cols = len(grid.lats), len(grid.lons)
    first, last = int(screen.origin//STEP), int(dataset.frames[-1][0]//STEP)
    if rows*cols*(last-first+1) > 6_000_000:
        return None
    # For affine interpolation of lon/lat along a leg, its haversine length
    # bounds both coordinate displacements, including subsegments. The global
    # minimum cosine and sinc avoid assuming a constant longitude scale.
    lat, lon = np.radians(grid.lats), np.radians(grid.lons)
    if any(not (np.all(np.diff(a)>0) or np.all(np.diff(a)<0)) for a in (lat, lon)):
        return None
    span = np.ptp(lon)/2
    if span > math.pi/2 or np.max(abs(lat)) >= math.pi/2:
        return None
    dx = EARTH_RADIUS_KM * math.cos(np.max(abs(lat))) * math.sin(span)/span * min(abs(np.diff(lon)))
    dy = EARTH_RADIUS_KM * min(abs(np.diff(lat)))
    # One extra cell accounts for unknown positions inside both endpoint cells.
    reach = screen.speed * STEP/1000
    radii = {k:(1+int(reach*k/dy+1e-6),1+int(reach*k/dx+1e-6)) for k in (1,2,4,8,16,32)}
    allowed = {}
    for index in range(last, first-1, -1):
        checkpoint()
        if monotonic() >= until:
            return None
        pair = bracket(dataset, index*STEP)
        if pair is None:
            allowed[index] = np.ones((rows,cols), bool)
            continue
        u, v = np.asarray(pair[0].u, float), np.asarray(pair[0].v, float)
        if u.shape != (rows,cols) or v.shape != u.shape:
            return None
        # Unknown data cannot prove a barrier; full validation still rejects it.
        speed = np.hypot(u, v)
        allowed[index] = ~np.isfinite(speed) | (speed <= screen.limit+1e-8)
    possible = set(allowed)
    for a,b in reversed(list(zip(anchors, anchors[1:]))):
        start = point_cells(grid, a, screen.axes)
        goal = point_cells(grid, b, screen.axes)
        if not start or not goal:
            return None
        duration = haversine_km(a,b)*1000/screen.speed
        arrivals = {i for i in possible if all(allowed[i][cell] for cell in goal)}
        if not arrivals:
            return set()
        latest = min(dataset.frames[-1][0], (max(arrivals)+1)*STEP)
        possible = set()
        # A center-to-goal distance minus the largest half-cell diagonal is
        # a lower bound from any point in that cell, including boundary hits.
        lat1, lon1 = math.radians(b[1]), math.radians(b[0])
        angular = (np.sin((lat[:, None]-lat1)/2)**2 + math.cos(lat1)*np.cos(lat[:, None])
                   * np.sin((lon[None, :]-lon1)/2)**2)
        radius = EARTH_RADIUS_KM * math.hypot(max(abs(np.diff(lat))), max(abs(np.diff(lon))))/2
        distance = 2*EARTH_RADIUS_KM*np.arcsin(np.sqrt(np.clip(angular, 0, 1)))
        minimum = (distance-radius-.001)*1000/screen.speed
        future = {}
        empty = np.zeros((rows,cols), bool)
        for i in range(max(arrivals), first-1, -1):
            checkpoint()
            if monotonic() >= until:
                return None
            contact = future.get(i+1, empty) & allowed[i]
            if i in arrivals:
                for cell in goal:
                    contact[cell] = True
            if not contact.any():
                continue
            domain = allowed[i] & _box(contact, *radii[1])
            domain &= minimum <= latest-i*STEP
            for k in (2,4,8,16,32):
                if i+k not in future:
                    break
                target = future[i+k]
                if any(j in arrivals for j in range(i,i+k)):
                    target = target.copy()
                    for cell in goal:
                        target[cell] = True
                domain &= _box(target, *radii[k])
            # Only cells connected to the following frame are useful. Use
            # eight neighbours even at corners, relaxing the closed-cell rule.
            region = contact & domain
            while True:
                expanded = _box(region, 1, 1) & domain
                if np.array_equal(region, expanded):
                    break
                region = expanded
                checkpoint()
                if monotonic() >= until:
                    return None
            future[i] = region
            if i*STEP+duration <= latest+1e-5 and all(region[cell] for cell in start):
                possible.add(i)
        if not possible:
            return set()
    return {t for t in screen.origin_ok if int(t//STEP) in possible}

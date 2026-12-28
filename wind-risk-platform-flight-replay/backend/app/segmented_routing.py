"""Ten-minute local, bidirectional space/time search (no waiting edges).

Forward labels have exact passage times. Reverse labels carry closed/open
departure intervals and their actual suffix provenance. Reachability coverage
only schedules redundant suffixes later: those alternatives remain in memory
and can still join a prefix or improve the objective. ETA is never a constraint.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import heapq
import itertools
import math
import time

import numpy as np

from .candidate_previews import CandidatePreviews
from .departure_windows import Interval, _complement, _intersection, _merge
from .planning_control import checkpoint, search_progress
from .planning_limits import DEFAULT_MAX_TEMPORAL_LABELS, integer_setting, memory_pressure, process_peak_memory_mb
from .route_service import haversine_km
from .reverse_window_order import ReverseWindows, WindowOrder
from .routing import NEIGHBOURS
from .temporal_routing import TemporalSearchExhausted
from .wind_time import frame_time, frame_boundaries, WIND_TIME_STEP_SECONDS as STEP
from .wrf_timeline import iso

MODEL = "TEN_MINUTE_BIDIRECTIONAL_INTERVAL_V1"

CORRIDOR_COUNTERS = (
    "corridor_expanded", "corridor_candidates", "distance_corridor_expanded", "distance_corridor_candidates",
)
DEEP_COUNTERS = ("deep_search_pops", "deep_connection_attempts", "deep_corridor_expanded", "bounded_suffix_searches")
FIRST_SEARCH_COUNTERS = (
    *DEEP_COUNTERS,
    "window_hint_updates", "window_hint_pops", "window_hint_on_time_pops",
    "forward_expanded", "backward_expanded", "forward_labels", "backward_labels",
    "connection_attempts", "pending_connections", "pending_validations", "complete_candidates",
    *CORRIDOR_COUNTERS, "empty_join_queries_avoided", "indexed_join_queries",
    "validation_submissions", "validation_without_result", "validation_seconds",
)


def shift(window, seconds):
    return Interval(window.start + seconds, window.end + seconds, window.left_closed, window.right_closed)


def cut_edge(a, b, distance_km):
    """A geodesic-length cut on the same displayed lon/lat segment."""
    total = haversine_km(a, b)
    if distance_km >= total - 1e-12:
        return b
    low, high = 0., 1.
    for _ in range(40):
        f = (low + high) / 2
        point = tuple(x + f * (y - x) for x, y in zip(a, b))
        if haversine_km(a, point) < distance_km:
            low = f
        else:
            high = f
    return tuple(x + (low + high) / 2 * (y - x) for x, y in zip(a, b))


class NativeGraph:
    """Native eight-neighbour graph with exact anchors and short virtual edges."""
    def __init__(self, weather, start, end, bbox, *, domain=None):
        self.weather, self.grid = weather, weather.grid
        self.start, self.goal = ("start",), ("goal",)
        self.anchors = {self.start: tuple(start), self.goal: tuple(end)}
        if tuple(start) == tuple(end):
            raise ValueError("起点和终点必须不同")
        for lon, lat in (start, end):
            if not min(self.grid.lons) <= lon <= max(self.grid.lons) or not min(self.grid.lats) <= lat <= max(self.grid.lats):
                raise ValueError("起点或终点超出风场空间覆盖范围")
        west, south, east, north = bbox
        self.rows = domain[0] if domain is not None else set(np.flatnonzero((self.grid.lats >= south) & (self.grid.lats <= north)).tolist())
        self.cols = domain[1] if domain is not None else set(np.flatnonzero((self.grid.lons >= west) & (self.grid.lons <= east)).tolist())
        if not self.rows or not self.cols:
            raise ValueError("风场空间覆盖不足")
        self.near = {}
        for anchor, point in self.anchors.items():
            rows = sorted(self.rows, key=lambda r: abs(self.grid.lats[r] - point[1]))[:2]
            cols = sorted(self.cols, key=lambda c: abs(self.grid.lons[c] - point[0]))[:2]
            self.near[anchor] = set(itertools.product(rows, cols))
        self.virtual, self.chains = {}, {}

    def point(self, node):
        if node in self.anchors:
            return self.anchors[node]
        if node in self.virtual:
            return self.virtual[node][0]
        return float(self.grid.lons[node[1]]), float(self.grid.lats[node[0]])

    def base_neighbours(self, node):
        if node in self.anchors:
            result = list(self.near[node])
            if self.near[self.start] & self.near[self.goal]:
                result.append(self.goal if node == self.start else self.start)
            return result
        r, c = node
        return [(r + dr, c + dc) for dr, dc in NEIGHBOURS if r + dr in self.rows and c + dc in self.cols] + [
            anchor for anchor, near in self.near.items() if node in near]

    def neighbours(self, node):
        if node in self.virtual:
            return self.virtual[node][1]
        result = []
        for other in self.base_neighbours(node):
            key = tuple(sorted((node, other), key=repr))
            if key not in self.chains:
                a, b = map(self.point, key)
                n = max(1, math.ceil(haversine_km(a, b) * 1000 / (STEP * self.weather.speed)))
                chain = [key[0]] + [("segment", key, index) for index in range(1, n)] + [key[1]]
                for index, virtual in enumerate(chain[1:-1], 1):
                    point = tuple(x + index / n * (y - x) for x, y in zip(a, b))
                    self.virtual[virtual] = (point, [chain[index - 1], chain[index + 1]])
                self.chains[key] = chain
            chain = self.chains[key]
            result.append(chain[1] if node == chain[0] else chain[-2])
        return result

    predecessors = neighbours


@dataclass(slots=True)
class Forward:
    node: object
    point: tuple
    stamp: float
    cost: float
    distance: float
    parent: object = None
    pending: object = None


@dataclass(slots=True)
class Backward:
    node: object
    window: Interval
    distance: float
    estimate: float
    parent: object = None
    serial: int = 0


class LocalKernel:
    """A* relaxation or LPA* g/rhs consistency on the lazy label graph."""
    def __init__(self, algorithm):
        self.algorithm, self.queue = algorithm, []
        self.g, self.rhs, self.records = {}, {}, {}
        self.serial = itertools.count()

    def offer(self, key, label, cost, heuristic):
        if cost >= self.rhs.get(key, math.inf):
            return False
        self.rhs[key], self.records[key] = cost, label
        if self.algorithm == "astar":
            self.g[key] = cost
        self.last_serial = next(self.serial)
        heapq.heappush(self.queue, (cost + heuristic, cost, self.last_serial, key))
        return True

    def take(self, key, cost):
        if cost != self.rhs.get(key):
            return None
        label = self.records.pop(key, None)
        if label is not None and self.algorithm != "astar":
            self.g[key] = cost
        return label

    def pop(self):
        while self.queue:
            _, cost, _, key = heapq.heappop(self.queue)
            label = self.take(key, cost)
            if label is not None:
                return label
        return None


class SegmentedPlanner:
    def __init__(self, weather, start, end, bbox, max_grid_cells=0, graph=None):
        self.weather, self.start, self.end = weather, tuple(start), tuple(end)
        if graph is None and len(weather.request.required_waypoints) > 2:
            from .ordered_waypoints import OrderedGraph
            graph = OrderedGraph(weather, weather.request.required_waypoints, bbox)
        self.graph = graph or NativeGraph(weather, start, end, bbox)
        self.departure = weather.request.departure_at.timestamp()
        self.finish = weather.dataset.frames[-1][0]
        self.stats = dict(forward_expanded=0, backward_expanded=0, forward_labels=0, backward_labels=0,
                          connection_attempts=0, complete_candidates=0, eta_calibrations=0,
                          reverse_windows_enabled=0, retained_suffix_alternatives=0,
                          max_forward_segment_seconds=0., first_feasible_seconds=None, validation_submissions=0)
        self.stats.update(search_domain_bbox=list(bbox),
                          search_domain_grid_cells=(len(self.graph.rows) * len(self.graph.cols)
                                                    if isinstance(self.graph, NativeGraph) else None),
                          forward_expanded_bbox=None, backward_expanded_bbox=None)
        self.last_progress, self.began = -math.inf, time.monotonic()
        self.forward_at, self.backward_at = defaultdict(list), defaultdict(list)
        self.reverse_coverage = defaultdict(list)
        self.reverse_queue, self.alternative_queue = [], []
        self.serial = itertools.count()
        self.best, self.best_cost = None, math.inf
        self.candidate_previews = (CandidatePreviews(weather)
            if getattr(weather.request, "include_candidate_previews", False) else None)
        self.best_stamp = None
        self.eta_hint = self.departure + self.forward_bound(self.graph.start, self.start) * 1000 / weather.speed
        self.tried, self.calibrated = set(), set()
        self.front_f, self.front_b = [], []
        self.wind_guidance=None
        self.deep_search_at = None
        self.deep_frontier = self.deep_corridor = self.closest_prefix = None
        self.stats.update(dict.fromkeys(DEEP_COUNTERS, 0))
        self.corridor = self.first_corridor()
        self.stats.update(dict.fromkeys(CORRIDOR_COUNTERS, 0))
        self.use_window_hints = bool(integer_setting("ROUTE_PLAN_REVERSE_WINDOW_ORDER",1))
        self.reverse_windows = ReverseWindows(self.start,self.end,self.departure,weather.speed)
        self.window_order = WindowOrder(self.start, weather.speed, self.graph, weather.axes)
        self.hint_version = 0
        self.pending_hint = None
        self.stats.update(window_hint_updates=0, window_hint_pops=0, window_hint_on_time_pops=0)

    @staticmethod
    def distance(a, b):
        return haversine_km(a, b)

    def track_expansion(self, side, point):
        key = f"{side}_expanded_bbox"
        previous = self.stats[key]
        lon, lat = point
        self.stats[key] = ([lon, lat, lon, lat] if previous is None else
                           [min(previous[0], lon), min(previous[1], lat),
                            max(previous[2], lon), max(previous[3], lat)])

    def prefix(self, label):
        result = []
        while label:
            result.append(label.point)
            label = label.parent
        return list(reversed(result))

    def suffix(self, label):
        result = []
        while label:
            result.append(self.graph.point(label.node))
            label = label.parent
        return result

    def _forward_key(self, label):
        # Exact same state/time with a cheaper prefix is the only cost dominance.
        return label.node, label.stamp, label.pending

    def forward_bound(self, node, point):
        return (self.graph.forward_bound(node, point) if hasattr(self.graph, 'forward_bound')
                else self.distance(point, self.end))

    def backward_bound(self, node, point):
        return (self.graph.backward_bound(node, point) if hasattr(self.graph, 'backward_bound')
                else self.distance(self.start, point))

    def compatible(self, forward, backward):
        return not hasattr(self.graph, 'compatible') or self.graph.compatible(forward.node, backward.node)

    def heuristic(self, point, stamp, target):
        # Ordering estimate only. Pruning still uses the proven distance bound.
        # A global time-expanded Dijkstra ordering spends its budget enumerating
        # loops in low-wind basins. The local kernel aims each 10-minute front
        # toward the opposite side, retaining all alternate labels for fallback.
        weights = self.weather.config.weights
        if (weights.epsilon_wind_exposure>0 and self.weather.loading_mode=='full'
                and isinstance(self.graph,NativeGraph) and len(self.graph.rows)*len(self.graph.cols)<=150000
                and integer_setting('ROUTE_PLAN_WIND_GUIDANCE',1)):
            if self.distance(point,target)<1e-9: return 0.
            from .wind_guidance import WindGuidance,MODEL as GUIDE_MODEL
            if self.wind_guidance is None:
                self.wind_guidance=WindGuidance(self.weather,self.start,self.graph.rows,self.graph.cols)
            value=max(self.distance(point,target)*weights.alpha_distance,self.wind_guidance.hint(point,target))
            self.stats.update(wind_guidance_model=GUIDE_MODEL,wind_guidance_seconds=self.wind_guidance.seconds)
            return value
        value = self.distance(point, target) * (weights.alpha_distance + .35 * weights.beta_wind)
        if self.algorithm == "wa_lpa_star":
            grid = self.weather.grid
            row, col = int(np.abs(grid.lats - point[1]).argmin()), int(np.abs(grid.lons - point[0]).argmin())
            vector = self.weather.vector(stamp, row, col)
            if vector:
                heading = math.atan2((target[0] - point[0]) * math.cos(math.radians(point[1])), target[1] - point[1])
                value += .05 * max(0., -vector[0] * math.sin(heading) - vector[1] * math.cos(heading))
        return value

    def _offer_f(self, label):
        remaining = self.forward_bound(label.node, label.point)
        limit = self.weather.request.max_route_distance_km
        if limit is not None and label.distance+remaining > limit+1e-9:
            return
        if label.stamp + remaining * 1000 / self.weather.speed > self.finish + 1e-6:
            return
        if label.cost + remaining * self.weather.config.weights.alpha_distance >= self.best_cost:
            return
        target = self.graph.forward_target(label.node) if hasattr(self.graph, 'forward_target') else self.end
        hint = self.heuristic(label.point, label.stamp, target) + max(0., remaining-self.distance(label.point,target))*self.weather.config.weights.alpha_distance
        key = self._forward_key(label)
        if self.kernel.offer(key, label, label.cost, hint):
            self.forward_at[label.node].append(label)
            self.stats["forward_labels"] += 1
            if self.deep_search_at is not None and self.best_cost == math.inf:
                if self.deep_frontier is not None:
                    heapq.heappush(self.deep_frontier, (remaining, label.cost, next(self.serial), key))
                elif (label.pending is None and label.node != self.graph.goal and
                      (self.closest_prefix is None or (remaining, label.cost) < self.closest_prefix[:2])):
                    self.closest_prefix = (remaining, label.cost, label)
            if self.window_order.targets and self.best_cost == math.inf:
                self.window_order.offer(key,label,self.kernel.last_serial)

    def _offer_b(self, label):
        point = self.graph.point(label.node)
        limit = self.weather.request.max_route_distance_km
        if limit is not None and label.distance+self.distance(self.start,point) > limit+1e-9:
            return
        earliest = self.departure + self.backward_bound(label.node, point) * 1000 / self.weather.speed
        domain = _intersection(label.window, Interval(earliest, self.finish))
        if domain is None:
            return
        label.window = domain
        # Coverage is a feasibility equivalence only, never cost dominance.
        novel = _complement(domain, self.reverse_coverage[label.node])
        serial = next(self.serial)
        label.serial = serial
        self.backward_at[label.node].append(label)
        priority = label.estimate + self.heuristic(point, (domain.start + domain.end) / 2, self.start)
        heapq.heappush(self.reverse_queue if novel else self.alternative_queue, (priority, serial, label))
        if novel:
            self.reverse_coverage[label.node] = _merge([*self.reverse_coverage[label.node], domain])
        else:
            self.stats["retained_suffix_alternatives"] += 1
        self.stats["backward_labels"] += 1
        for forward in self.forward_at.get(label.node, ()):
            if domain.contains(forward.stamp):
                self.connect(forward, label)

    def enable_arrivals(self):
        if self.next_arrival > self.finish:
            return False
        begin = self.next_arrival
        end = min(self.finish, frame_time(begin) + STEP)
        self._offer_b(Backward(self.graph.goal, Interval(begin, end, True, end == self.finish), 0., 0.))
        self.next_arrival = end if end < self.finish else self.finish + STEP
        self.stats["reverse_windows_enabled"] += 1
        return True

    def _candidate(self, points, via):
        if self.best is not None and self.weather.request.stop_on_first_feasible:
            return
        clean = [tuple(points[0])]
        clean.extend(tuple(point) for point in points[1:] if self.distance(clean[-1], point) > 1e-10)
        key = tuple(clean)
        if len(clean) < 2 or key in self.tried:
            return
        self.tried.add(key)
        self.stats["validation_submissions"] += 1
        cost = self.weather.route_cost(clean)
        if not math.isfinite(cost) or self.accept is None and cost >= self.best_cost - 1e-9:
            self.record_candidate_preview(clean)
            return
        distance = math.fsum(self.distance(a, b) for a, b in zip(clean, clean[1:]))
        candidate = dict(points=clean, distance_km=distance, objective_cost=cost, planner_type=self.algorithm,
                         search_phase=via, temporal_search_model=MODEL, expanded_nodes=self.expanded,
                         arrival_labels=self.stats["forward_labels"] + self.stats["backward_labels"],
                         planning_time_ms=(time.monotonic() - self.began) * 1000)
        # Independent full-voyage validation occurs before accepting or pruning.
        accepted = self.accept(candidate) if self.accept else candidate
        if accepted is None or accepted.get("analysis", {}).get("navigation_allowed", True) is False:
            self.record_candidate_preview(clean)
            return
        self.best = accepted
        self.best_cost = accepted.get("objective_cost", cost)
        distance = accepted.get("distance_km", distance)
        self.eta_hint = self.departure + distance * 1000 / self.weather.speed
        self.best_stamp = time.monotonic() if self.best_stamp is None else self.best_stamp
        self.stats["complete_candidates"] += 1
        if self.stats["first_feasible_seconds"] is None:
            self.stats["first_feasible_seconds"] = time.monotonic() - self.began

    def record_candidate_preview(self, points):
        if self.best is None and self.candidate_previews is not None:
            self.candidate_previews.consider(points)

    @property
    def expanded(self):
        return self.stats["forward_expanded"] + self.stats["backward_expanded"]

    def connect(self, forward, backward):
        if not self.compatible(forward, backward):
            return
        if self.best is not None and self.weather.request.stop_on_first_feasible:
            return
        a, b = forward.point, self.graph.point(backward.node)
        limit = self.weather.request.max_route_distance_km
        if limit is not None and forward.distance+backward.distance+self.distance(a,b)>limit+1e-9:
            return
        duration = self.distance(a, b) * 1000 / self.weather.speed
        if forward.cost + (backward.distance + self.distance(a, b)) * self.weather.config.weights.alpha_distance >= self.best_cost:
            return
        if not backward.window.contains(forward.stamp + duration):
            return
        self.stats["connection_attempts"] += 1
        edge = self.weather.edge(a, b)
        if edge.allowed(forward.stamp):
            self.eta_hint = forward.stamp + duration + backward.distance * 1000 / self.weather.speed
            self._candidate([*self.prefix(forward), *self.suffix(backward)], "bidirectional_join")

    def calibrate(self, side, label):
        layer = int(label.distance * 1000 / self.weather.speed // 1800)
        if layer < 1:
            return
        score = ((label.cost if side == "forward" else label.estimate) + self.heuristic(
            label.point if side == "forward" else self.graph.point(label.node),
            label.stamp if side == "forward" else label.window.start,
            self.end if side == "forward" else self.start))
        key = (side, layer)
        previous = self.calibration_scores.get(key, [])
        if len(previous) >= 3 and score >= max(previous):
            return
        self.calibration_scores[key] = sorted([*previous, score])[:3]
        self.calibrated.add(key)
        self.stats["eta_calibrations"] += 1
        # Up to three frontier bridges, all tested at their actual passage time.
        fs = [label] if side == "forward" else self.front_f[-3:]
        bs = [label] if side == "backward" else self.front_b[-3:]
        pairs = sorted(itertools.product(fs, bs), key=lambda pair:
                       pair[0].cost + pair[1].estimate + self.distance(pair[0].point, self.graph.point(pair[1].node)))[:2]
        for f, b in pairs:
            self.connect(f, b)
        if side == "forward":
            self.eta_hint = label.stamp + self.forward_bound(label.node, label.point) * 1000 / self.weather.speed
            self.stats["connection_attempts"] += 1
            tail = self.graph.forward_tail(label.node) if hasattr(self.graph, 'forward_tail') else [self.end]
            self._candidate([*self.prefix(label), *tail], "thirty_minute_connection")
        else:
            point = self.graph.point(label.node)
            stamp = self.departure + self.backward_bound(label.node, point) * 1000 / self.weather.speed
            self.eta_hint = stamp + label.distance * 1000 / self.weather.speed
            if label.window.contains(stamp):
                self.stats["connection_attempts"] += 1
                head = self.graph.backward_head(label.node) if hasattr(self.graph, 'backward_head') else [self.start]
                self._candidate([*head, *self.suffix(label)], "thirty_minute_connection")

    def first_corridor(self, seed=None):
        """Alternate strategy-ranked and distance-ranked arrivals on the same timed graph.

        Each bounded queue settles one arrival per node independently. Only
        geometry leaves these queues; the validator scores it at the actual
        passage times. The main search retains alternate arrival-time labels.
        """
        label_limit = integer_setting("ROUTE_PLAN_MAX_TEMPORAL_LABELS", DEFAULT_MAX_TEMPORAL_LABELS)
        capacity = min(4096, label_limit // 2) if label_limit else 4096
        if capacity == 0:
            return
        first = seed or Forward(self.graph.start, self.start, self.departure, 0., 0.)
        active = deque()
        for by_distance in (False, True):
            kernel = LocalKernel(self.algorithm)
            kernel.offer(first.node, first, first.distance if by_distance else first.cost, 0.)
            active.append((by_distance, kernel, set()))
        distance_limit = self.weather.request.max_route_distance_km
        while active:
            checkpoint()
            branch = active.popleft()
            by_distance, kernel, settled = branch
            if math.isfinite(self.best_cost) and (by_distance or self.weather.request.stop_on_first_feasible):
                continue
            label = kernel.pop()
            if label is None:
                continue
            if label.node == self.graph.goal:
                self.stats["corridor_candidates"] += 1
                if by_distance:
                    self.stats["distance_corridor_candidates"] += 1
                phase = "distance_corridor" if by_distance else "timed_corridor"
                self._candidate(self.prefix(label), "deep_corridor" if seed else phase)
                continue
            if seed:
                self.stats["deep_corridor_expanded"] += 1
            settled.add(label.node)
            self.stats["corridor_expanded"] += 1
            if by_distance:
                self.stats["distance_corridor_expanded"] += 1
            for node in self.graph.neighbours(label.node):
                # Keep processing already-discovered arrivals (including a
                # queued goal) when this branch's allocation is full.
                if node in settled or (len(kernel.rhs) >= capacity and node not in kernel.rhs):
                    continue
                end = self.graph.point(node)
                known_cost = kernel.rhs.get(node, math.inf)
                # Same dominance test as offer(), before constructing closed-cell
                # geometry or reading wind. Only this bounded proposal queue is
                # keyed by node; the main search still keeps distinct arrivals.
                length = self.distance(label.point, end)
                distance = label.distance + length
                lower = distance if by_distance else label.cost + length * self.weather.config.weights.alpha_distance
                if lower >= known_cost:
                    continue
                remaining = self.forward_bound(node, end)
                if distance_limit is not None and distance + remaining > distance_limit + 1e-8:
                    continue
                arrival = label.stamp + length * 1000 / self.weather.speed
                if arrival + remaining * 1000 / self.weather.speed > self.finish + 1e-6:
                    continue
                edge = self.weather.edge(label.point, end)
                if not edge.allowed(label.stamp):
                    continue
                cost = distance if by_distance else label.cost + self.weather.cost(edge, label.stamp)
                if cost >= known_cost:
                    continue
                hint = remaining
                if not by_distance:
                    target = self.graph.forward_target(node) if hasattr(self.graph, "forward_target") else self.end
                    hint = self.heuristic(end, arrival, target)
                kernel.offer(node, Forward(node, end, arrival, cost, distance, label), cost, hint)
            active.append(branch)
            yield

    def bounded_suffix_search(self, labels, accept, limit):
        """Continue from checked prefixes if the full tree hits the label cap.

        Release both large indexes before trying independent bounded corridors.
        Only retain ordinary nodes: virtual IDs refer to the old graph's chains.
        """
        def ranked():
            for index, label in enumerate(labels):
                if index % 1024 == 0:
                    checkpoint()
                node = label.node[2] if label.node[0] == 'leg' else label.node
                if label.pending is not None or node[0] in ('segment', 'boundary', 'range_boundary'):
                    continue
                yield self.forward_bound(label.node, label.point), label.cost, index, label

        # Give different positions and passage frames a first turn. Other exact
        # arrival times at the same node are still tried after those representatives.
        found, seeds, later = set(), [], []
        for _, _, _, label in heapq.nsmallest(min(4096, limit // 4), ranked()):
            group = (label.node, frame_time(label.stamp))
            (later if group in found else seeds).append(label)
            found.add(group)
        # A dict_values view can otherwise keep every parent chain alive.
        del labels
        self.release_search_state()
        compact = SegmentedPlanner(self.weather, self.start, self.end, self.stats['search_domain_bbox'], graph=self.graph)
        compact.algorithm, compact.accept = self.algorithm, accept
        compact.began, compact.stats = self.began, self.stats
        compact.candidate_previews = self.candidate_previews
        try:
            for seed in itertools.chain(seeds, later):
                checkpoint()
                pressure = memory_pressure()
                if pressure:
                    raise TemporalSearchExhausted('搜索达到可用内存资源上限', {**self.diagnostics(), **pressure})
                self.stats['bounded_suffix_searches'] += 1
                compact._try_deep_connection(seed)
                for index, _ in enumerate(compact.first_corridor(seed)):
                    if index % 64 == 0:
                        compact.progress()
                    if compact.best and self.weather.request.stop_on_first_feasible:
                        break
                if compact.best and self.weather.request.stop_on_first_feasible:
                    break
            if compact.best:
                compact.best.update(self.diagnostics(), planning_time_ms=(time.monotonic() - self.began) * 1000)
                return compact.best
            raise TemporalSearchExhausted('达到搜索状态上限，已检查保留的候选航段',
                                          {**self.diagnostics(), 'limit_type': 'arrival_labels'})
        finally:
            compact.release_search_state()

    def _start_deep_search(self):
        # Only live forward labels have a verified prefix at an exact passage
        # time. The rejected, full-length UI previews cannot be used as seeds.
        queue = []
        for index, (key, label) in enumerate(self.kernel.records.items()):
            if index % 1024 == 0:
                checkpoint()
            queue.append((self.forward_bound(label.node, label.point), label.cost, next(self.serial), key))
        heapq.heapify(queue)
        self.deep_frontier = queue
        # The closest label ever reached can already have been expanded. Give
        # it another, bounded suffix search with its real parent chain and ETA.
        if self.closest_prefix is not None:
            seed = self.closest_prefix[2]
            if seed.parent is not None:
                self.deep_corridor = self.first_corridor(seed)
                self._try_deep_connection(seed)
        self.closest_prefix = None

    def _try_deep_connection(self, label):
        if label.node == self.graph.goal or not label.parent:
            return
        tail = self.graph.forward_tail(label.node) if hasattr(self.graph, 'forward_tail') else [self.end]
        self.stats["deep_connection_attempts"] += 1
        stamp, start = label.stamp, label.point
        for target in tail:
            edge = self.weather.edge(start, target)
            if not edge.allowed(stamp):
                return
            start, stamp = target, stamp + edge.duration
        # The same complete-route verifier must still check the assembled path.
        self._candidate([*self.prefix(label), *tail], "deep_connection")

    def _nearest_forward(self):
        while self.deep_frontier:
            _, cost, _, key = heapq.heappop(self.deep_frontier)
            label = self.kernel.take(key, cost)
            if label is not None:
                self.stats["deep_search_pops"] += 1
                return label
        return None

    def expand_forward(self):
        deep = (self.deep_search_at is not None and self.best_cost == math.inf
                and time.monotonic() >= self.deep_search_at)
        if deep and self.deep_frontier is None:
            self._start_deep_search()
        if deep and self.deep_corridor is not None:
            if next(self.deep_corridor, False) is False:
                self.deep_corridor = None
        elif self.corridor is not None:
            if next(self.corridor, False) is False:
                self.corridor = None
        label = None
        count = self.stats["forward_expanded"]
        # Keep one in four turns for ordinary cost and reverse-window order.
        # Neither a dead end nor an earlier arrival can delete another label.
        if deep and (not self.stats["deep_search_pops"] or count % 4):
            label = self._nearest_forward()
        probe_tail = label is not None and self.stats["deep_search_pops"] % 32 == 1
        if (label is None and self.use_window_hints and count >= 128 and count % 4 == 0
                and (not deep or count % 8 == 0) and self.best_cost == math.inf):
            update = self.pending_hint or self.reverse_windows.update()
            if update:
                revision, targets = update
                self.window_order.replace(targets,self.kernel)
                self.hint_version = revision
                self.pending_hint = None
                self.stats["window_hint_updates"] += 1
            label,on_time = self.window_order.pop(self.kernel)
            if label is not None:
                self.stats["window_hint_pops"] += 1
                self.stats["window_hint_on_time_pops"] += int(on_time)
        if label is None:
            label = self.kernel.pop()
        if label is None:
            return False
        self.stats["forward_expanded"] += 1
        self.track_expansion("forward", label.point)
        self.front_f.append(label)
        self.front_f = self.front_f[-32:]
        self.weather.read_region(label.point, label.stamp)
        for backward in self.backward_at.get(label.node, ()):
            self.connect(label, backward)
        if label.node == self.graph.goal:
            self._candidate(self.prefix(label), "deep_goal" if deep else "forward_goal")
            return True
        self.calibrate("forward", label)
        remaining = frame_time(label.stamp) + STEP - label.stamp
        for node in [label.pending] if label.pending is not None else self.graph.neighbours(label.node):
            end = self.graph.point(node)
            edge = self.weather.edge(label.point, end)
            if edge.duration < 1e-8:
                self._offer_f(Forward(node, end, label.stamp, label.cost, label.distance, label))
                continue
            pending = None
            if edge.duration > remaining + 1e-6:
                end = cut_edge(label.point, end, remaining * self.weather.speed / 1000)
                pending = node
                node = self.graph.boundary(end, pending) if hasattr(self.graph, 'boundary') else ("boundary", end)
                edge = self.weather.edge(label.point, end)
            if not edge.allowed(label.stamp):
                continue
            self.stats["max_forward_segment_seconds"] = max(self.stats["max_forward_segment_seconds"], edge.duration)
            cost = label.cost + self.weather.cost(edge, label.stamp)
            arrived = label.stamp + edge.duration
            boundary = frame_time(label.stamp) + STEP
            if abs(arrived - boundary) < 1e-6:
                arrived = boundary  # float arithmetic only; no waiting duration
            self._offer_f(Forward(node, end, arrived, cost,
                                  label.distance + edge.distance_km, label, pending))
        if probe_tail:
            self._try_deep_connection(label)
        return True

    def expand_backward(self):
        queue = self.reverse_queue
        if not queue or self.stats["backward_expanded"] % 8 == 7 and self.alternative_queue:
            queue = self.alternative_queue
        if not queue:
            return False
        _, _, label = heapq.heappop(queue)
        self.stats["backward_expanded"] += 1
        self.front_b.append(label)
        self.front_b = self.front_b[-32:]
        point = self.graph.point(label.node)
        if self.use_window_hints and self.stats["backward_expanded"] % 8 == 0:
            self.reverse_windows.observe(label,point)
        self.track_expansion("backward", point)
        self.weather.read_region(point, (label.window.start + label.window.end) / 2)
        for forward in self.forward_at.get(label.node, ()):
            self.connect(forward, label)
        if label.node == self.graph.start and label.window.contains(self.departure):
            self._candidate(self.suffix(label), "reverse_start")
        self.calibrate("backward", label)
        # Neighbours are predecessors on this symmetric spatial graph. Edge
        # direction remains predecessor -> current (never reversed wind cost).
        for node in self.graph.predecessors(label.node):
            before = self.graph.point(node)
            edge = self.weather.edge(before, point)
            if edge.duration < 1e-8:
                continue
            domain = shift(label.window, -edge.duration)
            domain = _intersection(domain, Interval(self.departure + self.backward_bound(node, before) * 1000 / self.weather.speed,
                                                    self.finish - edge.duration))
            if domain is None:
                continue
            for safe in self.weather.safe_departures(edge, domain):
                estimate = self.weather.cost(edge, (safe.start + safe.end) / 2)
                self._offer_b(Backward(node, safe, label.distance + edge.distance_km,
                                       label.estimate + estimate, label))
        return True

    def progress(self, force=False):
        now = time.monotonic()
        if not force and now - self.last_progress < 1.:
            return
        self.last_progress = now
        if getattr(self.weather.request, "optimize_during_display", False) or self.candidate_previews is not None:
            # Keep the ranked complete candidates separate from partial search frontiers.
            counts = {key:self.stats[key] for key in FIRST_SEARCH_COUNTERS if key in self.stats}
            counts.update(expanded_nodes=self.expanded, elapsed_seconds=now-self.began,
                          arrival_labels=self.stats["forward_labels"]+self.stats["backward_labels"],
                          weather={"full_field_load_seconds":self.weather.stats["full_field_load_seconds"]})
            cards = self.candidate_previews.cards if self.best is None and self.candidate_previews is not None else ()
            search_progress({"model": MODEL, "forward": [], "backward": [],
                             "statistics": counts, "candidate_previews": cards})
            return
        def representatives(labels, side):
            result, seen = [], set()
            ordered = sorted(labels, key=lambda item: (self.distance(item.point if side == "forward" else self.graph.point(item.node),
                                                                    self.end if side == "forward" else self.start)))
            for label in ordered:
                path = self.prefix(label) if side == "forward" else self.suffix(label)
                if len(path) < 2:
                    continue
                # Display dedup does not prune the search state.
                cells = tuple((int(np.abs(self.weather.grid.lats - p[1]).argmin()),
                               int(np.abs(self.weather.grid.lons - p[0]).argmin())) for p in path)
                if cells in seen:
                    continue
                seen.add(cells)
                result.append({"direction": side, "points": path,
                               "at": iso(label.stamp) if side == "forward" else None,
                               "time_window": {"start": iso(label.window.start), "end": iso(label.window.end)} if side == "backward" else None})
                if len(result) == 3:
                    break
            return result
        search_progress({"model": MODEL, "forward": representatives(self.front_f, "forward"),
                         "backward": representatives(self.front_b, "backward"), "eta_hint": iso(self.eta_hint),
                         "preview_context": {"dataset_id": self.weather.dataset.dataset_id,
                             "source": self.weather.dataset.source, "level": self.weather.request.level,
                             "departure_at": iso(self.departure), "average_ground_speed_mps": self.weather.speed,
                             "frame_times": [iso(stamp) for stamp, _ in self.weather.dataset.frames],
                             "wind_time_model": self.weather.dataset.time_model},
                         "statistics": self.diagnostics()})

    def diagnostics(self):
        return {**self.stats, "arrival_labels": self.stats["forward_labels"] + self.stats["backward_labels"],
                "process_peak_memory_mb": process_peak_memory_mb(),
                "expanded_nodes": self.expanded, "elapsed_seconds": time.monotonic() - self.began,
                "weather": self.weather.diagnostics(), "temporal_search_model": MODEL}

    def release_search_state(self):
        """Drop task trees explicitly; do not wait for cyclic garbage collection.

        Matching generators retain the coordinator, and cached edges retain
        their weather owner. Diagnostics/results are kept independently.
        """
        began=time.monotonic()
        for generator in getattr(self,'joins',()):
            generator.close()
        if self.corridor is not None:
            self.corridor.close()
            self.corridor = None
        if self.deep_corridor is not None:
            self.deep_corridor.close()
        self.deep_frontier = self.deep_corridor = self.closest_prefix = None
        for name in ('forward_at','backward_at','reverse_coverage','reverse_queue','alternative_queue',
                     'front_f','front_b','tried','calibrated','labels','buckets','f_times','b_windows',
                     'joins','pending','covered','ids','delta','candidates','calibration_scores'):
            value=getattr(self,name,None)
            if value is not None: value.clear()
        kernel=getattr(self,'kernel',None)
        if kernel is not None:
            for name in ('queue','g','rhs','records'): getattr(kernel,name).clear()
        graph=self.graph
        if isinstance(graph,NativeGraph):
            anchors={node:graph.anchors[node] for node in (graph.start,graph.goal)}
            graph.anchors.clear();graph.anchors.update(anchors)
            graph.virtual.clear();graph.chains.clear()
        elif hasattr(graph, 'clear'):
            graph.clear()
        self.weather.edges.clear()
        self.weather.vectors.clear()
        self.wind_guidance=None
        self.window_order.queue.clear()
        self.window_order.distances.clear()
        self.window_order.offered.clear()
        self.window_order.visited.clear()
        self.window_order.targets=()
        self.pending_hint=None
        self.reverse_windows.slots.clear()
        self.future=None
        self.accept=None
        self.stats['search_state_release_seconds']=time.monotonic()-began

    def search(self, algorithm="wa_lpa_star", accept=None):
        self.algorithm = "astar" if algorithm == "a_star" else algorithm
        self.kernel, self.accept = LocalKernel(self.algorithm), accept
        self.next_arrival = self.eta_hint
        self.calibration_scores = {}
        self._offer_f(Forward(self.graph.start, self.start, self.departure, 0., 0.))
        self.enable_arrivals()
        self.enable_arrivals()
        self.enable_arrivals()
        next_enable = time.monotonic() + .5
        for points in self.weather.request.seed_routes:
            self._candidate(points,'cached_seed')
            if self.best is not None and self.weather.request.stop_on_first_feasible:
                break
        self.progress(force=True)
        limit = integer_setting("ROUTE_PLAN_MAX_TEMPORAL_LABELS", DEFAULT_MAX_TEMPORAL_LABELS)
        # Production keeps the enclosing 7200s budget. A separate, opt-in
        # comparison budget is used by isolated benchmarks, never silently
        # imposed on normal searches.
        improvement = integer_setting("ROUTE_PLAN_SEGMENTED_IMPROVEMENT_SECONDS", 0)
        while self.kernel.queue or self.reverse_queue or self.alternative_queue or self.next_arrival <= self.finish:
            if self.best is not None and self.weather.request.stop_on_first_feasible:
                self.stats["stop_reason"] = "first_feasible"
                break
            checkpoint()
            if self.expanded % 128 == 0:
                pressure = memory_pressure()
                if pressure:
                    raise TemporalSearchExhausted("搜索达到可用内存资源上限；保留已验证结果", {**self.diagnostics(), **pressure})
            if limit and self.stats["forward_labels"] + self.stats["backward_labels"] >= limit:
                if self.deep_search_at is not None and self.best is None and limit >= 64:
                    return self.bounded_suffix_search(itertools.chain.from_iterable(self.forward_at.values()), accept, limit)
                raise TemporalSearchExhausted("搜索达到时间标签资源上限；保留已验证结果", {**self.diagnostics(), "limit_type": "arrival_labels"})
            # Activate another arrival frame without preloading its weather.
            if time.monotonic() >= next_enable or not self.reverse_queue:
                self.enable_arrivals()
                next_enable = time.monotonic() + .5
            moved_f = self.expand_forward()
            if self.best is not None and self.weather.request.stop_on_first_feasible:
                self.stats["stop_reason"] = "first_feasible"
                break
            moved_b = self.expand_backward()
            if self.best is not None and self.weather.request.stop_on_first_feasible:
                self.stats["stop_reason"] = "first_feasible"
                break
            self.progress()
            if self.best is not None and self.best_cost <= self.forward_bound(self.graph.start, self.start) * self.weather.config.weights.alpha_distance + 1e-8:
                self.stats["stop_reason"] = "objective_lower_bound_reached"
                break
            if self.best is not None and not self.kernel.queue:
                # Every forward local state capable of improving the incumbent
                # has been processed. No need to enumerate unrelated future
                # reverse windows after the forward frontier has closed.
                self.stats["stop_reason"] = "forward_frontier_exhausted"
                break
            if improvement and self.best is not None and time.monotonic() - self.best_stamp >= improvement:
                self.stats["stop_reason"] = "bounded_candidate_comparison"
                break
            if not moved_f and not moved_b and self.next_arrival > self.finish:
                break
        self.progress()
        if self.best is None:
            raise TemporalSearchExhausted("当前时空图中未找到可行航线", {**self.diagnostics(), "limit_type": "exhausted_graph"})
        self.best.update(self.diagnostics(), planning_time_ms=(time.monotonic() - self.began) * 1000)
        return self.best

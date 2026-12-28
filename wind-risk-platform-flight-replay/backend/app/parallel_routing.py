"""Coordinator for persistent forward/reverse search processes.

Only the coordinator publishes, and only its validation thread accepts a
complete, retimed, independently checked route. Frontier geometry is separate.
"""
from bisect import bisect_left, bisect_right, insort
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, wait as wait_for_validation
from contextvars import copy_context
import math
from multiprocessing.connection import wait
import os
import time
from uuid import uuid4
from threading import Event

from .direction_pool import direction_pool, direction_lease
from .forecast_transport import describe_dataset
from .planning_control import checkpoint, current_control, planning_scope, PlanningTimedOut
from .planning_limits import DEFAULT_MAX_TEMPORAL_LABELS, integer_setting, memory_pressure
from .route_refinement import RouteRefiner, clean_points
from .route_service import EARTH_RADIUS_KM
from .segmented_routing import CORRIDOR_COUNTERS, DEEP_COUNTERS, SegmentedPlanner, Forward, Backward, MODEL
from .temporal_routing import TemporalSearchExhausted


class ParallelPlanner(SegmentedPlanner):
    def __init__(self, weather, start, end, bbox, max_grid_cells=0):
        super().__init__(weather, start, end, bbox, max_grid_cells)
        self.bbox = bbox
        self.labels = {"forward": {}, "backward": {}}
        self.buckets = {"forward": defaultdict(set), "backward": defaultdict(set)}
        self.covered = {"forward": set(), "backward": set()}
        self.latest_id = {"forward": -1, "backward": -1}
        # A valid 600 s connector can only reach the same or an adjacent bin.
        # Use the widest longitude excursion on this grid, including near poles.
        self.join_seconds = 600 + 1e-6
        angle = min(math.pi, self.weather.speed * self.join_seconds / (1000 * EARTH_RADIUS_KM))
        self.lat_span = max(1e-9, math.degrees(angle) + 1e-10)
        latitude = math.radians(max(abs(float(v)) for v in self.weather.grid.lats))
        longitude_span = (180. if latitude + angle >= math.pi/2 else
                          math.degrees(math.asin(min(1., math.sin(angle)/math.cos(latitude)))))
        self.lon_bins = max(1, math.floor(360/max(1e-9, longitude_span)))
        self.f_times, self.b_windows = defaultdict(list), defaultdict(list)
        self.joins, self.pending = deque(), deque()
        self.worker_stats = {}
        self.intervals = {"forward": [], "backward": []}
        self.future = None
        self.initial_connection_tried = False
        self.validation_turn = 0
        self.stats.update(empty_join_queries_avoided=0, indexed_join_queries=0,
                          validation_submissions=0, validation_without_result=0, validation_seconds=0.)

    def cell(self, point):
        return math.floor(point[1]/self.lat_span), math.floor((point[0]+180)*self.lon_bins/360) % self.lon_bins

    def adjacent(self, cell):
        row, col = cell
        for r in (row-1, row, row+1):
            for c in (col-1, col, col+1):
                yield r, c % self.lon_bins

    def index_label(self, side, label, point, identifier):
        cell = self.cell(point)
        if side == "forward":
            first = last = label.stamp
            query_start, query_end = first, last + self.join_seconds
            opposite = "backward"
            insort(self.f_times[label.node], (label.stamp, identifier, label))
        else:
            first, last = label.window.start, label.window.end
            query_start, query_end = math.nextafter(first, -math.inf) - self.join_seconds, last
            opposite = "forward"
        self.latest_id[side] = identifier
        for frame in range(math.floor(first/600), math.floor(last/600)+1):
            if side == "backward":
                self.b_windows[label.node, frame].append((identifier,label))
            nodes = self.buckets[side][cell, frame]
            if not nodes:
                self.covered[side].update((near, frame) for near in self.adjacent(cell))
            nodes.add(label.node)
        frames = range(math.floor(query_start/600), math.floor(query_end/600)+1)
        if any((cell, frame) in self.covered[opposite] for frame in frames):
            # The later insertion owns this pair. A lazy iterator must not also
            # join labels inserted AFTER it was scheduled.
            self.joins.append(self.matching(label, side, cell, frames, opposite, self.latest_id[opposite]))
            self.stats["indexed_join_queries"] += 1
        else:
            self.stats["empty_join_queries_avoided"] += 1

    def matching(self, label, side, cell, frames, opposite, cutoff):
        nodes = set()
        for near in self.adjacent(cell):
            for frame in frames:
                nodes.update(self.buckets[opposite].get((near,frame), ()))
        if side == "forward":
            for node in nodes:
                point = self.graph.point(node)
                duration = self.distance(label.point, point) * 1000 / self.weather.speed
                if duration > self.join_seconds:
                    continue
                stamp = label.stamp + duration
                for identifier, backward in self.b_windows.get((node, int(stamp // 600)), ()):
                    if identifier > cutoff:
                        break
                    if backward.window.contains(stamp):
                        yield label, backward
        else:
            point = self.graph.point(label.node)
            for node in nodes:
                duration = self.distance(self.graph.point(node), point) * 1000 / self.weather.speed
                if duration > self.join_seconds:
                    continue
                values = self.f_times[node]
                lo = bisect_left(values, (math.nextafter(label.window.start, -math.inf) - duration, -1))
                hi = bisect_right(values, (math.nextafter(label.window.end, math.inf) - duration, math.inf))
                for _, identifier, forward in values[lo:hi]:
                    if identifier <= cutoff and label.window.contains(forward.stamp + duration):
                        yield forward, label

    def ingest(self, value):
        side = value["role"]
        expanded_seconds = self.worker_stats.get(side, {}).get("expansion_seconds", 0.)
        self.worker_stats[side] = {key: value[key] for key in ("pid", "weather", "peak_memory_mb")}
        self.worker_stats[side]["expansion_seconds"] = expanded_seconds + value["end"] - value["start"]
        self.worker_stats[side].update({key:value['statistics'][key] for key in
            ('wind_guidance_model','wind_guidance_seconds') if key in value['statistics']})
        self.intervals[side].append((value["start"], value["end"]))
        self.intervals[side] = self.intervals[side][-64:]
        stats = value["statistics"]
        for key in (f"{side}_expanded", f"{side}_labels"):
            self.stats[key] = stats[key]
        if side == "forward":
            for key in (*CORRIDOR_COUNTERS, *DEEP_COUNTERS, "window_hint_updates", "window_hint_pops", "window_hint_on_time_pops"):
                self.stats[key] = stats.get(key, 0)
        self.stats[f"{side}_expanded_bbox"] = stats[f"{side}_expanded_bbox"]
        self.stats["max_forward_segment_seconds"] = max(self.stats["max_forward_segment_seconds"], stats["max_forward_segment_seconds"])
        self.stats["reverse_windows_enabled"] = max(self.stats["reverse_windows_enabled"], stats["reverse_windows_enabled"])
        self.stats["retained_suffix_alternatives"] = max(self.stats["retained_suffix_alternatives"], stats["retained_suffix_alternatives"])
        self.stats["eta_calibrations"] = max(self.stats["eta_calibrations"], stats["eta_calibrations"])
        for record in value["records"]:
            parent = self.labels[side].get(record["parent"])
            # Stable virtual geometry is metadata, not a weather array.
            self.graph.anchors[record["node"]] = record["point"]
            if side == "forward":
                label = Forward(record["node"], record["point"], record["stamp"], record["cost"], record["distance"], parent, record["pending"])
            else:
                label = Backward(record["node"], record["window"], record["distance"], record["estimate"], parent, record["serial"])
            self.labels[side][record["id"]] = label
            self.index_label(side, label, record["point"], record["id"])
        front = self.front_f if side == "forward" else self.front_b
        front.extend(self.labels[side][record["id"]] for record in value["records"][-32:])
        del front[:-32]
        for candidate in value["candidates"]:
            self._candidate(candidate["points"], candidate["search_phase"])
        if not self.initial_connection_tried and self.expanded:
            self.initial_connection_tried = True
            self._candidate(self.weather.request.required_waypoints or [self.start, self.end], "early_temporal_connection")

    def _candidate(self, points, via):
        points = clean_points(points)
        key = tuple(points)
        if len(points) < 2 or key in self.tried:
            return
        self.tried.add(key)
        self.pending.append(dict(points=points, planner_type=self.algorithm, search_phase=via,
                                 temporal_search_model=MODEL, expanded_nodes=self.expanded,
                                 arrival_labels=self.stats["forward_labels"] + self.stats["backward_labels"],
                                 planning_time_ms=(time.monotonic() - self.began) * 1000))

    def connect(self, forward, backward):
        if not self.compatible(forward, backward):
            return
        a, b = forward.point, self.graph.point(backward.node)
        limit = self.weather.request.max_route_distance_km
        if limit is not None and forward.distance+backward.distance+self.distance(a,b)>limit+1e-9:
            return
        duration = self.distance(a, b) * 1000 / self.weather.speed
        if not backward.window.contains(forward.stamp + duration):
            return
        if forward.cost + (backward.distance + self.distance(a, b)) * self.weather.config.weights.alpha_distance >= self.best_cost:
            return
        self.stats["connection_attempts"] += 1
        # Full weather checking belongs to the validation thread; receiving
        # frontier batches must never wait for a cold source-variable decode.
        before = len(self.pending)
        self._candidate([*self.prefix(forward), *self.suffix(backward)], "bidirectional_join")
        if len(self.pending) > before:
            self.pending[-1]['connection_check'] = {'points': [a,b], 'departure': forward.stamp}

    def drain_joins(self):
        deadline = time.monotonic() + .02
        while self.joins and len(self.pending) < 128 and time.monotonic() < deadline:
            checkpoint()
            try:
                forward, backward = next(self.joins[0])
            except StopIteration:
                self.joins.popleft()
                continue
            self.connect(forward, backward)

    def diagnostics(self):
        result = super().diagnostics()
        overlap = sum(max(0., min(b, d) - max(a, c)) for a, b in self.intervals["forward"] for c, d in self.intervals["backward"])
        return {**result, "execution_mode": "parallel_processes", "direction_workers": self.worker_stats,
                "observed_parallel_overlap_seconds": overlap,
                "pending_connections": len(self.joins), "pending_validations": len(self.pending)}

    def _accept_default(self, candidate):
        points, cost, refinement = RouteRefiner(self.weather, candidate["points"]).finish()
        if not math.isfinite(cost):
            return None
        from .route_jobs import candidate_score
        result = {**candidate, "points": points, "objective_cost": cost,
                  "distance_km": sum(self.distance(a, b) for a, b in zip(points, points[1:])),
                  "shape_quality": refinement["after"], "refinement": refinement,
                  "analysis": {"navigation_allowed": True}}
        return result if self.best is None or candidate_score(result) < candidate_score(self.best) else None

    def search(self, algorithm="wa_lpa_star", accept=None):
        try:
            with direction_lease():
                try:
                    return self._search(algorithm, accept)
                except TemporalSearchExhausted as exc:
                    limit = integer_setting("ROUTE_PLAN_MAX_TEMPORAL_LABELS", DEFAULT_MAX_TEMPORAL_LABELS)
                    if (self.deep_search_at is None or self.best is not None or limit < 64
                            or exc.diagnostics.get('limit_type') != 'arrival_labels' or memory_pressure()):
                        raise
                    # Both direction processes and the validator have stopped.
                    return self.bounded_suffix_search(self.labels['forward'].values(), accept, limit)
        finally:
            self.release_search_state()

    def _search(self, algorithm="wa_lpa_star", accept=None):
        from .route_jobs import candidate_score
        self.algorithm = "astar" if algorithm == "a_star" else algorithm
        token, pool = uuid4().hex, direction_pool()
        before = time.monotonic()
        dataset_spec = describe_dataset(self.weather.dataset)
        self.stats["transport_prepare_seconds"] = time.monotonic() - before
        workers = pool.acquire()
        done, sent = set(), set()
        validator = ThreadPoolExecutor(max_workers=1, thread_name_prefix="route-validation")
        control = current_control()
        deadline = control.deadline if control else time.monotonic() + 7200
        validation_stop = Event()
        class ValidationCancel:
            def is_set(self):
                return validation_stop.is_set() or bool(control and control.cancel.is_set())
        def validate(value):
            started = time.monotonic()
            with planning_scope(deadline, ValidationCancel()):
                result = None
                try:
                    connection = value.get('connection_check')
                    if not connection or self.weather.edge(*connection['points']).allowed(connection['departure']):
                        candidate = {key: item for key, item in value.items() if key != 'connection_check'}
                        result = (accept or self._accept_default)(candidate)
                finally:
                    self.stats['validation_seconds'] += time.monotonic() - started
                if result is None:
                    self.record_candidate_preview(value["points"])
                return result
        compare_seconds = integer_setting("ROUTE_PLAN_SEGMENTED_IMPROVEMENT_SECONDS", 0)
        frontier_closed = False
        latest_windows = None
        sent_version = acknowledged_version = 0
        try:
            worker_request = self.weather.request.model_dump(mode="json", exclude={"include_candidate_previews"})
            for role, item in workers.items():
                item["connection"].send(dict(type="start", token=token, dataset=dataset_spec,
                    request=worker_request, bbox=self.bbox,
                    algorithm=self.algorithm, deadline=deadline, weather_loading_mode=self.weather.loading_mode,
                    use_window_hints=self.use_window_hints, deep_search_at=self.deep_search_at))
                sent.add(role)
                # A short search can close before the other direction's first
                # batch. Track the assigned process without claiming expansion.
                self.worker_stats[role] = {"pid": item["process"].pid, "awaiting_first_batch": True}
            for points in self.weather.request.seed_routes:
                self._candidate(points,'cached_seed')
            while True:
                checkpoint()
                limit = integer_setting("ROUTE_PLAN_MAX_TEMPORAL_LABELS", DEFAULT_MAX_TEMPORAL_LABELS)
                if limit and self.stats["forward_labels"] + self.stats["backward_labels"] >= limit:
                    raise TemporalSearchExhausted("搜索达到时间标签资源上限；保留已验证结果", {**self.diagnostics(), "limit_type": "arrival_labels"})
                pressure = memory_pressure()
                if pressure:
                    raise TemporalSearchExhausted("搜索达到可用内存资源上限；保留已验证结果", {**self.diagnostics(), **pressure})
                channels = [item["connection"] for role, item in workers.items() if role not in done]
                # Backpressure bounds candidate backlog without discarding search labels.
                ready = wait(channels, timeout=.005) if channels and len(self.pending) < 128 else []
                for channel in ready:
                    try:
                        value = channel.recv()
                    except (EOFError, OSError) as exc:
                        raise RuntimeError("双向搜索工作进程异常退出") from exc
                    if value.get("token") != token:
                        continue
                    if value.get('dataset_id') != self.weather.dataset.dataset_id:
                        raise RuntimeError('双向工作进程返回了不同预报版本')
                    if value["type"] == "batch":
                        if not frontier_closed:
                            self.ingest(value)
                            if value["role"]=="backward" and value.get("reverse_windows"):
                                latest_windows=value["reverse_windows"]
                            if value["role"]=="forward":
                                acknowledged_version=value.get("hint_version",0)
                    elif value["type"] == "done":
                        done.add(value["role"])
                    elif value["type"] == "error":
                        if frontier_closed and value["error"] == "PlanningCancelled":
                            continue
                        if value["error"] in {"MemoryError", "TemporalSearchExhausted"}:
                            raise TemporalSearchExhausted(value["message"], {**self.diagnostics(),
                                "limit_type": "available_memory", **value.get("diagnostics", {})})
                        if value['error']=='PlanningTimedOut':
                            raise PlanningTimedOut()
                        raise RuntimeError(value["message"] or value["error"])
                # One small advisory message in flight. A slow forward worker
                # coalesces updates instead of blocking the coordinator's pipe.
                if (latest_windows and not frontier_closed and "forward" not in done and self.best is None
                        and sent_version==acknowledged_version and latest_windows[0]>sent_version):
                    workers["forward"]["connection"].send(dict(type="reverse_windows",token=token,
                        dataset_id=self.weather.dataset.dataset_id,update=latest_windows))
                    sent_version=latest_windows[0]
                self.drain_joins()
                if self.future and self.future.done():
                    result = self.future.result()
                    self.future = None
                    if result is None:
                        self.stats["validation_without_result"] += 1
                    if result and (self.best is None or candidate_score(result) < candidate_score(self.best)):
                        self.best, self.best_cost = result, result["objective_cost"]
                        self.eta_hint = self.departure + result['distance_km'] * 1000 / self.weather.speed
                        self.best_stamp = self.best_stamp or time.monotonic()
                        self.stats["complete_candidates"] += 1
                        self.stats["first_feasible_seconds"] = self.stats["first_feasible_seconds"] or time.monotonic() - self.began
                        if self.weather.request.stop_on_first_feasible:
                            self.stats["stop_reason"] = "first_feasible"
                            break
                        for role, item in workers.items():
                            if role not in done:
                                item["connection"].send(dict(type="bound", token=token, value=self.best_cost))
                if self.future is None and self.pending:
                    self.validation_turn += 1
                    # Verified goal arrivals and local joins get first access
                    # to validation; a fair oldest-first slot retains remote
                    # proposals rather than letting them block the first route.
                    priorities = {'deep_goal':-3, 'deep_corridor':-3, 'deep_connection':-3,
                                  'cached_seed':-2, 'timed_corridor':-1, 'distance_corridor':-1,
                                  'forward_goal':0, 'reverse_start':0, 'bidirectional_join':1,
                                  'early_temporal_connection':1, 'thirty_minute_connection':2}
                    index = (0 if self.validation_turn % 8 == 0 else min(range(len(self.pending)),
                        key=lambda i: priorities.get(self.pending[i]['search_phase'], 2)))
                    value = self.pending[index]
                    del self.pending[index]
                    context = copy_context()
                    self.stats["validation_submissions"] += 1
                    self.future = validator.submit(context.run, validate, value)
                if self.future is not None and (len(self.pending) >= 128 or not channels and not self.joins):
                    # Backpressure stops pipe reads. Yield the GIL/CPU to the
                    # validator instead of polling an unfinished future in a tight loop.
                    wait_for_validation((self.future,), timeout=.005)
                self.progress()
                if self.best and self.best_cost <= self.forward_bound(self.graph.start, self.start) * self.weather.config.weights.alpha_distance + 1e-8:
                    self.stats["stop_reason"] = "objective_lower_bound_reached"
                    break
                if self.best and compare_seconds and time.monotonic() - self.best_stamp >= compare_seconds:
                    self.stats["stop_reason"] = "bounded_candidate_comparison"
                    break
                if "forward" in done and not self.future and not self.pending and not self.joins and self.best:
                    self.stats["stop_reason"] = "forward_frontier_exhausted"
                    break
                if "forward" in done and self.best and not frontier_closed:
                    frontier_closed = True
                    pool.cancel.set()
                if len(done) == 2 and not self.future and not self.pending and not self.joins:
                    self.stats["stop_reason"] = "exhausted_graph"
                    break
        finally:
            validation_stop.set()
            self.stats.update(pool.release(token, done | (set(workers) - sent)))
            # Validation observes validation_stop at all geometry checkpoints.
            # Join it before releasing task-owned arrays and search indexes.
            validator.shutdown(wait=True, cancel_futures=True)
        if self.best is None:
            raise TemporalSearchExhausted("当前时空图中未找到可行航线", {**self.diagnostics(), "limit_type": "exhausted_graph"})
        self.best.update(self.diagnostics(), planning_time_ms=(time.monotonic() - self.began) * 1000)
        return self.best

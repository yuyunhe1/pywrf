"""Owned, bounded joint departure-time / ordered-waypoint recommendations."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextvars import copy_context
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
from queue import Queue, Empty
from threading import Event, RLock
from time import monotonic

from .direction_pool import direction_lease
from .flight_replay import build_profile
from .gfs_provider import _current_utc
from .local_weather import LocalWeather, preserves_waypoints
from .models import FlightProfileRequest
from .planning_control import (checkpoint, current_control, planning_scope,
    PlanningCancelled, PlanningTimedOut)
from .planning_limits import memory_pressure, seconds_setting
from .range_evaluation import RouteRangeEvaluation, PEAK_MODEL, SELECTION_MODEL, PEAK_TOLERANCE
from .range_screen import CorridorScreen, bypass, diverse_times
from .range_grid import GridProbe, reachable_minutes
from .route_context import geometry_route
from .route_options import build_strategy_cost_config
from .route_service import haversine_km
from .search_estimate import range_seconds
from .temporal_plan_service import compute_temporal_plan
from .wrf_timeline import iso


def epoch(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def geometry_key(points):
    return hashlib.sha256(json.dumps(points, separators=(',', ':')).encode()).hexdigest()


def short_route_score(plan):
    mean = plan['analysis'].get('mean_wind_speed')
    return (plan['distance_km'], plan['max_contact_wind_speed_mps'],
            mean if mean is not None and math.isfinite(mean) else math.inf,
            epoch(plan['departure_at']), geometry_key(plan['points']))


def prioritize_lowest_peak(choices):
    """Reserve slot one for the calmest flight; keep shorter alternatives in order.

    The input is distance-ordered (or the previous winner and that same order).
    Stable ties therefore favour the shorter flight, even after cards expire.
    """
    if choices:
        index = min(range(len(choices)), key=lambda i: choices[i]['max_contact_wind_speed_mps'])
        if index:
            choices.insert(0, choices.pop(index))


def spread_order(values):
    """Cover both ends, then bisect the largest unchecked time gaps."""
    values = sorted(set(values))
    if not values:
        return []
    result = [values[0]]
    if len(values) > 1:
        result.append(values[-1])
    queue = deque([(1, len(values)-2)])
    while queue:
        a, b = queue.popleft()
        if a > b:
            continue
        mid = (a+b)//2
        result.append(values[mid])
        queue.extend([(a, mid-1), (mid+1, b)])
    return result


class DepartureRangeWorkflow:
    def __init__(self, request, dataset, report, publish, now=None):
        self.request, self.dataset, self.report, self.publish = request, dataset, report, publish
        self.now = now or _current_utc
        self.control = current_control()
        self.lock, self.stopped = RLock(), Event()
        self.start, self.end = request.departure_start_at.timestamp(), request.departure_end_at.timestamp()
        self.version = request.baseline_version or geometry_key([request.required_waypoints, self.start, self.end, dataset.dataset_id])
        self.candidates, self.materials, self.attempts = {}, {}, []
        self.pending_geometry, self.queued_geometry = Queue(), set()
        self.improvements, self.seen_tasks = deque(), set()
        self.peak_reference, self.revision, self.signature = None, 0, None
        self.best = None
        self.started = monotonic()
        self.queue_seconds = None
        self.fast_attempt_seconds = 4.
        self.attempted_minutes = set()
        self.possible_minutes = None
        self.attempt_seconds = seconds_setting('ROUTE_PLAN_DEPARTURE_ATTEMPT_SECONDS', 60)
        self.report(dict(mode='departure_range', stage='range_search', recommendations=[], attempts=[],
            baseline_version=self.version, dataset_id=dataset.dataset_id, selection_model=SELECTION_MODEL,
            peak_tolerance_mps=PEAK_TOLERANCE, departure_start_at=iso(self.start), departure_end_at=iso(self.end),
            message='正在限定时间段内共同比较低风路线与起飞时刻'))

    def update_attempt(self, record, **changes):
        with self.lock:
            record.update(changes)
            if self.request.compare_before_drawing:
                # The interactive page needs a scalar estimate and the final
                # options, not every worker's weather and validation history.
                if 'queue_wait_seconds' in changes:
                    self.attempted_minutes.add(record['departure_at'])
                    if self.queue_seconds is None:
                        self.queue_seconds = record['queue_wait_seconds']
                    phase = 'probe' if record['phase'] == 'probe' else 'deep'
                    self.report(dict(range_phase='compare' if self.best else phase,
                        search_round=len(self.attempts), round_started_seconds=monotonic()-self.started,
                        round_budget_seconds=min(self.attempt_seconds, self.fast_attempt_seconds) if phase=='probe' else self.attempt_seconds,
                        compared_departure_minutes=len(self.attempted_minutes),
                        unsearched_departure_minutes=max(0,self.total_minutes-len(self.attempted_minutes)),
                        queue_wait_seconds=self.queue_seconds))
                return
            attempted = {epoch(row['departure_at']) for row in self.attempts}
            self.report({'attempts': deepcopy(self.attempts), 'compared_departure_minutes': len(attempted),
                'unsearched_departure_minutes': max(0, getattr(self, 'total_minutes', len(attempted))-len(attempted))})

    def register(self, candidate):
        """Only independent full-flight certificates enter the comparison pool."""
        checkpoint()
        peak = candidate.get('max_contact_wind_speed_mps')
        departure = epoch(candidate['departure_at'])
        if (candidate.get('analysis', {}).get('navigation_allowed') is not True or peak is None or
                not math.isfinite(peak) or peak >= self.request.thresholds.max_route_wind_speed_mps or
                not max(self.start, self.now().timestamp()) <= departure <= self.end or
                not preserves_waypoints(candidate['points'], self.request.required_waypoints)):
            return
        candidate = deepcopy(candidate)
        candidate.update(objective_model=SELECTION_MODEL, objective_cost=peak)
        candidate['analysis'].update(max_wind_speed=peak, max_contact_wind_speed_mps=peak, peak_wind_model=PEAK_MODEL)
        candidate['flight_profile']['analysis'].update(candidate['analysis'])
        key = geometry_key(candidate['points'])
        with self.lock:
            self.candidates[key, departure] = candidate
            if key not in self.queued_geometry:
                self.queued_geometry.add(key)
                self.pending_geometry.put((key, candidate))
            self.refresh()

    def refresh(self, final=False):
        with self.lock:
            now = self.now().timestamp()
            values = [v for v in self.candidates.values() if epoch(v['departure_at']) >= now]
            if not values:
                self.best = None
                self.report({'recommendations': [], 'recommended_departure_expired': bool(self.candidates)})
                return
            reference = min(v['max_contact_wind_speed_mps'] for v in values)
            changed_reference = self.peak_reference != reference
            self.peak_reference = reference
            cap = reference + PEAK_TOLERANCE
            eligible = sorted((v for v in values if v['max_contact_wind_speed_mps'] <= cap), key=short_route_score)
            # Reserve the winner before limiting the number of distinct routes.
            prioritize_lowest_peak(eligible)
            best = eligible[0]
            # A new second or third geometry can be eligible even while the
            # winning route is unchanged. Freeze the same revision as the map.
            selected = {}
            for item in eligible:
                selected.setdefault(geometry_key(item['points']), item)
                if len(selected) == 3:
                    break
            signature = (reference, final, tuple((k, v['departure_at'], k in self.materials)
                                                 for k, v in selected.items()))
            if signature == self.signature:
                return
            self.signature = signature
            self.revision += 1
            cards = []
            for key, value in selected.items():
                material = self.materials.get(key)
                windows = material.windows(cap, now) if material else {
                    'departure_windows': [], 'coverage_incomplete': True, 'low_wind_certified': False}
                cards.append(dict(id=key, plan={k: deepcopy(v) for k, v in value.items()
                    if k not in {'flight_profile', 'planning_diagnostics'}},
                    first_departure_at=value['departure_at'], recommended_departure_at=value['departure_at'],
                    verified_departure_at=value['departure_at'], verified_departures=[value['departure_at']],
                    certification='windows_confirmed' if any(epoch(row['end'])>epoch(row['start'])
                        for row in windows['departure_windows']) else 'single_departure',
                    windows=windows, max_contact_wind_speed_mps=value['max_contact_wind_speed_mps'],
                    selection_revision=self.revision))
            self.best = {**deepcopy(best), 'mode': 'departure_range', 'selection_model': SELECTION_MODEL,
                'peak_tolerance_mps': PEAK_TOLERANCE, 'min_verified_peak_mps': reference,
                'peak_wind_limit_mps': cap, 'selection_revision': self.revision,
                'recommended_departure_at': best['departure_at'], 'range_comparison_complete': final,
                'departure_start_at': iso(self.start), 'departure_end_at': iso(self.end),
                'departure_windows': cards[0]['windows'] if cards[0]['windows']['low_wind_certified'] else None,
                'planning_message': '限定时间段比较结束，已推荐全程峰值风速最低的已验收航线' if final else '当前推荐已验收，继续比较限定时间段内的方案'}
            selection = dict(recommendations=cards, selection_revision=self.revision,
                recommended_departure_expired=False,
                recommended_departure_at=best['departure_at'], min_verified_peak_mps=reference,
                peak_wind_limit_mps=cap, range_comparison_complete=final)
            if self.request.compare_before_drawing:
                # Publish the complete selection under one manager lock, even
                # if the deadline falls between a route and its card update.
                self.publish({**self.best, '_range_selection': selection})
            else:
                self.publish(self.best)
                self.report(selection)
            if changed_reference:
                self.improvements.extend([('tighten', epoch(best['departure_at'])), ('shorten', epoch(best['departure_at']))])

    def analyse_geometry(self, key, candidate):
        try:
            with planning_scope(min(self.control.deadline, monotonic()+600), self.control.cancel):
                material = RouteRangeEvaluation(candidate['points'], self.dataset, self.request, self.start, self.end,
                    current_at=self.now().timestamp() if self.request.compare_before_drawing else None)
                with self.lock:
                    self.materials[key] = material
                choice = material.best_minute(self.now().timestamp())
                if choice:
                    _, stamp = choice
                    departure = datetime.fromtimestamp(stamp, timezone.utc)
                    req = self.request.model_copy(update={'departure_at': departure, 'peak_wind_limit_mps': None,
                        'minimize_distance_under_peak': False, 'peak_wind_limit_exclusive': False})
                    weather = LocalWeather(self.dataset, req, build_strategy_cost_config('wind_avoidance'), loading_mode='local')
                    if departure.timestamp() != epoch(candidate['departure_at']) and math.isfinite(weather.route_cost(candidate['points'], scalar=True)):
                        route = geometry_route(candidate['points'], req.level, source=self.dataset.source)
                        profile = build_profile(route, FlightProfileRequest(departure_at=departure,
                            average_ground_speed_mps=req.average_ground_speed_mps, thresholds=req.thresholds,
                            wind_shear=req.wind_shear, dataset_id=self.dataset.dataset_id), self.dataset)
                        self.register({**candidate, 'departure_at': profile['departure_at'], 'arrival_at': profile['arrival_at'],
                            'flight_profile': profile, 'analysis': profile['analysis'], 'segments': profile['segments'],
                            'route_context': {**route, 'dataset_id': self.dataset.dataset_id, 'departure_at': profile['departure_at']},
                            'metadata': {**candidate.get('metadata', {}), 'valid_time': iso(stamp)},
                            'max_contact_wind_speed_mps': weather.contact_peak(candidate['points'])})
                self.refresh()
        except PlanningTimedOut:
            if monotonic() >= self.control.deadline:
                raise
            self.report({'message': '窗口计算达到子预算，保留已验收起飞时刻；其余窗口未确认'})

    def attempt(self, phase, stamp, cap):
        parent, started, best, quality_deadline = self.control, None, None, None
        budget = self.attempt_seconds
        quick = self.request.compare_before_drawing and phase in {'probe', 'tighten', 'shorten'}
        if quick:
            budget = min(budget, self.fast_attempt_seconds)
        record = dict(departure_at=iso(stamp), phase=phase, peak_wind_limit_mps=cap, status='queued')
        with self.lock:
            self.attempts.append(record)
        self.update_attempt(record)
        queued = monotonic()
        class Stop:
            def cancelled_by_owner(inner):
                return parent.cancel.is_set() or self.stopped.is_set()
            def is_set(inner):
                return inner.cancelled_by_owner() or (started is not None and
                    monotonic() >= max(started+budget, quality_deadline or 0))
        def observe(value):
            nonlocal quality_deadline
            if not quick and value.get('route_quality', {}).get('status') == 'searching_alternative':
                quality_deadline = value['route_quality']['retry_until_monotonic']
            self.update_attempt(record, status='searching', statistics=value.get('statistics', {}))
        def accept(value):
            nonlocal best
            best = value
            self.register(value)
            self.update_attempt(record, status='found', first_feasible_seconds=record.get('first_feasible_seconds', monotonic()-started))
        try:
            with planning_scope(parent.deadline, Stop(), progress=observe):
                with direction_lease():
                    started = monotonic()
                    self.update_attempt(record, status='preparing', queue_wait_seconds=started-queued)
                    with self.lock:
                        seeds = list({geometry_key(points): points for points in [
                            *self.request.seed_routes, *(v['points'] for v in self.candidates.values())]}.values())[:4]
                    req = self.request.model_copy(update={'departure_at': datetime.fromtimestamp(stamp, timezone.utc),
                        'planning_strategy': 'wind_avoidance', 'minimize_distance_under_peak': phase in {'shorten','tighten'},
                        'peak_wind_limit_mps': cap, 'peak_wind_limit_exclusive': phase == 'tighten',
                        'stop_on_first_feasible': phase != 'shorten', 'optimize_during_display': False,
                        'prefer_simple_route': True,
                        'max_route_distance_km': None, 'seed_routes': seeds if not quick or phase != 'tighten' else []})
                    result = compute_temporal_plan(req, self.dataset, [-180, -90, 180, 90], 0, accept)
                    if result.get('analysis', {}).get('navigation_allowed'):
                        best = result
                    self.update_attempt(record, status='found' if best else 'unconfirmed',
                        outcome=result.get('route_status'), message=result.get('planning_message'),
                        elapsed_seconds=monotonic()-started, diagnostics=result.get('planning_diagnostics'))
        except (PlanningCancelled, PlanningTimedOut):
            if parent.cancel.is_set() or self.stopped.is_set() or monotonic() >= parent.deadline:
                raise
            self.update_attempt(record, status='found' if best else 'unconfirmed',
                outcome='attempt_budget', elapsed_seconds=monotonic()-started if started else 0)
        return best

    def check_proposal(self, points, stamp):
        if stamp < self.now().timestamp():
            return
        q = self.request.model_copy(update={'departure_at': datetime.fromtimestamp(stamp, timezone.utc),
            'planning_strategy': 'wind_avoidance', 'prefer_simple_route': True,
            'peak_wind_limit_mps': None, 'minimize_distance_under_peak': False})
        candidate = compute_temporal_plan(q, self.dataset, [-180, -90, 180, 90], 0,
                                          range_proposal=points)
        if candidate and candidate.get('analysis', {}).get('navigation_allowed'):
            self.register(candidate)

    def screen_minutes(self, begin, finish, chord):
        req = self.request
        estimate = range_seconds(req, chord)
        elapsed = lambda: monotonic() - self.started
        last_report = 0.

        def progress(loaded, total):
            nonlocal last_report
            used = elapsed()
            if used - last_report >= .35:
                last_report = used
                self.report(dict(range_phase='screen', screen_frames=loaded, screen_total=total,
                    estimated_search_seconds=round(used * total / loaded + min(estimate, 6.), 2)))

        self.report(dict(range_phase='screen', estimated_search_seconds=estimate))
        screen = CorridorScreen(self.dataset, req, begin, finish, progress)
        anchors = list(req.required_waypoints)
        rows = screen.screen(anchors)
        if screen.origin_ok == set():
            if screen.origin_missing:
                self.report(dict(stage='data_insufficient', message='起点部分时次缺少风场数据，其他时刻未满足起飞条件。'))
                self.possible_minutes = set()
                return []
            self.report(dict(stage='origin_blocked', message='限定时间段内起点风速均达到航程上限'))
            return None
        order = {row.at: row for row in rows}
        best = min(rows, key=lambda row: row.rank, default=None)
        direct = sum(not r.blocked for r in rows)
        delayed = not direct and screen.anchor_delay(anchors, chord * 1000 / req.average_ground_speed_mps)
        self.report(dict(range_phase='corridors', screened_minutes=len(screen.times), anchor_delay=delayed,
                         screen_seconds=round(elapsed(), 3), direct_minutes=direct))
        if best and not best.blocked:
            self.check_proposal(anchors, best.at)
        # Bound the optional corridor sweep, not verification or the main graph.
        choices = screen.ranked_proposals(anchors, order, self.peak_reference if self.peak_reference is not None else math.inf,
                                          monotonic() + .8, monotonic)
        for _, _, stamp, points in choices:
            self.check_proposal(points, stamp)
        if not self.best and screen.origin_ok and not screen.origin_missing:
            self.report(dict(range_phase='reachability'))
            self.possible_minutes = reachable_minutes(screen, anchors, monotonic()+.8)
            if self.possible_minutes is not None:
                self.report(dict(reachable_candidates=len(self.possible_minutes)))
                if not self.possible_minutes:
                    self.report(dict(stage='range_blocked', message='所选时段内没有可衔接的低风通道，请调整起飞时间段。'))
                    return None
                order = {t:row for t,row in order.items() if t in self.possible_minutes}
        ranked = diverse_times(order)
        if delayed and order:
            # A later departure can shorten the in-flight detour needed to
            # catch an opening. Keep the low-wind seed on the other worker.
            ranked = list(dict.fromkeys([max(order), *ranked]))
        if not self.best and ranked:
            # One lightweight any-angle pass over several promising departure
            # periods. Re-time the result over the entire interval before use.
            weather = LocalWeather(self.dataset, req, build_strategy_cost_config('wind_avoidance'), loading_mode='local')
            until = monotonic() + 1.6
            for at in ranked[:4]:
                if monotonic() >= until:
                    break
                proposal = bypass(anchors, weather, at, min(until, monotonic() + .55))
                if proposal:
                    option = min(screen.screen(proposal), key=lambda r:r.rank, default=None)
                    if option and not option.blocked:
                        self.check_proposal(proposal, option.at)
                        if self.best:
                            break
        if not self.best and ranked and len(weather.grid.lons)*len(weather.grid.lats) <= 100_000:
            # A single bend or one of four departure times may miss a low-wind
            # passage. Share grid masks across periods before expensive retries.
            grid = GridProbe(weather)
            until = monotonic() + 2.5
            periods = diverse_times(order, spacing=600, count=64)
            self.report(dict(range_phase='grid', estimated_search_seconds=round(elapsed()+2.5, 2)))
            checked = 0
            for at in periods:
                if monotonic() >= until or self.best:
                    break
                checked += 1
                for path in grid.propose(anchors, at, min(until, monotonic()+.14)):
                    option = min(screen.screen(path), key=lambda r:r.rank, default=None)
                    if option and not option.blocked:
                        self.check_proposal(path, option.at)
                        if self.best:
                            break
            self.report(dict(grid_departures=checked))
        if not self.best:
            self.fast_attempt_seconds = min(7., max(3., 2. + chord * 1000 / req.average_ground_speed_mps / 3600))
            # Actual screening and one to three rounds of parallel probes.
            rounds = 3 if delayed else 2 if not best or best.blocked > 2 else 1
            estimate = elapsed() + self.fast_attempt_seconds * min(rounds, max(1, math.ceil(len(ranked)/2)))
        else:
            estimate = max(3., elapsed()) if estimate >= 3 or not direct else elapsed()
        self.report(dict(range_phase='compare' if self.best else 'graph', estimated_search_seconds=round(max(elapsed(), estimate), 2),
                         corridor_seconds=round(elapsed(), 3), probe_seconds=self.fast_attempt_seconds))
        return ranked

    def run(self):
        if not self.dataset.frames:
            self.report({'stage': 'data_insufficient', 'message': self.dataset.error or '缺少同批次风场'})
            return
        now = self.now().timestamp()
        if self.end < now:
            self.report({'stage': 'range_expired', 'message': '限定起飞时间段已经过期，请选择未来时间段'})
            return
        self.total_minutes = max(0, int((self.end-math.ceil(max(self.start, now)/60)*60)//60)+1)
        begin = math.ceil(max(self.start, now, self.dataset.coverage_start)/60)*60
        chord = sum(haversine_km(a, b) for a, b in zip(self.request.required_waypoints, self.request.required_waypoints[1:]))
        finish = math.floor(min(self.end, self.dataset.coverage_end-chord*1000/self.request.average_ground_speed_mps)/60)*60
        if begin > finish:
            self.report({'stage': 'data_insufficient', 'message': '限定起飞时间段内没有未过期且覆盖最短完整航程的预报'})
            return
        self.report(dict(searchable_departure_start_at=iso(begin), searchable_departure_end_at=iso(finish),
            unsearched_departure_minutes=self.total_minutes, compared_departure_minutes=0))
        ranked = []
        if self.request.compare_before_drawing:
            if memory_pressure():
                self.report(dict(stage='resource_limit', message='可用内存不足，暂未完成起飞时间筛选'))
                return
            try:
                ranked = self.screen_minutes(begin, finish, chord)
            except (ValueError, OSError, EOFError, KeyError):
                # A malformed optional corridor cannot veto a graph-search branch.
                self.report(dict(range_phase='graph', screen_incomplete=True))
            if ranked is None or self.possible_minutes == set():
                return
        if self.request.compare_before_drawing and self.best and ranked:
            # Use the fixed comparison window on a lower peak and a shorter
            # route, rather than immediately accepting a seed we already own.
            self.improvements.clear()
            for stamp in ranked[:3]:
                self.improvements.extend([('tighten', stamp), ('shorten', stamp)])
        minutes = self.possible_minutes if self.possible_minutes is not None else range(int(begin), int(finish)+1, 60)
        coarse_values = [min(minutes), max(minutes), *(t for t in minutes if t % 600 == 0)]
        coarse = deque(dict.fromkeys([*ranked, *spread_order(coarse_values)]))
        coarse_set = set(coarse)
        fine = deque(spread_order(t for t in minutes if t not in coarse_set))
        # Cover the full time range before granting a single minute a long
        # retry. Keep every inconclusive probe on the deep-search queue.
        probes = deque()
        if self.request.compare_before_drawing and not self.best:
            probes.extend(dict.fromkeys([*ranked[:4], *spread_order(coarse_values)[:8]]))
        active, turns = {}, 0
        executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='departure-range')
        def next_task():
            nonlocal turns
            while probes and self.peak_reference is None:
                at = probes.popleft()
                if at >= self.now().timestamp():
                    return 'probe', at, None
            while coarse or self.improvements or fine:
                turns += 1
                if coarse and (turns % 3 or not self.improvements) and not (
                        self.request.compare_before_drawing and self.improvements and turns <= 2):
                    phase, at = 'seed', coarse.popleft()
                elif self.improvements:
                    phase, at = self.improvements.popleft()
                else:
                    at = fine.popleft()
                    phase = 'tighten' if self.peak_reference is not None else 'seed'
                    self.improvements.append(('shorten', at))
                cap = (self.peak_reference if phase == 'tighten' else
                       self.peak_reference+PEAK_TOLERANCE if phase == 'shorten' and self.peak_reference is not None else None)
                if phase != 'seed' and cap is None:
                    phase = 'seed'
                key = at, phase, cap
                if key not in self.seen_tasks and at >= self.now().timestamp():
                    self.seen_tasks.add(key)
                    return phase, at, cap
            return None
        try:
            while True:
                checkpoint()
                try:
                    key, candidate = self.pending_geometry.get_nowait()
                except Empty:
                    pass
                else:
                    self.analyse_geometry(key, candidate)
                pressure = memory_pressure()
                if pressure and not active:
                    self.report({'stage': 'resource_limit', 'message': '内存余量不足，保留已确认方案；未搜索部分仍未确认'})
                    break
                maximum = 1 if pressure else 2
                while len(active) < maximum:
                    task = next_task()
                    if task is None:
                        break
                    context = copy_context()
                    future = executor.submit(context.run, self.attempt, *task)
                    active[future] = task
                if not active and not coarse and not fine and not self.improvements and self.pending_geometry.empty():
                    break
                ready, _ = wait(list(active), timeout=.05, return_when=FIRST_COMPLETED) if active else ((), ())
                for future in ready:
                    phase, at, _ = active.pop(future)
                    future.result()
                    if phase == 'seed' and self.peak_reference is not None:
                        self.improvements.extend([('tighten', at), ('shorten', at)])
                if pressure and not active:
                    self.report({'stage': 'resource_limit', 'message': '内存余量不足，保留已确认方案；未搜索部分仍未确认'})
                    break
            self.refresh(final=True)
            attempted = {epoch(row['departure_at']) for row in self.attempts}
            all_minutes = set(range(int(begin), int(finish)+1, 60))
            self.report(dict(stage='resource_limit' if pressure else 'completed', search_progress=None,
                compared_departure_minutes=len(attempted), unsearched_departure_minutes=len(all_minutes-attempted),
                unconfirmed_departures=[r['departure_at'] for r in self.attempts if r['status']=='unconfirmed'],
                message='限定时间段比较结束，已保留当前最佳方案；未确认时刻不代表不可飞' if self.best else
                        '限定时间段内暂未找到已确认方案，搜索中断不代表整个时间段不可飞'))
            return self.best
        finally:
            self.stopped.set()
            executor.shutdown(wait=True, cancel_futures=True)

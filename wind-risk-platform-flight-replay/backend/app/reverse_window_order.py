"""Use verified reverse suffix intervals to schedule a share of forward expansions.

Hints have no authority over reachability, dominance, the objective or acceptance.
Only their bounded priority queue is sampled; the exact frontier owns every label.
"""
import heapq
import math
from bisect import bisect_right
from collections import OrderedDict
from time import monotonic

from .route_service import haversine_km


class ReverseWindows:
    def __init__(self, start, end, departure, speed):
        self.start, self.end = start, end
        self.departure, self.speed = departure, speed
        self.slots = {}
        self.revision = self.sent = 0
        self.last_send = -math.inf

    def observe(self, label, point):
        if label.parent is None:
            return  # Unconstrained arrival seeds at the goal have no checked suffix.
        distance = haversine_km(self.start, point)
        earliest = self.departure + distance * 1000 / self.speed
        window = label.window
        delay_band = min(2, int(max(0., window.start - earliest) // 1800))
        x, y = self.start
        left = (self.end[0]-x)*(point[1]-y) > (self.end[1]-y)*(point[0]-x)
        slot = delay_band, left
        merit = distance, window.start-window.end, label.estimate
        if slot not in self.slots or merit < self.slots[slot][0]:
            self.slots[slot] = merit, (label.node, point, window)
            self.revision += 1

    def update(self):
        if self.revision == self.sent or monotonic()-self.last_send < .25:
            return None
        self.sent = self.revision
        self.last_send = monotonic()
        return self.sent, tuple(value for _, value in self.slots.values())


class WindowOrder:
    def __init__(self, start, speed, graph, axes):
        self.start, self.speed = start, speed
        self.compatible = getattr(graph, "compatible", None)
        self.leg = getattr(graph, "forward_leg", None)
        self.lon_edges, self.lat_edges = axes[0][1], axes[1][1]
        self.targets = ()
        self.distances = {}
        self.queue = []
        self.offered = {}
        self.visited = OrderedDict()

    def replace(self, targets, kernel):
        self.targets = targets
        self.distances.clear()
        self.queue.clear()
        self.offered.clear()
        # Include pending work on a change of window, with bounded rebuild cost.
        # New arrivals are considered immediately by offer().
        stride = max(1, len(kernel.queue)//128)
        for _, cost, serial, key in kernel.queue[::stride][:129]:
            label = kernel.records.get(key)
            if label is not None and kernel.rhs[key] == cost:
                self.offer(key, label, serial)

    def offer(self, key, label, serial):
        # Diversity is restricted to preferential turns. All of these exact
        # times, positions and pending edges remain in the original queue.
        sector = (bisect_right(self.lon_edges,label.point[0]), bisect_right(self.lat_edges,label.point[1]),
                  int(label.stamp//600), self.leg(label.node) if self.leg else 0, label.pending)
        if sector in self.visited:
            return
        distances = self.distances.get(label.point)
        if distances is None:
            if len(self.distances) >= 4096:
                self.distances.clear()
            distances = (haversine_km(self.start, label.point),
                         tuple(haversine_km(label.point, point) for _, point, _ in self.targets))
            self.distances[label.point] = distances
        from_start, gaps = distances
        best = None
        for (node, _, window), gap in zip(self.targets, gaps):
            if self.compatible and not self.compatible(label.node, node):
                continue
            eta = label.stamp + gap * 1000 / self.speed
            if eta > window.end or eta == window.end and not window.right_closed:
                continue
            # Early arrival may still fit via a detour. No wait gets added to
            # the label's timestamp. Prefer closeness without rewarding loops.
            on_time = window.contains(eta)
            slack_km = max(0., window.start-eta) * self.speed / 1000
            # Space and time are both in km. Adding gap and slack linearly
            # would cancel the gap for early arrivals, hiding spatial progress.
            # Bound the detour tie-break to one frame so a later safe suffix
            # can still guide a longer prefix.
            rank = (math.hypot(gap,slack_km) + min(.6*self.speed,max(0.,label.distance-from_start)), not on_time)
            if best is None or rank < best:
                best = rank
        if best is not None:
            priority = (*best, label.cost, serial)
            previous = self.offered.get(sector)
            if previous is not None and previous <= priority:
                return
            self.offered[sector] = priority
            heapq.heappush(self.queue, (*priority, key, sector))
            if len(self.queue) >= 1024:
                self.queue = heapq.nsmallest(512,(row for row in self.queue if self.offered.get(row[-1])==row[:4]))
                self.offered = {row[-1]:row[:4] for row in self.queue}

    def pop(self, kernel):
        while self.queue:
            row = heapq.heappop(self.queue)
            _, early, cost, _, key, sector = row
            if self.offered.get(sector) != row[:4]:
                continue
            del self.offered[sector]
            label = kernel.take(key, cost)
            if label is not None:
                self.visited[sector] = True
                if len(self.visited)>8192:
                    self.visited.popitem(last=False)
                return label, not early
        return None, False

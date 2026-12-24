"""FP64 risk and strategy calculations over long closed-cell edges.

Small edges keep the scalar implementation. All publication decisions use
the independent CPU route check. The optional OpenCL backend is lazy.
"""
from collections import defaultdict
import math
import os

import numpy as np

from .planning_control import checkpoint
from .planning_objective import edge_heading, exposure_terms
from .wind_time import frame_boundaries, frame_time
from .wrf_timeline import bracket


MIN_EDGE_CONTACTS = 32
MIN_GPU_PROBES = 128
CHUNK = 4096


def normalized(values, low, high):
    if high <= low:
        return (values >= low).astype(float)
    return np.clip((values-low)/(high-low), 0., 1.)


class BatchRisk:
    def __init__(self, dataset, fields, config):
        self.dataset, self.fields, self.config = dataset, fields, config
        self.indices = {g.valid_time: i for i, (_, g) in enumerate(dataset.frames)}
        self.cols = len(dataset.frames[0][1].lons)
        self.mode = os.getenv("ROUTE_PLAN_RISK_BACKEND", "scalar").lower()
        if self.mode not in {"cpu", "gpu", "scalar"}:
            raise ValueError("ROUTE_PLAN_RISK_BACKEND must be cpu, gpu, or scalar")
        self.stats = dict(mode=self.mode, cpu_probes=0, gpu_probes=0, gpu_upload_bytes=0,
                          gpu_fallback=None, scalar_boundary_checks=0)

    def _numpy(self, groups, probes, heading):
        result = np.full((len(probes), 3), np.nan)
        w, thresholds = self.config.weights, self.config.thresholds
        for (left, right, alpha), positions in groups.items():
            checkpoint()
            pos = np.asarray(positions)
            cells = probes[pos]
            vectors = []
            for component in (0, 1):
                a = self.fields[left][component].flat[cells].astype(float, copy=False)
                if alpha:
                    b = self.fields[right][component].flat[cells].astype(float, copy=False)
                    a = a + alpha*(b-a)
                vectors.append(a)
            (u, u2), (v, v2) = (values.T for values in vectors)
            speed = np.hypot(u, v)
            limit = thresholds.max_wind_speed
            along = u * heading[0] + v * heading[1]
            cross = np.abs(u * heading[1] - v * heading[0])
            pref = (w.beta_wind * normalized(speed, thresholds.safe_wind_speed, limit)
                    + w.epsilon_wind_exposure * normalized(speed, 0., limit)**2
                    + w.gamma_headwind * np.maximum(-along, 0.)
                    + w.delta_crosswind * normalized(cross, 0., limit))
            result[pos] = np.column_stack((speed, np.hypot(u-u2,v-v2), pref))
        return result

    def evaluate(self, samples, heading=(0., 1.)):
        """Samples are (UTC seconds, primary cell, second cell) triples."""
        if len(samples) > CHUNK:
            return np.concatenate([self.evaluate(samples[i:i+CHUNK], heading)
                                   for i in range(0, len(samples), CHUNK)])
        checkpoint()
        probes = np.empty((len(samples),2), dtype=np.int32)
        by_stamp = defaultdict(list)
        first, last = self.dataset.frame_stamps[0], self.dataset.frame_stamps[-1]
        for i, (stamp, cell, other) in enumerate(samples):
            probes[i] = cell[0]*self.cols+cell[1], other[0]*self.cols+other[1]
            if first <= stamp <= last:
                by_stamp[frame_time(stamp)].append(i)
        groups = {}
        for stamp, positions in by_stamp.items():
            pair = bracket(self.dataset, stamp)
            if pair:
                left, right, alpha = pair
                groups[left.valid_time,right.valid_time,alpha] = positions
        if self.mode == "gpu" and not self.stats["gpu_fallback"] and len(samples) >= MIN_GPU_PROBES and groups:
            from .risk_opencl import device_batch, DeviceUnavailable
            try:
                result, uploaded = device_batch(self, groups, probes, heading)
            except DeviceUnavailable as exc:
                self.stats["gpu_fallback"] = str(exc)
            else:
                self.stats["gpu_probes"] += len(samples)
                self.stats["gpu_upload_bytes"] += uploaded
                return result
        self.stats["cpu_probes"] += len(samples)
        return self._numpy(groups, probes, heading)

    def allowed(self, weather, edge, departure):
        samples = []
        limits = []
        cap = weather.request.peak_wind_limit_mps
        limit = min(weather.request.thresholds.max_route_wind_speed_mps, cap) if cap is not None else weather.request.thresholds.max_route_wind_speed_mps
        def collect(visit, cell, other, threshold):
            begin, end = departure + visit.enter, departure + visit.leave
            for stamp in (begin, *frame_boundaries(begin,end), end):
                samples.append((stamp, cell, other))
                limits.append(threshold)
        for visit in edge.visits:
            cell = visit.row, visit.col
            collect(visit, cell, cell, limit)
        wind_count = len(samples)
        if weather.shear_limit is not None:
            for cell, other, visit in edge.shear:
                collect(visit, cell, other, weather.shear_limit)
        result = self.evaluate(samples)
        magnitude = np.concatenate((result[:wind_count,0], result[wind_count:,1]))
        if not np.isfinite(magnitude).all():
            weather.stats["missing_cell_vectors"] += 1
            return False
        limits = np.asarray(limits)
        # FP64 hypot implementations may differ at a threshold. Resolve either
        # side of the boundary with the same scalar rules as final acceptance.
        close = np.isclose(magnitude, limits, rtol=1e-12, atol=1e-12)
        if np.any((magnitude > limits) & ~close):
            return False
        for i in np.flatnonzero(close):
            stamp, cell, other = samples[i]
            self.stats["scalar_boundary_checks"] += 1
            if weather._danger(stamp, cell, other if i >= wind_count else None):
                return False
        return True

    def cost(self, edge, departure):
        terms = list(exposure_terms(edge, departure))
        samples = [(stamp, cell, cell) for stamp,cells,_ in terms for cell in cells]
        if not samples:
            return edge.distance_km * self.config.weights.alpha_distance
        result = self.evaluate(samples, edge_heading(edge))
        if not np.isfinite(result[:,[0,2]]).all():
            return math.inf
        cursor = 0
        value = edge.distance_km * self.config.weights.alpha_distance
        for _, cells, distance in terms:
            end = cursor + len(cells)
            value += distance * max(result[cursor:end,2], default=math.inf)
            cursor = end
        return float(value)

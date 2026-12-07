"""Optional OpenCL accelerator. One bounded, locked resident forecast per process."""
from functools import lru_cache
from pathlib import Path
from threading import Lock
from weakref import ref

import numpy as np

from .planning_control import checkpoint


class DeviceUnavailable(RuntimeError):
    pass


DEVICE_FIELD_BUDGET = 96 * 1024**2
_lock = Lock()
_resident = None


@lru_cache(maxsize=1)
def _runtime():
    import pyopencl as cl
    try:
        devices = [device for platform in cl.get_platforms()
                   for device in platform.get_devices(device_type=cl.device_type.GPU)
                   if device.double_fp_config and device.available]
        if not devices:
            raise DeviceUnavailable("No FP64 OpenCL GPU")
        context = cl.Context([devices[0]])
        source = Path(__file__).with_name("risk_probes.cl").read_text(encoding="utf-8")
        return cl, context, cl.Program(context, source).build()
    except cl.Error as exc:
        raise DeviceUnavailable(str(exc)) from exc


class ResidentFields:
    def __init__(self, batch, cl, context, program):
        self.dataset = ref(batch.dataset)
        self.cells = batch.dataset.frames[0][1].u.size
        elements = self.cells * len(batch.dataset.frames)
        if 16 * elements > DEVICE_FIELD_BUDGET or elements >= 2**31:
            raise DeviceUnavailable("GPU forecast exceeds the per-process field budget")
        self.queue = cl.CommandQueue(context)
        self.kernel = cl.Kernel(program, "evaluate")
        self.u, self.v = (cl.Buffer(context, cl.mem_flags.READ_ONLY, size=8 * elements) for _ in range(2))
        self.uploaded = set()

    def evaluate(self, batch, groups, probes, heading, cl, context):
        indices = np.full((len(probes),4), -1, dtype=np.int32)
        alpha = np.zeros(len(probes), dtype=np.float64)
        upload_bytes = 0
        for (left, right, fraction), positions in groups.items():
            checkpoint()
            for key in (left, right):
                if key not in self.uploaded:
                    offset = batch.indices[key] * self.cells * 8
                    for target, array in zip((self.u, self.v), batch.fields[key]):
                        host = np.ascontiguousarray(array, dtype=np.float64)
                        cl.enqueue_copy(self.queue, target, host, dst_offset=offset)
                        upload_bytes += host.nbytes
                    self.uploaded.add(key)
            pos = np.asarray(positions)
            indices[pos,:2] = probes[pos] + batch.indices[left]*self.cells
            indices[pos,2:] = probes[pos] + batch.indices[right]*self.cells
            alpha[pos] = fraction
        flags = cl.mem_flags
        cells = cl.Buffer(context, flags.READ_ONLY | flags.COPY_HOST_PTR, hostbuf=indices)
        weights = cl.Buffer(context, flags.READ_ONLY | flags.COPY_HOST_PTR, hostbuf=alpha)
        result = np.empty((len(probes),3), dtype=np.float64)
        out = cl.Buffer(context, flags.WRITE_ONLY, result.nbytes)
        w, t = batch.config.weights, batch.config.thresholds
        scalars = map(np.float64, (*heading,t.safe_wind_speed,t.max_wind_speed,w.beta_wind,
                                   w.epsilon_wind_exposure,w.gamma_headwind,w.delta_crosswind))
        self.kernel(self.queue, (len(probes),), None, self.u, self.v, cells, weights, *scalars, out)
        cl.enqueue_copy(self.queue, result, out)
        return result, upload_bytes


def device_batch(batch, groups, probes, heading):
    global _resident
    with _lock:
        checkpoint()
        try:
            cl, context, program = _runtime()
        except (ImportError, OSError, RuntimeError, MemoryError) as exc:
            raise DeviceUnavailable(str(exc)) from exc
        try:
            if _resident is None or _resident.dataset() is not batch.dataset:
                _resident = None
                _resident = ResidentFields(batch, cl, context, program)
            return _resident.evaluate(batch, groups, probes, heading, cl, context)
        except (cl.Error, MemoryError) as exc:
            _resident = None
            raise DeviceUnavailable(str(exc)) from exc

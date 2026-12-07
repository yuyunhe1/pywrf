from dataclasses import replace
import math

import numpy as np
import pytest

from app import local_weather, risk_batch, risk_opencl
from app.forecast_transport import describe_dataset, open_dataset
from app.planning_objective import wind_preference
from app.wrf_timeline import load_dataset
from test_forecast_store import source_files
from test_full_weather import weather
from test_native_wrf_time import native_dataset
from test_temporal_routing import BASE, dataset, request


def test_workers_map_same_readonly_files_and_keep_old_snapshot(source_files):
    records, write, _ = source_files
    original = load_dataset("100m AGL", BASE)
    a = weather(original)
    b = weather(open_dataset(describe_dataset(original)))
    write(3, 7.)
    new = weather(load_dataset("100m AGL", BASE))
    key = records[-1]["valid_time"]
    assert a.stats["shared_mmap_bytes"] == a.stats["full_field_bytes"] > 0
    for left, right in zip(a.full_fields[key], b.full_fields[key]):
        assert left.filename == right.filename and left.mode == right.mode == "r"
    assert a.full_fields[key][0][0,0] == b.full_fields[key][0][0,0] == 2
    assert new.full_fields[key][0][0,0] == 7


@pytest.mark.parametrize("mode", ["cpu", "gpu"])
@pytest.mark.parametrize("native", [True, False])
def test_batched_risk_matches_scalar_across_frames_and_missing_data(monkeypatch, mode, native):
    if mode == "gpu":
        pytest.importorskip("pyopencl")
        try:
            risk_opencl._runtime()
        except (risk_opencl.DeviceUnavailable, RuntimeError) as exc:
            pytest.skip(str(exc))
    monkeypatch.setenv("ROUTE_PLAN_RISK_BACKEND", mode)
    def transform(i,u,v):
        u[:] = np.arange(u.size).reshape(u.shape)/7 + i*.15
        v[:] = -1 + i*.11
        v[1,1] = np.nan
    data = (native_dataset(transform,minutes=[0,10,30,40]) if native else
            replace(dataset(transform,hours=[0,1,3,4]),source="gfs"))
    w = weather(data)
    samples = [(BASE.timestamp()+offset, (r,c), (r+1,c+1)) for offset in
               (-1,0,599.99,600,1200,1800,3600,7200,10800) for r in range(4) for c in range(6)]
    # Enough probes for an actual kernel launch when a GPU is present.
    actual = w.batch.evaluate(samples, (.6,.8))
    for (stamp, a, b), row in zip(samples, actual):
        av, bv = w.vector(stamp,*a), w.vector(stamp,*b)
        if av is None:
            assert not np.isfinite(row[0])
            continue
        speed = math.hypot(*av)
        assert row[0] == pytest.approx(speed)
        if bv is None:
            assert not np.isfinite(row[1])
        else:
            assert row[1] == pytest.approx(math.dist(av,bv))
        expected = wind_preference(speed,.6*av[0]+.8*av[1],abs(.8*av[0]-.6*av[1]),
                                   w.config.weights,w.config.thresholds)
        assert row[2] == pytest.approx(expected)
    if mode == "gpu":
        assert w.batch.stats["gpu_probes"] == len(samples)
        uploaded = w.batch.stats["gpu_upload_bytes"]
        w.batch.evaluate(samples, (-.6,-.8))
        assert uploaded == w.batch.stats["gpu_upload_bytes"] > 0


def test_failed_device_is_replaced_by_cpu_and_diagonal_corner_remains_blocked(monkeypatch):
    monkeypatch.setenv("ROUTE_PLAN_RISK_BACKEND","gpu")
    monkeypatch.setattr(local_weather,"MIN_EDGE_CONTACTS",1)
    monkeypatch.setattr(risk_batch,"MIN_GPU_PROBES",1)
    def unavailable(*args):
        raise risk_opencl.DeviceUnavailable("out of memory")
    monkeypatch.setattr(risk_opencl,"device_batch",unavailable)
    def transform(i,u,v):
        u[1,1] = 7.9 if i == 10 else 1.
    w = weather(native_dataset(transform))
    edge = w.edge((.01,.0),(.02,.01))  # (1,1) is touched only at the shared corner.
    assert edge.allowed(BASE.timestamp())
    assert not edge.allowed(BASE.timestamp()+600)
    assert w.allowed(edge,BASE.timestamp()+600,scalar=True) is False
    assert w.batch.stats["scalar_boundary_checks"] and w.batch.stats["gpu_fallback"] == "out of memory"


def test_scalar_publication_recheck_ignores_optimistic_batch_and_cached_answers(monkeypatch):
    monkeypatch.setenv("ROUTE_PLAN_RISK_BACKEND", "cpu")
    monkeypatch.setattr(local_weather,"MIN_EDGE_CONTACTS",1)
    w = weather(native_dataset(lambda i,u,v:u.fill(9.)), request())
    monkeypatch.setattr(w.batch,"allowed", lambda *a:True)
    points = [(.01,0),(.04,0)]
    assert math.isfinite(w.route_cost(points))
    assert w.route_cost(points,scalar=True) == math.inf


@pytest.mark.parametrize("exclusive,expected", [(True, False), (False, True)])
def test_equal_peak_cap_and_shear_use_the_scalar_inequality(monkeypatch, exclusive, expected):
    monkeypatch.setenv("ROUTE_PLAN_RISK_BACKEND","cpu")
    monkeypatch.setattr(local_weather,"MIN_EDGE_CONTACTS",1)
    req = request().model_copy(update={"peak_wind_limit_mps": 3., "peak_wind_limit_exclusive":exclusive})
    w = weather(native_dataset(lambda i,u,v:u.fill(3.)), req)
    e = w.edge((.01,0),(.04,0))
    assert e.allowed(BASE.timestamp()) is expected
    assert w.allowed(e,BASE.timestamp(),scalar=True) is expected
    def boundary_shear(i,u,v):
        u[:] = 0.
        u[:,1] = 3.
    w = weather(native_dataset(boundary_shear))
    w.shear_limit = 3.
    e = w.edge((.01,0),(.04,0))
    assert not e.allowed(BASE.timestamp())
    assert not w.allowed(e,BASE.timestamp(),scalar=True)

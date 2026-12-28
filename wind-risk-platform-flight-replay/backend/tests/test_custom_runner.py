from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from netCDF4 import Dataset
import pytest

from server_wrf_10min.custom_inputs import PLATFORM_BOUNDS


SERVER = Path(__file__).resolve().parents[1] / "server_wrf_10min"
CYCLE = datetime(2026, 12, 27, 6, tzinfo=timezone.utc)
REGION = dict(west=118.0, south=30.0, east=120.0, north=32.0)


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(SERVER))
    import custom_runner
    return custom_runner


@pytest.mark.parametrize("region", [
    REGION,
    dict(west=73.0, south=51.35, east=77.0, north=54.0),
    dict(west=134.999, south=18.0, east=135.0, north=18.01),
])
def test_nested_grid_is_centered_at_request_and_keeps_parent_buffer(runner, region):
    grid = runner.nested_grid(region)
    assert float(grid["ref_lon"]) == pytest.approx((region["east"] + region["west"]) / 2)
    assert float(grid["ref_lat"]) == pytest.approx((region["south"] + region["north"]) / 2)
    assert grid["ref_lon"] == grid["stand_lon"]
    for axis, length, origin in (("x", "e_we", "i_parent_start"), ("y", "e_sn", "j_parent_start")):
        outer, inner = (int(n) for n in grid[length].split(","))
        _, start = (int(n) for n in grid[origin].split(","))
        assert (inner - 1) % 3 == 0
        span = (inner - 1) // 3
        assert outer - start - span == start - 1
        assert float(grid["ref_" + axis]) == start + span / 2
        assert inner >= 85


def test_cpu_cap_keeps_production_cores_and_handles_small_affinity(runner, monkeypatch):
    available = set(range(96))
    writes = []
    monkeypatch.setattr(runner.os, "sched_getaffinity", lambda pid: available, raising=False)
    monkeypatch.setattr(runner.os, "sched_setaffinity", lambda pid, cpus: writes.append(set(cpus)), raising=False)
    assigned = set(runner.cpu_assignment())
    reserved = set(range(24, 40)) | set(range(72, 88))
    assert assigned == available - reserved
    assert writes[-1] == assigned
    available.intersection_update(range(60))
    assert len(runner.cpu_assignment()) == 36
    available.intersection_update(reserved)
    with pytest.raises(RuntimeError, match="No CPU"):
        runner.cpu_assignment()


def _emit_geo(path, region):
    with Dataset(path, "w") as dataset:
        for name, size in (("Time", 1), ("south_north", 2), ("west_east", 2)):
            dataset.createDimension(name, size)
        dims = ("Time", "south_north", "west_east")
        dataset.createVariable("XLAT_M", "f8", dims)[0] = [
            [region["south"], region["south"]], [region["north"], region["north"]]
        ]
        dataset.createVariable("XLONG_M", "f8", dims)[0] = [
            [region["west"], region["east"]], [region["west"], region["east"]]
        ]


def test_prepare_domain_checks_both_grids_without_touching_production(runner, tmp_path, monkeypatch):
    root = tmp_path / "production"
    assets = root / "assets"
    assets.mkdir(parents=True)
    original = "".join("%s = original,\n" % name for name in runner.nested_grid(REGION))
    (assets / "namelist.wps").write_text(original)
    links = []
    monkeypatch.setattr(runner, "BASE", root)
    monkeypatch.setattr(Path, "symlink_to", lambda target, source: links.append((target, source)))

    def geogrid(command, cwd, description):
        assert command == ["./geogrid.exe"]
        _emit_geo(Path(cwd) / "geo_em.d01.nc", dict(west=110, south=22, east=125, north=38))
        _emit_geo(Path(cwd) / "geo_em.d02.nc", REGION)

    def producer():
        return SimpleNamespace(ASSETS=assets, utils=SimpleNamespace(run_checked=geogrid),
                               namelist_value=lambda text, name, value:
                                   text.replace("%s = original," % name, "%s = %s," % (name, value)))

    nested = producer()
    good = tmp_path / "good"
    good.mkdir()
    wps = runner.prepare_domain(nested, good, REGION, PLATFORM_BOUNDS)
    assert nested.ASSETS == wps
    assert "ref_lat = 31.0000000000" in (wps / "namelist.wps").read_text()
    assert (assets / "namelist.wps").read_text() == original
    assert all(target.is_relative_to(wps) for target, _ in links)

    bad = tmp_path / "bad"
    bad.mkdir()
    with pytest.raises(ValueError, match="outer grid"):
        runner.prepare_domain(producer(), bad, REGION, dict(PLATFORM_BOUNDS, west=116))


@pytest.fixture
def isolated_pipeline(runner, tmp_path, monkeypatch):
    folder = tmp_path / "jobs" / "synthetic"
    folder.mkdir(parents=True)
    (folder / "forcing").mkdir()
    stages, calls, frames = [], [], []
    start = CYCLE + timedelta(minutes=250)
    job = dict(job_id="synthetic", bounds=REGION, hours=6, cycle=CYCLE.isoformat(),
               start_time=start.isoformat(), end_time=(start + timedelta(hours=6)).isoformat(),
               coverage=PLATFORM_BOUNDS, forcing_bounds=PLATFORM_BOUNDS)
    live = tmp_path / "original-engine"
    live.mkdir()
    for name in ("tables", "gpuwm"):
        (live / name).mkdir()
    monkeypatch.setattr(Path, "symlink_to", lambda *_: None)

    def prepare_domain(gpu, work, region, coverage):
        assert (region, coverage) == (REGION, PLATFORM_BOUNDS)
        assert work.parent == folder
        wps = work / "wps"
        wps.mkdir()
        (wps / "namelist.wps").write_text("isolated WPS")
        return wps

    def prepare_real(wps, case, cycle, hours, cpus):
        case.mkdir()
        for name in ("namelist.input", "wrfinput_d01", "wrfinput_d02", "wrfbdy_d01"):
            (case / name).write_text(name)

    def prepare_blh(cycle, hours, case, cache, production, **kwargs):
        calls.append(("blh", hours))
        assert (case / "wrfinput_d02").is_file()
        assert production.name == "gfs_hpbl"

    def weather(gpu, wps, forcing, origin, hours, cpus):
        calls.append(("wps", hours))
        assert origin == CYCLE

    def integrate(case, work, hours, cpus, audit):
        calls.append(("integrate", hours))
        assert audit == folder
        return {"gpu": 2}

    def atomic_json(path, payload):
        path.write_text(json.dumps(payload))

    def index_payload(rows, args):
        assert args.cache_variables == ["u", "v"]
        return {"files": rows}

    gpu = SimpleNamespace(ROOT=live, prepare_real=prepare_real, choose_gpu=lambda: 2,
                          integrate=integrate, ENGINE="fixture", FORCING="fixture",
                          utils=SimpleNamespace())
    native = SimpleNamespace(
        validate_raw=lambda path, cycle, hours: {i: path / str(i) for i in range(0, 60 * hours + 1, 10)},
        index_payload=index_payload, atomic_json=atomic_json,
        legacy=SimpleNamespace(DEFAULT_HEIGHTS_M=(10, 100)),
    )

    @contextmanager
    def pool(max_workers):
        assert max_workers == 8
        yield SimpleNamespace(map=map)

    def export(task):
        minute, _, cycle, args = task
        frames.append(minute)
        assert cycle == CYCLE
        args.cache_dir.mkdir(exist_ok=True)
        path = args.cache_dir / ("m%05d.npz" % minute)
        np.savez(path, cache_variables="[]")
        return {"path": path.name, "forecast_minutes": minute}

    monkeypatch.setattr(runner, "load_producer", lambda: (gpu, native))
    monkeypatch.setattr(runner, "cpu_assignment", lambda: list(range(8)))
    monkeypatch.setattr(runner, "prepare_domain", prepare_domain)
    monkeypatch.setattr(runner, "prepare_weather", weather)
    monkeypatch.setattr(runner, "prepare_custom_blh", prepare_blh)
    monkeypatch.setattr(runner, "ProcessPoolExecutor", pool)
    monkeypatch.setattr(runner, "export_frame", export)
    monkeypatch.setattr(runner.shutil, "disk_usage", lambda _: SimpleNamespace(free=200 * 1024**3))
    return SimpleNamespace(folder=folder, job=job, stages=stages, calls=calls, frames=frames,
                           export=export, live=live)


def test_run_integrates_from_cycle_and_publishes_only_requested_native_frames(runner, isolated_pipeline):
    run = isolated_pipeline
    runner.run(run.folder, run.job, run.stages.append)
    assert run.stages == ["geogrid", "meteorology", "waiting_gpu", "integrating", "exporting"]
    assert run.calls == [("wps", 11), ("blh", 11), ("integrate", 11)]
    assert run.frames == list(range(250, 611, 10))
    index = json.loads((run.folder / "product/index.json").read_text())
    assert index["forecast_duration_minutes"] == 360
    assert index["bounds"] == REGION
    assert [row["forecast_minutes"] for row in index["files"]] == run.frames
    assert not list(run.folder.glob("scratch-*"))
    assert sorted(path.name for path in run.live.iterdir()) == ["gpuwm", "tables"]


def test_partial_export_never_publishes_product(runner, isolated_pipeline, monkeypatch):
    run = isolated_pipeline

    def fail_after_first(task):
        if run.frames:
            raise ValueError("invalid output frame")
        return run.export(task)

    monkeypatch.setattr(runner, "export_frame", fail_after_first)
    with pytest.raises(ValueError, match="invalid output frame"):
        runner.run(run.folder, run.job, run.stages.append)
    assert run.frames == [250]
    assert not (run.folder / "product").exists()
    assert not list(run.folder.glob("scratch-*"))


def test_parallel_wps_assigns_every_hour_once_and_keeps_the_cycle(runner, tmp_path, monkeypatch):
    groups = []
    @contextmanager
    def pool(max_workers):
        assert max_workers <= 6
        yield SimpleNamespace(map=map)

    def block(task):
        _, _, cycle, first, last = task
        assert cycle == CYCLE.replace(tzinfo=None)
        assert first < last
        groups.extend(range(first, last + 1))

    monkeypatch.setattr(runner, 'ProcessPoolExecutor', pool)
    monkeypatch.setattr(runner, '_wps_block', block)
    (tmp_path / 'namelist.wps').write_text('')
    gpu = SimpleNamespace(namelist_value=lambda grid, key, value: grid + key + '=' + value + '\n')
    for duration in (6, 11, 12, 24, 31, 48):
        groups.clear()
        runner.prepare_weather(gpu, tmp_path, tmp_path, CYCLE, duration, list(range(64)))
        assert groups == list(range(duration + 1))

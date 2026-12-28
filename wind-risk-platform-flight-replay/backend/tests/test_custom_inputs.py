from datetime import datetime, timedelta, timezone

import numpy as np
from netCDF4 import Dataset
import pytest

from server_wrf_10min import gpu_forcing
from server_wrf_10min.custom_inputs import (
    PLATFORM_BOUNDS,
    align_to_frame,
    prepare_custom_blh,
    select_forcing,
    validate_request,
)


CYCLE = datetime(2026, 12, 27, 6, tzinfo=timezone.utc)
REQUEST = dict(west=118.0, east=120.0, south=30.0, north=32.0, hours=6)


def test_limit_measures_each_side_and_validates_coverage():
    assert validate_request(REQUEST, PLATFORM_BOUNDS) == REQUEST
    # Longitude spans the same number of degrees, but is narrower at 50N.
    high = dict(REQUEST, west=117.0, east=121.0, south=50.0, north=51.0)
    assert validate_request(high, PLATFORM_BOUNDS) == high
    with pytest.raises(ValueError, match="300 km"):
        validate_request(dict(high, south=18.0, north=19.0))
    with pytest.raises(ValueError, match="300 km"):
        validate_request(dict(REQUEST, north=33.0))
    with pytest.raises(ValueError, match="覆盖范围"):
        validate_request(dict(REQUEST, south=17.9, north=19.9), PLATFORM_BOUNDS)


@pytest.mark.parametrize("field,value", [
    ("west", float("nan")), ("east", float("inf")), ("west", "118.0"),
    ("north", True), ("south", -90.01), ("east", 181), ("east", 118),
    ("hours", "6"), ("hours", 6.0), ("hours", 18),
])
def test_validate_rejects_inconsistent_or_non_finite_input(field, value):
    with pytest.raises(ValueError):
        validate_request(dict(REQUEST, **{field: value}))


def test_frame_alignment_at_exact_boundary_with_timezone():
    launch = CYCLE.astimezone(timezone(timedelta(hours=8)))
    assert align_to_frame(launch) == CYCLE
    assert align_to_frame(launch + timedelta(microseconds=1)) == CYCLE + timedelta(minutes=10)


def _put(buffer, at, value, length=4):
    buffer[at:at + length] = value.to_bytes(length, "big")


def _section(number, length):
    section = bytearray(length)
    _put(section, 0, length)
    section[4] = number
    return section


def _sample_grib(root, cycle, hour, *, west=0, east=359.75, time_offset=0):
    """Make a compact binary fixture with GRIB2 sections 1, 3 and 4."""
    stamp = _section(1, 21)
    _put(stamp, 12, cycle.year, 2)
    stamp[14:19] = bytes([cycle.month, cycle.day, cycle.hour, 0, 0])
    grid = _section(3, 72)
    _put(grid, 30, round((east - west) * 4) + 1)
    _put(grid, 34, 721)
    _put(grid, 46, 90_000_000)
    _put(grid, 50, round(west * 1_000_000))
    _put(grid, 55, 0x80000000 | 90_000_000)
    _put(grid, 59, round(east * 1_000_000))
    _put(grid, 63, 250_000)
    _put(grid, 67, 250_000)
    product = _section(4, 34)
    product[17] = 1
    _put(product, 18, hour + time_offset)
    content = stamp + grid + product + b"7777"
    header = b"GRIB\x00\x00\x00\x02" + (16 + len(content)).to_bytes(8, "big")
    directory = root / cycle.strftime("%Y%m%d")
    directory.mkdir(exist_ok=True)
    path = directory / ("gfs.0p25.%s.f%03d.grib2" % (cycle.strftime("%Y%m%d%H"), hour))
    path.write_bytes(header + content)
    return path


def test_forcing_uses_latest_continuous_verified_cycle_and_next_frame(tmp_path):
    older = CYCLE - timedelta(hours=6)
    for cycle, last in [(older, 14), (CYCLE, 8)]:
        for hour in range(last + 1):
            if cycle == CYCLE and hour == 5:
                continue
            _sample_grib(tmp_path, cycle, hour)
    now = CYCLE + timedelta(hours=1, minutes=1)
    assert select_forcing(tmp_path, 6, now, min_bytes=0).cycle == older
    wrong_time = _sample_grib(tmp_path, CYCLE, 5, time_offset=1)
    assert select_forcing(tmp_path, 6, now, min_bytes=0).cycle == older
    wrong_time.write_bytes(wrong_time.read_bytes()[:-4])
    assert select_forcing(tmp_path, 6, now, min_bytes=0).cycle == older
    _sample_grib(tmp_path, CYCLE, 5)
    forecast = select_forcing(tmp_path, 6, now, min_bytes=0)
    assert forecast.cycle == CYCLE
    assert forecast.start_time == CYCLE + timedelta(hours=1, minutes=10)
    assert forecast.end_time - forecast.start_time == timedelta(hours=6)
    assert forecast.integration_hours == 8
    assert len(forecast.paths) == 9


def test_forcing_limits_to_actual_region_and_refuses_horizon_end(tmp_path):
    for hour in range(8):
        _sample_grib(tmp_path, CYCLE, hour, west=116, east=119)
    assert select_forcing(tmp_path, 6, CYCLE, min_bytes=0).bounds == dict(PLATFORM_BOUNDS, west=116, east=119)
    with pytest.raises(ValueError, match="覆盖范围"):
        select_forcing(tmp_path, 6, CYCLE, request=REQUEST, min_bytes=0)
    with pytest.raises(ValueError, match="连续覆盖"):
        select_forcing(tmp_path, 12, CYCLE, min_bytes=0)


def _wrf_grid(path):
    with Dataset(path, "w") as dataset:
        for key, size in [("Time", 1), ("south_north", 2), ("west_east", 2)]:
            dataset.createDimension(key, size)
        dims = ("Time", "south_north", "west_east")
        dataset.createVariable("XLAT", "f4", dims)[0] = [[30, 30], [31, 31]]
        dataset.createVariable("XLONG", "f4", dims)[0] = [[118, 119], [118, 119]]


def _hpbl(path, hour, longitudes, height):
    with Dataset(path, "w") as dataset:
        for name, size in [("time", 1), ("latitude", 2), ("longitude", 2)]:
            dataset.createDimension(name, size)
        time = dataset.createVariable("time", "f8", ("time",))
        time.reference_time = CYCLE.timestamp()
        time[0] = (CYCLE + timedelta(hours=hour)).timestamp()
        dataset.createVariable("latitude", "f4", ("latitude",))[:] = [29, 32]
        dataset.createVariable("longitude", "f4", ("longitude",))[:] = longitudes
        height_variable = dataset.createVariable("HPBL_surface", "f4", ("time", "latitude", "longitude"))
        height_variable.units = "m"
        height_variable[0] = height


def test_hpbl_reuses_valid_shared_input_and_fetches_outside_coverage(tmp_path, monkeypatch):
    production = tmp_path / "shared"
    production.mkdir()
    for dom in ("d01", "d02"):
        _wrf_grid(tmp_path / ("wrfinput_" + dom))
    _hpbl(production / "f000.nc", 0, [117, 120], 400)
    _hpbl(production / "f001.nc", 1, [117, 118], 400)
    before = (production / "f001.nc").read_bytes()
    fetched = []

    def fetch(cycle, hour, target, bounds):
        assert cycle == CYCLE
        assert bounds == (117, 120, 29, 32)
        fetched.append(hour)
        _hpbl(target, hour, [117, 120], 600)

    monkeypatch.setattr(gpu_forcing, "fetch_hpbl", fetch)
    prepare_custom_blh(CYCLE, 1, tmp_path, tmp_path / "private", production)
    assert fetched == [1]
    assert (production / "f001.nc").read_bytes() == before
    with np.load(tmp_path / "blh_d02.npz") as blh:
        assert list(blh["blh0"][:, 0, 0]) == [400, 600]
        assert list(blh["blh1"][:, 0, 0]) == [600, 600]
        assert list(blh["source_hour"][:, 0, 0]) == [0, 1]

"""Validate requested domains and select existing forcing for on-demand WRF."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import re


PLATFORM_BOUNDS = {"west": 73.0, "south": 18.0, "east": 135.0, "north": 54.0}
HOURS = (6, 12, 24)
COORDINATES = ("west", "south", "east", "north")
LIMIT_METERS = 300_000
WGS84_A = 6_378_137.0
WGS84_E2 = 0.0066943799901413165
_FILE = re.compile(r"gfs\.0p25\.(\d{10})\.f(\d{3})\.grib2\Z")


def contains(bounds, region):
    return (bounds["west"] <= region["west"] <= region["east"] <= bounds["east"]
            and bounds["south"] <= region["south"] <= region["north"] <= bounds["north"])


def region_size(region):
    """Return the widest east–west side and the north–south side, in meters."""
    south, north = map(math.radians, (region["south"], region["north"]))
    latitude = min(max(0.0, south), north)
    radius = WGS84_A / math.sqrt(1 - WGS84_E2 * math.sin(latitude) ** 2)
    width = radius * math.cos(latitude) * math.radians(region["east"] - region["west"])
    # Integrate meridional radius of curvature using Simpson's rule. Sixteen
    # subintervals are sufficient to better than 1 mm near the 300 km limit.
    step = (north - south) / 16
    radii = [WGS84_A * (1 - WGS84_E2) / (1 - WGS84_E2 * math.sin(south + i * step) ** 2) ** 1.5
             for i in range(17)]
    height = step / 3 * (radii[0] + radii[-1] + 4 * sum(radii[1:-1:2]) + 2 * sum(radii[2:-1:2]))
    return width, height


def validate_request(payload, bounds=None):
    if not isinstance(payload, dict) or set(payload) != set(COORDINATES) | {"hours"}:
        raise ValueError("请填写四个范围边界和预报时长。")
    region = {}
    for key in COORDINATES:
        value = payload[key]
        maximum = 180 if key in ("west", "east") else 90
        if type(value) not in (float, int) or not -maximum <= value <= maximum:
            raise ValueError("请输入有效的经纬度，经度须在 ±180° 内，纬度须在 ±90° 内。")
        region[key] = float(value)
    if region["west"] >= region["east"] or region["south"] >= region["north"]:
        raise ValueError("最西经度须小于最东经度，最南纬度须小于最北纬度。")
    if any(size > LIMIT_METERS for size in region_size(region)):
        raise ValueError("降尺度范围不能超过 300 km × 300 km，请缩小选择范围。")
    if bounds is not None and not contains(bounds, region):
        raise ValueError("选择范围超过已下载 GFS 的覆盖范围，请调整边界。")
    hours = payload["hours"]
    if type(hours) is not int or hours not in HOURS:
        raise ValueError("预报时长请选择 6、12 或 24 小时。")
    return dict(region, hours=hours)


def align_to_frame(now):
    if now.utcoffset() is None:
        raise ValueError("The forecast clock must have a UTC offset")
    now = now.astimezone(timezone.utc)
    frame = now.replace(minute=now.minute - now.minute % 10, second=0, microsecond=0)
    return frame if frame == now else frame + timedelta(minutes=10)


@dataclass(frozen=True)
class Forcing:
    cycle: datetime
    start_time: datetime
    end_time: datetime
    integration_hours: int
    paths: tuple
    bounds: dict
    forcing_bounds: dict


def _integer(data):
    return int.from_bytes(data, "big")


def _signed_coordinate(data, scale):
    # GRIB2 uses sign and magnitude for signed values, including latitude.
    raw = _integer(data)
    return (-1 if raw & 0x80000000 else 1) * (raw & 0x7FFFFFFF) * scale


def _forcing_grid(path, cycle, hour, min_bytes):
    """Read the first GRIB2 message's grid and timestamp without decoding fields."""
    with path.open("rb") as stream:
        stream.seek(0, 2)
        size = stream.tell()
        if size < min_bytes or size < 16:
            raise ValueError("Incomplete GFS file")
        stream.seek(-4, 2)
        if stream.read(4) != b"7777":
            raise ValueError("Incomplete GFS file")
        stream.seek(0)
        header = stream.read(16)
        if header[:4] != b"GRIB" or header[7] != 2 or not 16 < _integer(header[8:16]) <= size:
            raise ValueError("Invalid GFS GRIB2 header")
        first_message_end = _integer(header[8:16])
        stamp = bounds = None
        while stream.tell() < first_message_end - 4:
            prefix = stream.read(5)
            length = _integer(prefix[:4])
            if len(prefix) != 5 or length < 5 or stream.tell() + length - 5 > first_message_end - 4:
                raise ValueError("Invalid GFS GRIB2 section")
            number = prefix[4]
            if number not in (1, 3, 4):
                stream.seek(length - 5, 1)
                continue
            data = prefix + stream.read(min(length - 5, 128))
            stream.seek(max(0, length - 5 - 128), 1)
            if number == 1 and length >= 21:
                stamp = datetime(_integer(data[12:14]), *data[14:19], tzinfo=timezone.utc)
                if stamp != cycle:
                    raise ValueError("Different GFS forecast cycle")
            elif number == 3 and length >= 72 and _integer(data[12:14]) == 0:
                # Grid template 3.0, regular latitude and longitude.
                basic, subdivisions = _integer(data[38:42]), _integer(data[42:46])
                scale = basic / subdivisions if basic and 0 < subdivisions < 0xffffffff else 1e-6
                lat1 = _signed_coordinate(data[46:50], scale)
                lat2 = _signed_coordinate(data[55:59], scale)
                lon1 = _signed_coordinate(data[50:54], scale)
                lon2 = _signed_coordinate(data[59:63], scale)
                west, east = sorted((lon1, lon2))
                south, north = sorted((lat1, lat2))
                nx, ny = _integer(data[30:34]), _integer(data[34:38])
                # GFS WPS inputs use a continuous east-positive 0..360 grid
                # within our supported geographic region. Reject wrapped subsets.
                di, dj = _integer(data[63:67]) * scale, _integer(data[67:71]) * scale
                if not (nx > 1 and ny > 1 and -90 <= south < north <= 90
                        and 0 <= west < east < 360
                        and math.isclose(east - west, (nx - 1) * di, abs_tol=1e-5)
                        and math.isclose(north - south, (ny - 1) * dj, abs_tol=1e-5)):
                    raise ValueError("GFS grid coverage could not be established")
                bounds = dict(west=west, south=south, east=east, north=north)
            elif number == 4 and length >= 34 and _integer(data[7:9]) == 0:
                # Product template 4.0 has the elapsed time and its units.
                # GFS identifies instantaneous analysis/forecast time in hours.
                if data[17] != 1 or _integer(data[18:22]) != hour:
                    raise ValueError("Different GFS valid time")
                if stamp is None or bounds is None:
                    raise ValueError("Missing GFS forecast time or grid")
                return bounds
        raise ValueError("Missing GFS forecast time or grid")


def _intersection(a, b):
    return {
        "west": max(a["west"], b["west"]), "south": max(a["south"], b["south"]),
        "east": min(a["east"], b["east"]), "north": min(a["north"], b["north"]),
    }


def select_forcing(gfs_dir, hours, now=None, *, request=None, coverage=None,
                   queue_margin_minutes=10, min_bytes=2 * 1024**2):
    """Pin the newest local cycle with continuous hours through the request.

    WRF integrates from that cycle's analysis on hourly WPS boundaries.
    Only the requested interval contributes published 10-minute frames.
    """
    if type(hours) is not int or hours not in HOURS:
        raise ValueError("预报时长请选择 6、12 或 24 小时。")
    if request is not None:
        request = validate_request(request, PLATFORM_BOUNDS)
        if request["hours"] != hours:
            raise ValueError("预报时长与任务配置不一致。")
    now = now or datetime.now(timezone.utc)
    start = align_to_frame(now)
    now = now.astimezone(timezone.utc)
    end = start + timedelta(hours=hours)
    forcing_end = end + timedelta(minutes=max(0, queue_margin_minutes))
    # The producer keeps a 48-hour forecast. Older cycles cannot cover the
    # requested end, so there is no need to scan old archive directories.
    cycles = {}
    day = (start - timedelta(hours=48)).date()
    while day <= now.date():
        folder = Path(gfs_dir) / day.strftime("%Y%m%d")
        for path in folder.glob("gfs.0p25.*.grib2"):
            match = _FILE.fullmatch(path.name)
            if match and match[1][:8] == folder.name:
                cycles.setdefault(match[1], {})[int(match[2])] = path
        day += timedelta(days=1)

    outside_coverage = False
    for label, indexed in sorted(cycles.items(), reverse=True):
        try:
            cycle = datetime.strptime(label, "%Y%m%d%H").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if cycle > now or cycle.hour % 6:
            continue
        integration_hours = math.ceil((forcing_end - cycle).total_seconds() / 3600)
        if integration_hours > 48 or any(i not in indexed for i in range(integration_hours + 1)):
            continue
        paths = tuple(indexed[i] for i in range(integration_hours + 1))
        try:
            grids = [_forcing_grid(path, cycle, i, min_bytes) for i, path in enumerate(paths)]
        except (OSError, ValueError):
            continue
        # WPS steps require an unchanged source grid throughout this cycle.
        forcing_bounds = grids[0]
        if any(grid != forcing_bounds for grid in grids[1:]):
            continue
        available = _intersection(forcing_bounds, PLATFORM_BOUNDS)
        if coverage is not None:
            available = _intersection(available, coverage)
        if available["west"] >= available["east"] or available["south"] >= available["north"]:
            outside_coverage = True
            continue
        if request is not None and not contains(available, request):
            outside_coverage = True
            continue
        return Forcing(cycle, start, end, integration_hours, paths, available, forcing_bounds)
    if outside_coverage:
        raise ValueError("选择范围超过已下载 GFS 的覆盖范围，请调整边界。")
    raise ValueError("已下载 GFS 尚不能连续覆盖所选时段，请稍后重试或选择更短时长。")


def prepare_custom_blh(cycle, hours, case, cache, production_cache, *, report=None):
    """Prepare the existing C1R surface forcing using read-only shared records."""
    from concurrent.futures import ThreadPoolExecutor
    import numpy as np
    from netCDF4 import Dataset
    if __package__:
        from .gpu_forcing import fetch_hpbl, interpolate
    else:
        from gpu_forcing import fetch_hpbl, interpolate

    grids = {}
    for domain in ("d01", "d02"):
        with Dataset(str(case / ("wrfinput_" + domain))) as dataset:
            grids[domain] = tuple(np.asarray(dataset[key][0]) for key in ("XLAT", "XLONG"))
    lat, lon = grids["d01"]
    bounds = (math.floor(lon.min()) - 1, math.ceil(lon.max()) + 1,
              math.floor(lat.min()) - 1, math.ceil(lat.max()) + 1)
    cache.mkdir(parents=True, exist_ok=True)

    def read_hour(path, hour):
        with Dataset(str(path)) as dataset:
            var, time = dataset["HPBL_surface"], dataset["time"]
            if (var.units != "m" or len(time) != 1 or time.reference_time != cycle.timestamp()
                    or time[0] != (cycle + timedelta(hours=hour)).timestamp()):
                raise ValueError("GFS HPBL units or forecast lineage mismatch")
            lats = dataset["latitude"][:]
            lons = dataset["longitude"][:]
            field = np.ma.filled(var[0], np.nan)
        values = {}
        for domain, (target_lat, target_lon) in grids.items():
            value = interpolate(lats, lons, field, target_lat, target_lon)
            if not np.all(np.isfinite(value)) or np.any(value <= 0):
                raise ValueError("Missing or nonpositive GFS HPBL")
            values[domain] = value
        return values

    series = {domain: {} for domain in grids}
    download = []
    for hour in range(hours + 1):
        filename = "f%03d.nc" % hour
        for source in (production_cache / filename, cache / filename):
            try:
                values = read_hour(source, hour)
            except (OSError, KeyError, ValueError, AttributeError):
                continue
            for domain, value in values.items():
                series[domain][hour] = value
            break
        else:
            download.append((hour, cache / filename))

    if report:
        report(hours + 1 - len(download), len(download))
    # Each fetch is independent. Perform all NetCDF reads in this thread,
    # since the linked netCDF C library may not support concurrent access.
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda item: fetch_hpbl(cycle, item[0], item[1], bounds), download))
    for hour, path in download:
        for domain, value in read_hour(path, hour).items():
            series[domain][hour] = value
    for domain, values in series.items():
        array = np.stack([values[hour] for hour in range(hours + 1)])
        source_hour = np.broadcast_to(np.arange(hours + 1, dtype="f4")[:, None, None], array.shape)
        np.savez(case / ("blh_" + domain + ".npz"), blh0=array,
                 blh1=np.concatenate((array[1:], array[-1:])), source_hour=source_hour)

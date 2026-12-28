"""Prepare the custom WRF GEOGRID data catalogue from verified UCAR archives."""
import argparse
import bz2
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile


BASE = Path("/root/pyWRF-automation")
ROOT = BASE / "operations/custom_downscale"
CURL = "/opt/miniconda3/envs/pywrf/bin/curl"
UCAR = "https://www2.mmm.ucar.edu/wrf/src/wps_files"
ARCHIVES = {
    "modis_landuse_20class_30s_with_lakes": (32_532_921, "fe052cc1000638c32ac7191c779ad070efae458ff0751bc4aa2a716e38bec578"),
    "soiltype_bot_30s": (1_919_818, "818febf2d141a46152f0990877e3ca15fd23a61961d978f71f5fdd0ea80bb335"),
    "greenfrac_fpar_modis": (990_624_380, "a31d44c7b0c3dfcbaf933b3c30b4c6e52762a3451cf4e1951d7b49f3751b4d03"),
    "orogwd_10m": (3_332_672, "0e8c292c901e5148cb80849dc154d19cc885393658c5725741da597859777e5c"),
}
SHARED = {
    "WPS_GEOG_HIGH_RES": ("topo_gmted2010_30s", "soiltype_top_30s", "varsso", "varsso_10m"),
    "WPS_GEOG_LOW_RES": ("soiltemp_1deg", "albedo_modis", "lai_modis_10m", "maxsnowalb_modis"),
}
TOPOGRAPHIC_FIELDS = {"con", "var", "oa1", "oa2", "oa3", "oa4", "ol1", "ol2", "ol3", "ol4"}
TILE = re.compile(r"[0-9]+-[0-9]+\.[0-9]+-[0-9]+\Z")


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            sha.update(block)
    return sha.hexdigest()


def fetch_archive(name, directory, offline):
    target = directory / (name + ".tar.bz2")
    size, checksum = ARCHIVES[name]
    url = UCAR + "/" + target.name
    if target.is_symlink() or target.exists() and not target.is_file():
        raise ValueError("Unexpected archive or path: " + str(target))
    if target.is_file() and target.stat().st_size == size and digest(target) == checksum:
        return target, url
    if offline:
        raise ValueError("Missing or incomplete UCAR archive: " + target.name)
    with tempfile.TemporaryDirectory(prefix="fetch-", dir=str(directory)) as workspace:
        temporary = Path(workspace) / target.name
        subprocess.run([
            CURL, "-q", "--proto", "=https", "--proto-redir", "=https", "--fail", "--location",
            "--silent", "--show-error", "--connect-timeout", "20", "--max-time", "3600", "--retry", "3",
            "--max-filesize", str(size), "--output", str(temporary), url,
        ], check=True)
        if temporary.stat().st_size != size or digest(temporary) != checksum:
            raise ValueError("UCAR archive differs from the audited copy: " + target.name)
        temporary.replace(target)
    return target, url


def verify_data_directory(path):
    index = path / "index"
    if not index.is_file() or not any(TILE.fullmatch(entry.name) and entry.is_file() for entry in path.iterdir()):
        raise ValueError("Incomplete WPS static data directory: " + str(path))


def unpack_archive(archive_path, destination, name):
    """Extract known WPS paths as regular data, enforcing file and size limits."""
    written = 0
    members = 0
    with bz2.open(str(archive_path), "rb") as decoded:
        with tarfile.open(fileobj=decoded, mode="r|", bufsize=1024**2) as archive:
            for member in archive:
                parts = PurePosixPath(member.name).parts
                if not parts or parts[0] != name or ".." in parts or "\\" in member.name:
                    raise ValueError("Unexpected top-level entry: " + member.name)
                nested = name == "orogwd_10m" and len(parts) > 1 and parts[1] in TOPOGRAPHIC_FIELDS
                target = destination.joinpath(*parts)
                if member.isdir() and (len(parts) == 1 or nested and len(parts) == 2):
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                valid_depth = len(parts) == (3 if name == "orogwd_10m" else 2)
                if (not member.isreg() or member.issparse() or not valid_depth
                        or name == "orogwd_10m" and not nested
                        or parts[-1] != "index" and not TILE.fullmatch(parts[-1])):
                    raise ValueError("Unexpected file in WPS archive: " + member.name)
                if member.size <= 0:
                    raise ValueError("Empty file in WPS archive: " + member.name)
                written += member.size
                members += 1
                if written > 32 * 1024**3 or members > 10_000:
                    raise ValueError("Too much expanded WPS data")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, length=1024**2)
        # Drive the decoder to EOF so the final bzip2 checksum is checked.
        while decoded.read(1024**2):
            pass
    path = destination / name
    if name == "orogwd_10m":
        for field in sorted(TOPOGRAPHIC_FIELDS):
            verify_data_directory(path / field)
    else:
        verify_data_directory(path)
    return {"data_files": members, "expanded_bytes": written}


def prepare(offline=False):
    from fcntl import flock, LOCK_EX

    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    if ROOT.resolve(strict=True) != ROOT:
        raise ValueError("Unexpected custom WRF directory")
    download = ROOT / ".geog-download"
    download.mkdir(exist_ok=True, mode=0o700)
    if download.is_symlink():
        raise ValueError("Unexpected WPS archive directory")
    target = ROOT / "geog"
    with (ROOT / "geog.lock").open("a") as lock:
        flock(lock.fileno(), LOCK_EX)
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not (target / "manifest.json").is_file():
                raise ValueError("Existing WPS geog directory is not managed by this command")
            return target
        if shutil.disk_usage(ROOT).free < 40 * 1024**3:
            raise ValueError("At least 40 GiB of free space is required for WPS static data")
        sources = {}
        archives = {}
        for group, items in SHARED.items():
            for name in items:
                source = (BASE / "WRF_GEOG" / group / name).resolve(strict=True)
                verify_data_directory(source)
                sources[name] = source
        # Complete downloads before creating the temporary extraction tree.
        for name in ARCHIVES:
            archives[name] = fetch_archive(name, download, offline)
        with tempfile.TemporaryDirectory(prefix=".geog-stage-", dir=str(ROOT)) as work:
            release = Path(work) / "geog"
            release.mkdir()
            records = {}
            for name, source in sources.items():
                (release / name).symlink_to(source, target_is_directory=True)
            for name, (archive, url) in archives.items():
                print("Extracting " + name, flush=True)
                records[name] = dict(unpack_archive(archive, release, name),
                                     bytes=archive.stat().st_size, sha256=ARCHIVES[name][1], url=url)
            manifest = dict(generated_at=datetime.now(timezone.utc).isoformat(),
                            archive_sources=records, shared_sources={k: str(v) for k, v in sources.items()})
            (release / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            release.replace(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Use only previously downloaded archives")
    print(prepare(offline=parser.parse_args().offline))

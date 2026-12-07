"""Forecast identity shared by selectors and version-addressed display frames."""
import hashlib
import json
import os


def planning_revision_check(source, paths):
    """Pin source files, folder membership and published cycles for a running job."""
    from . import wrf_cache_provider as wrf, gfs_provider as gfs
    folders = {}
    for path in paths:
        folders.setdefault(path.parent, set()).add(os.path.normcase(path.name))
    suffix = '.npz' if source == 'wrf' else '.grib2'

    def revision():
        files = {}
        try:
            for folder, pinned_names in folders.items():
                found = 0
                # On Windows the directory enumeration already carries size and
                # mtime. Checking every pinned path with Path.stat() reopens it.
                with os.scandir(folder) as entries:
                    for entry in entries:
                        name = os.path.normcase(entry.name)
                        if name in pinned_names:
                            stat = entry.stat()
                            files[folder, name] = stat.st_mtime_ns, stat.st_size
                            found += 1
                        elif name.endswith(suffix):
                            files[folder, name] = None
                if found != len(pinned_names):
                    return None
            cycles = frozenset()
            if folders and source == 'wrf':
                with os.scandir(wrf.cache_dir()) as entries:
                    cycles = frozenset(e.name for e in entries if len(e.name) == 10 and e.name.isdigit() and e.is_dir())
            elif folders:
                cycles = frozenset((row.path, row.cycle) for row in gfs.discover_files())
            return files, cycles
        except OSError:
            return None

    initial = revision()
    return lambda: initial is not None and revision() == initial


def forecast_revision(source):
    from . import wrf_cache_provider as wrf, gfs_provider as gfs
    index = wrf.load_index() if source == 'wrf' else {}
    paths = ([wrf.cache_dir() / row['path'] for row in index.get('files', [])]
             if source == 'wrf' else [row.path for row in gfs.discover_files()])
    revisions = []
    for path in paths:
        if path.is_file():
            stat = path.stat()
            revisions.append((str(path), stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns))
    identity = (index.get('wind_time_model'), sorted((r['path'], r.get('sha256')) for r in index.get('files', [])),
                sorted(revisions)) if source == 'wrf' else sorted(revisions)
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]

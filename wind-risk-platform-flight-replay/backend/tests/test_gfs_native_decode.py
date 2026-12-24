"""Exercise the native fast path with real, tiny GRIB2 messages."""
import numpy as np
import pytest

from app import gfs_provider as gfs


def test_native_grib_matches_original_reader_and_rejects_ambiguous_fields(tmp_path, monkeypatch):
    ec = pytest.importorskip('eccodes')
    pytest.importorskip('cfgrib')
    path = tmp_path / 'gfs.0p25.2026121800.f001.grib2'

    def append(category, parameter, surface, height):
        handle = ec.codes_grib_new_from_samples('regular_ll_sfc_grib2')
        try:
            for key, value in [('centre', 'kwbc'), ('dataDate', 20261218), ('dataTime', 0),
                               ('forecastTime', 1), ('parameterCategory', category),
                               ('parameterNumber', parameter), ('typeOfFirstFixedSurface', surface), ('level', height)]:
                ec.codes_set(handle, key, value)
            count = ec.codes_get_long(handle, 'numberOfDataPoints')
            ec.codes_set_values(handle, np.linspace(parameter, parameter + 1, count))
            with path.open('ab') as stream:
                ec.codes_write(handle, stream)
        finally:
            ec.codes_release(handle)

    append(3, 5, 1, 0)
    append(2, 2, 103, 10)   # Not the requested height.
    append(2, 2, 103, 100)
    item = gfs.describe_grib(path)
    assert gfs._native_fields(item, 100) is None
    append(2, 3, 103, 100)
    assert gfs._native_fields(item, 100) is not None
    fast = gfs.get_frozen_grid(item, '100m AGL')
    with monkeypatch.context() as patch:
        patch.setattr(gfs, '_native_fields', lambda *args: None)
        original = gfs.get_frozen_grid(item, '100m AGL')
    for key in ('lats', 'lons', 'u', 'v', 'terrain'):
        np.testing.assert_array_equal(getattr(fast, key), getattr(original, key))
    append(2, 3, 103, 100)
    assert gfs._native_fields(item, 100) is None

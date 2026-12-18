"""Reading values back through the virtual store and comparing with the file."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from vzc.core.formats import FormatFamily
from vzc.pipeline._attempt import attempt_one
from vzc.pipeline._readcheck import compare_with_source

pytest.importorskip("h5netcdf")


def _write(path: Path, *, offset: float = 0.0, with_text: bool = False) -> Path:
    ds = xr.Dataset(
        {
            "temp": (
                ("time", "lat"),
                np.arange(12, dtype="float32").reshape(3, 4) + offset,
            ),
            "count": (("time",), np.array([1, 2, 3], dtype="int16")),
        },
        coords={"time": [0, 1, 2], "lat": [10.0, 20.0, 30.0, 40.0]},
    )
    if with_text:
        ds["label"] = (("time",), np.array(["a", "b", "c"], dtype=object))
    ds.to_netcdf(
        path,
        engine="h5netcdf",
        encoding={"temp": {"zlib": True, "chunksizes": (1, 4), "_FillValue": None}},
    )
    return path


def _manifest_store(path: Path):
    from obspec_utils.registry import ObjectStoreRegistry
    from obstore.store import LocalStore
    from virtualizarr.parsers import HDFParser

    store = LocalStore(prefix=str(path.parent))
    registry = ObjectStoreRegistry({f"file://{path.parent}": store})
    return HDFParser()(url=f"file://{path}", registry=registry), store


def test_values_read_through_the_virtual_store_equal_the_file(tmp_path: Path):
    path = _write(tmp_path / "a.nc")
    manifest_store, _ = _manifest_store(path)

    check = compare_with_source(manifest_store, path)

    assert check.different == 0
    assert check.equal == 4  # temp, count, time, lat
    assert check.different_variables == []


def test_a_variable_whose_bytes_differ_is_named(tmp_path: Path):
    """References into one file, compared against another with other values."""
    manifest_store, _ = _manifest_store(_write(tmp_path / "a.nc"))
    other = _write(tmp_path / "b.nc", offset=100.0)

    check = compare_with_source(manifest_store, other)

    assert check.different_variables == ["temp"]
    assert check.different == 1
    assert check.equal == 3


def test_text_variables_are_skipped_not_compared(tmp_path: Path):
    path = _write(tmp_path / "a.nc", with_text=True)
    manifest_store, _ = _manifest_store(path)

    check = compare_with_source(manifest_store, path)

    assert check.different == 0
    assert check.skipped >= 1


def test_variables_over_the_size_cap_are_skipped(tmp_path: Path):
    path = _write(tmp_path / "a.nc")
    manifest_store, _ = _manifest_store(path)

    check = compare_with_source(manifest_store, path, max_variable_bytes=10)

    # temp is 48 bytes; count (6), lat (32) and time (24) straddle the cap.
    assert check.skipped >= 1
    assert check.different == 0
    assert check.equal + check.skipped == 4


def test_attempt_records_the_read_check_when_given_the_source_file(tmp_path: Path):
    path = _write(tmp_path / "a.nc")
    _, store = _manifest_store(path)

    result = attempt_one(
        url=f"file://{path}",
        family=FormatFamily.NETCDF4,
        store=store,
        read_check_path=path,
    )

    assert result.dataset_success is True
    assert result.read_checked is True
    assert result.read_equal == 4
    assert result.read_different == 0
    assert result.read_error is None


def test_attempt_leaves_the_read_check_unset_when_not_asked(tmp_path: Path):
    path = _write(tmp_path / "a.nc")
    _, store = _manifest_store(path)

    result = attempt_one(url=f"file://{path}", family=FormatFamily.NETCDF4, store=store)

    assert result.read_checked is None
    assert result.read_equal is None


def test_attempt_records_a_read_check_error_without_failing(tmp_path: Path):
    path = _write(tmp_path / "a.nc")
    _, store = _manifest_store(path)

    result = attempt_one(
        url=f"file://{path}",
        family=FormatFamily.NETCDF4,
        store=store,
        read_check_path=tmp_path / "missing.nc",
    )

    assert result.success is True
    assert result.read_checked is False
    assert result.read_error


def test_run_attempt_reads_back_from_the_cached_granule(tmp_path: Path):
    """End to end through the attempt loop: cached file in, read columns out."""
    import shutil
    from datetime import datetime, timezone

    from tests.conftest import make_collection, make_granule, make_state

    from vzc.pipeline._attempt import _run_attempt
    from vzc.pipeline._stores import cache_layout_path
    from vzc.state._results import iter_rows

    url = "https://example.test/bucket/a.nc"
    cache_dir = tmp_path / "cache"
    cached = cache_layout_path(cache_dir, url)
    cached.parent.mkdir(parents=True)
    shutil.copy(_write(tmp_path / "a.nc"), cached)
    state = make_state(
        collections=[make_collection("C1", provider="PROV")],
        granules=[
            make_granule(
                "C1",
                "G1",
                https_url=url,
                sampled_at=datetime.now(timezone.utc),
            )
        ],
    )
    overrides = tmp_path / "overrides.toml"
    overrides.write_text("")

    _run_attempt(
        state,
        access="external",
        timeout_s=60,
        results_dir=tmp_path / "results",
        cache_dir=cache_dir,
        overrides_path=overrides,
        read_check=True,
    )

    (row,) = list(iter_rows(tmp_path / "results"))
    assert row["dataset_success"] is True
    assert row["read_checked"] is True
    assert row["read_different"] == 0
    assert row["read_equal"] == 4

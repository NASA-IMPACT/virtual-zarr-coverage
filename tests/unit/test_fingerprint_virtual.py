"""Fingerprints of real virtual datasets.

The other cubability tests build fingerprint dicts by hand. These write small
netCDF-4 files, open them the way ``attempt`` does (``HDFParser`` then
``ManifestStore.to_virtual_dataset``) and fingerprint the result, so they
exercise ``extract_fingerprint`` against ``ManifestArray``-backed variables.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import xarray as xr

from vzc.pipeline._cubability import (
    CubabilityVerdict,
    DifferenceKind,
    RemedyTier,
    check_cubability,
    extract_fingerprint,
)

pytest.importorskip("h5netcdf")


def _write_granule(
    path: Path,
    *,
    day: int = 0,
    time_units: str = "minutes since 2020-01-01 00:30:00",
    shuffle: bool = False,
    chunks: tuple[int, int, int] = (1, 4, 5),
    scale_factor: float | None = None,
    fill_value: float = -9999.0,
    dtype: str = "float32",
    steps: int = 1,
    extra_variable: bool = False,
) -> Path:
    """A granule of `steps` daily steps: ``temp(time, lat, lon)``, deflated."""
    time = (
        np.array(["2020-01-01T00:30"], dtype="datetime64[ns]")
        + np.arange(steps).astype("timedelta64[D]")
        + np.timedelta64(day, "D")
    )
    ds = xr.Dataset(
        {
            "temp": (
                ("time", "lat", "lon"),
                np.zeros((steps, 4, 5), dtype="float32"),
                {"units": "K"},
            )
        },
        coords={
            "time": time,
            "lat": np.linspace(-45, 45, 4, dtype="float32"),
            "lon": np.linspace(-90, 90, 5, dtype="float32"),
        },
    )
    temp_encoding: dict[str, Any] = {
        "chunksizes": chunks,
        "zlib": True,
        "shuffle": shuffle,
        "_FillValue": np.dtype(dtype).type(fill_value),
        "dtype": dtype,
    }
    if scale_factor is not None:
        temp_encoding["scale_factor"] = scale_factor
    encoding = {
        "temp": temp_encoding,
        "time": {"units": time_units, "dtype": "int32"},
    }
    if extra_variable:
        ds["extra"] = ds["temp"].copy()
        encoding["extra"] = dict(temp_encoding)
    ds.to_netcdf(path, engine="h5netcdf", encoding=encoding)
    return path


def _virtual_dataset(path: Path) -> xr.Dataset:
    from obspec_utils.registry import ObjectStoreRegistry
    from obstore.store import LocalStore
    from virtualizarr.parsers import HDFParser

    store = LocalStore(prefix=str(path.parent))
    registry = ObjectStoreRegistry({f"file://{path.parent}": store})
    manifest_store = HDFParser()(url=f"file://{path}", registry=registry)
    return manifest_store.to_virtual_dataset()


def _fingerprint(path: Path) -> Any:
    return extract_fingerprint(_virtual_dataset(path))


def test_virtual_variable_chunks_come_from_the_manifest_array(tmp_path: Path):
    fp = _fingerprint(_write_granule(tmp_path / "a.nc", chunks=(1, 2, 5)))
    assert fp["data_vars"]["temp"]["chunks"] == [1, 2, 5]


def test_virtual_variable_codecs_come_from_the_array_metadata(tmp_path: Path):
    plain = _fingerprint(_write_granule(tmp_path / "plain.nc", shuffle=False))
    shuffled = _fingerprint(_write_granule(tmp_path / "shuffled.nc", shuffle=True))
    assert any("zlib" in c.lower() for c in plain["data_vars"]["temp"]["codecs"])
    assert not any("shuffle" in c.lower() for c in plain["data_vars"]["temp"]["codecs"])
    assert any("shuffle" in c.lower() for c in shuffled["data_vars"]["temp"]["codecs"])


def test_time_units_of_a_loaded_coordinate_are_recorded(tmp_path: Path):
    fp = _fingerprint(
        _write_granule(
            tmp_path / "a.nc", time_units="minutes since 2020-01-01 00:30:00"
        )
    )
    # xarray writes the epoch in ISO form ("...01T00:30:00").
    units = fp["coords"]["time"]["decode_attrs"]["units"]
    assert units.startswith("minutes since 2020-01-01")


def test_packing_attributes_of_a_virtual_variable_are_recorded(tmp_path: Path):
    fp = _fingerprint(_write_granule(tmp_path / "a.nc", scale_factor=0.5))
    attrs = fp["data_vars"]["temp"]["decode_attrs"]
    assert attrs["scale_factor"] == "0.5"
    assert attrs["units"] == "K"
    assert "_FillValue" in attrs


def test_storage_fill_value_of_a_virtual_variable_is_recorded(tmp_path: Path):
    fp = _fingerprint(_write_granule(tmp_path / "a.nc", fill_value=-9999.0))
    assert fp["data_vars"]["temp"]["storage_fill_value"] == "-9999.0"


def test_granules_with_a_per_file_time_epoch_are_feasible_with_a_caveat(
    tmp_path: Path,
):
    """The MERRA-2 pattern: each file counts time from its own first step."""
    fps = [
        _fingerprint(
            _write_granule(
                tmp_path / "d0.nc",
                day=0,
                time_units="minutes since 2020-01-01 00:30:00",
            )
        ),
        _fingerprint(
            _write_granule(
                tmp_path / "d1.nc",
                day=1,
                time_units="minutes since 2020-01-02 00:30:00",
            )
        ),
    ]
    result = check_cubability(fps)
    assert result.verdict is CubabilityVerdict.FEASIBLE
    assert result.concat_dim == "time"
    assert [d.kind for d in result.differences] == [
        DifferenceKind.TIME_ENCODING_DIFFERS
    ]
    assert result.differences[0].subject == "time"
    assert result.remedy_tier is RemedyTier.BUILD_OPTION


def test_granules_with_a_codec_change_are_incompatible(tmp_path: Path):
    """The Daymet pattern: shuffle is switched on partway through the record."""
    fps = [
        _fingerprint(_write_granule(tmp_path / "d0.nc", day=0, shuffle=False)),
        _fingerprint(_write_granule(tmp_path / "d1.nc", day=1, shuffle=True)),
    ]
    result = check_cubability(fps)
    assert result.verdict is CubabilityVerdict.INCOMPATIBLE
    assert DifferenceKind.CODECS_DIFFER in {d.kind for d in result.differences}
    assert result.remedy_tier is RemedyTier.PROTOTYPE


def test_matching_granules_have_no_differences(tmp_path: Path):
    fps = [
        _fingerprint(_write_granule(tmp_path / "d0.nc", day=0)),
        _fingerprint(_write_granule(tmp_path / "d1.nc", day=1)),
    ]
    result = check_cubability(fps)
    assert result.verdict is CubabilityVerdict.FEASIBLE
    assert result.differences == []
    assert result.remedy_tier is RemedyTier.NO_DIFFERENCE


def test_fingerprinting_does_not_load_a_lazily_opened_data_variable(tmp_path: Path):
    path = _write_granule(tmp_path / "a.nc")
    with xr.open_dataset(path, engine="h5netcdf") as ds:
        extract_fingerprint(ds)
        assert not ds["temp"].variable._in_memory


# What each kind of difference does to a real combine. `silent` in
# `_KIND_INFO` is a claim about VirtualiZarr's behaviour, so it is checked
# against VirtualiZarr: a release that starts or stops raising on one of
# these fails here instead of quietly making the survey's verdicts wrong.
_COMBINE_CASES = {
    DifferenceKind.CODECS_DIFFER: ({}, {"shuffle": True}),
    DifferenceKind.CHUNK_SHAPE_DIFFERS: ({}, {"chunks": (1, 2, 5)}),
    DifferenceKind.DTYPE_DIFFERS: ({}, {"dtype": "float64"}),
    DifferenceKind.INTERIOR_PARTIAL_CHUNK: (
        {"steps": 3, "chunks": (2, 4, 5)},
        {"steps": 3, "chunks": (2, 4, 5)},
    ),
    DifferenceKind.VARIABLES_DIFFER: ({}, {"extra_variable": True}),
    DifferenceKind.TIME_ENCODING_DIFFERS: (
        {},
        {"time_units": "minutes since 2020-01-02 00:30:00"},
    ),
    DifferenceKind.PACKING_DIFFERS: ({"scale_factor": 0.5}, {"scale_factor": 0.25}),
    DifferenceKind.FILL_VALUE_DIFFERS: ({}, {"fill_value": -32767.0}),
}


@pytest.mark.parametrize("kind", list(_COMBINE_CASES))
def test_a_difference_is_silent_exactly_when_a_real_combine_does_not_raise(
    tmp_path: Path, kind: DifferenceKind
):
    first, second = _COMBINE_CASES[kind]
    datasets = [
        _virtual_dataset(_write_granule(tmp_path / "d0.nc", day=0, **first)),
        _virtual_dataset(_write_granule(tmp_path / "d1.nc", day=3, **second)),
    ]
    result = check_cubability([extract_fingerprint(ds) for ds in datasets])
    found = {d.kind: d for d in result.differences}
    assert kind in found, f"the fixture should produce {kind}"

    try:
        xr.concat(datasets, dim="time", coords="minimal", compat="override")
        raised = False
    except Exception:
        raised = True

    assert found[kind].silent is (not raised)
    if all(d.silent for d in result.differences):
        assert result.verdict is CubabilityVerdict.FEASIBLE
    else:
        assert result.verdict is CubabilityVerdict.INCOMPATIBLE

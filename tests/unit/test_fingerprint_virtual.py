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
    complevel: int = 4,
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
        "complevel": complevel,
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
    DifferenceKind.MISSING_VALUE_MARKER_DIFFERS: ({}, {"fill_value": -32767.0}),
    DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS: (
        {"steps": 2, "chunks": (1, 4, 5)},
        {"steps": 2, "chunks": (2, 4, 5)},
    ),
    DifferenceKind.CODEC_PARAMETERS_DIFFER: ({"complevel": 1}, {"complevel": 9}),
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


def test_granules_that_stack_on_a_new_dimension_really_do(tmp_path: Path):
    """Same layout, same coordinates: nothing to concatenate along."""
    datasets = [
        _virtual_dataset(_write_granule(tmp_path / "p0.nc", day=0)),
        _virtual_dataset(_write_granule(tmp_path / "p1.nc", day=0)),
    ]
    result = check_cubability([extract_fingerprint(ds) for ds in datasets])
    assert result.verdict is CubabilityVerdict.FEASIBLE
    assert [d.kind for d in result.differences] == [DifferenceKind.NEEDS_NEW_DIMENSION]

    stacked = xr.concat(datasets, dim="granule", coords="minimal", compat="override")

    assert stacked["temp"].dims == ("granule", "time", "lat", "lon")


def test_coincident_granules_combine_without_raising(tmp_path: Path):
    """Which is why they are reported: the joined axis silently repeats."""
    datasets = [
        _virtual_dataset(_write_granule(tmp_path / "a.nc", day=0)),
        _virtual_dataset(_write_granule(tmp_path / "a_reprocessed.nc", day=0)),
        _virtual_dataset(_write_granule(tmp_path / "b.nc", day=1)),
    ]
    result = check_cubability([extract_fingerprint(ds) for ds in datasets])
    assert [d.kind for d in result.differences] == [DifferenceKind.COINCIDENT_GRANULES]
    assert result.differences[0].silent is True

    joined = xr.concat(datasets, dim="time", coords="minimal", compat="override")

    assert joined.sizes["time"] == 3


def test_unwritten_chunks_are_seen_in_the_manifest(tmp_path: Path):
    import h5py

    path = tmp_path / "sparse.nc"
    with h5py.File(path, "w") as f:
        temp = f.create_dataset(
            "temp", shape=(4, 4), chunks=(2, 2), dtype="f4", fillvalue=-1
        )
        temp[0:2, 0:2] = 1.0  # one of four chunks
        full = f.create_dataset("full", shape=(4, 4), chunks=(2, 2), dtype="f4")
        full[:] = 1.0
        for name in ("y", "x"):
            f.create_dataset(name, data=np.arange(4.0))
            f[name].make_scale(name)
        for dataset in (temp, full):
            dataset.dims[0].attach_scale(f["y"])
            dataset.dims[1].attach_scale(f["x"])

    fp = _fingerprint(path)

    assert fp["data_vars"]["temp"]["unwritten_chunks"] is True
    assert fp["data_vars"]["full"]["unwritten_chunks"] is False


def test_codec_parameters_are_part_of_the_fingerprint(tmp_path: Path):
    low = _fingerprint(_write_granule(tmp_path / "l1.nc", complevel=1))
    high = _fingerprint(_write_granule(tmp_path / "l9.nc", complevel=9))
    again = _fingerprint(_write_granule(tmp_path / "l9b.nc", complevel=9))
    assert low["data_vars"]["temp"]["codecs"] == high["data_vars"]["temp"]["codecs"]
    assert (
        low["data_vars"]["temp"]["codec_config"]
        != high["data_vars"]["temp"]["codec_config"]
    )
    assert (
        high["data_vars"]["temp"]["codec_config"]
        == again["data_vars"]["temp"]["codec_config"]
    )


def test_descriptive_attributes_are_recorded_for_review(tmp_path: Path):
    import h5py

    path = _write_granule(tmp_path / "a.nc")
    with h5py.File(path, "a") as f:
        f["temp"].attrs["long_name"] = "air temperature"
        f["temp"].attrs["standard_name"] = "air_temperature"
        f["temp"].attrs["valid_min"] = np.float32(150.0)

    described = _fingerprint(path)["data_vars"]["temp"]["descriptive_attrs"]

    assert described["long_name"] == "air temperature"
    assert described["standard_name"] == "air_temperature"
    assert described["valid_min"] == "150.0"

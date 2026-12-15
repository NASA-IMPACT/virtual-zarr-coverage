import pytest

from vzc.pipeline._cubability import (
    DIFFERENCE_REMEDIES,
    CubabilityVerdict,
    Difference,
    DifferenceKind,
    RemedyTier,
    check_cubability,
    fingerprint_from_json,
    fingerprint_to_json,
)


def _fp(
    time_size=10,
    time_hash="aaa",
    time_min=0,
    time_max=9,
    lat_hash="lat",
    dtype="float32",
    codecs=("Blosc",),
):
    return {
        "dims": {"time": time_size, "lat": 5, "lon": 10},
        "data_vars": {
            "temp": {
                "dtype": dtype,
                "dims": ["time", "lat", "lon"],
                "chunks": [1, 5, 10],
                "fill_value": None,
                "codecs": list(codecs),
            }
        },
        "coords": {
            "time": {
                "dtype": "int64",
                "dims": ["time"],
                "shape": [time_size],
                "values_hash": time_hash,
                "min": time_min,
                "max": time_max,
            },
            "lat": {
                "dtype": "float32",
                "dims": ["lat"],
                "shape": [5],
                "values_hash": lat_hash,
                "min": -45.0,
                "max": 45.0,
            },
            "lon": {
                "dtype": "float32",
                "dims": ["lon"],
                "shape": [10],
                "values_hash": "lon",
                "min": -90.0,
                "max": 90.0,
            },
        },
    }


def test_feasible_concat_on_time():
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19),
        _fp(time_hash="c", time_min=20, time_max=29),
    ]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert r.concat_dim == "time"
    assert r.reason == ""


def test_variable_missing_from_some_granules_is_reported_but_does_not_block():
    """VirtualiZarr 2.8 joins these; the variable reads as fill where absent."""
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19),
    ]
    fps[1]["data_vars"]["EXTRA"] = fps[1]["data_vars"]["temp"]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert "variables differ" in r.differences[0].detail
    assert r.differences[0].silent is True


def test_incompatible_dtype():
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19, dtype="float64"),
    ]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert "dtype" in r.reason


def test_incompatible_codecs():
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19, codecs=("Zstd",)),
    ]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert "codecs" in r.reason


def test_incompatible_non_concat_coord():
    # time_size varies (making time the unambiguous concat dim by size),
    # but lat_hash differs, which should fail as a non-concat coord mismatch.
    fps = [
        _fp(time_size=10, time_hash="a", time_min=0, time_max=9),
        _fp(
            time_size=20, time_hash="b", time_min=10, time_max=19, lat_hash="DIFFERENT"
        ),
    ]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert "lat" in r.reason


def test_incompatible_concat_coord_overlap():
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=5, time_max=15),
    ]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert "overlaps or reverses" in r.reason


def test_inconclusive_no_varying_dim():
    fps = [_fp(), _fp()]  # identical
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCONCLUSIVE
    assert "cannot identify" in r.reason


def test_inconclusive_ambiguous_concat_dim():
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19, lat_hash="differentlat"),
    ]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCONCLUSIVE
    assert "ambiguous concat dim" in r.reason


def test_incompatible_contiguous_vs_chunked_non_concat():
    # Granule A is contiguous on lat (chunks == lat size), granule B is chunked.
    # Non-concat dim sizes still match, but chunk shapes differ.
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19),
    ]
    fps[0]["data_vars"]["temp"]["chunks"] = [1, 5, 10]  # contiguous on lat (size 5)
    fps[1]["data_vars"]["temp"]["chunks"] = [1, 2, 10]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert "chunk shape incompatible" in r.reason


def test_inconclusive_too_few_fingerprints():
    r = check_cubability([_fp()])
    assert r.verdict is CubabilityVerdict.INCONCLUSIVE


def test_fingerprint_json_roundtrip():
    fp = _fp()
    s = fingerprint_to_json(fp)
    restored = fingerprint_from_json(s)
    assert restored == fp


# --- Difference classes and remedy tiers -----------------------------------


def _pair(**second):
    """Two consecutive granules; keyword arguments customise the second."""
    return [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19, **second),
    ]


def _kinds(result):
    return [d.kind for d in result.differences]


def test_matching_fingerprints_have_no_differences():
    r = check_cubability(_pair())
    assert r.differences == []
    assert r.remedy_tier is RemedyTier.NO_DIFFERENCE


def test_every_difference_is_collected_not_only_the_first():
    r = check_cubability(_pair(dtype="float64", codecs=("Zstd",)))
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert _kinds(r) == [DifferenceKind.DTYPE_DIFFERS, DifferenceKind.CODECS_DIFFER]
    assert all(d.subject == "temp" for d in r.differences)


def test_reason_is_the_first_blocking_difference():
    r = check_cubability(_pair(dtype="float64", codecs=("Zstd",)))
    assert r.reason == r.differences[0].detail
    assert "dtype" in r.reason


def test_remedy_tier_is_the_hardest_difference():
    fps = [
        _fp(time_size=10, time_hash="a", time_min=0, time_max=9),
        _fp(
            time_size=20,
            time_hash="b",
            time_min=10,
            time_max=29,
            codecs=("Zstd",),  # PROTOTYPE
            lat_hash="another grid",  # NO_KNOWN_ROUTE
        ),
    ]
    r = check_cubability(fps)
    assert _kinds(r) == [
        DifferenceKind.CODECS_DIFFER,
        DifferenceKind.COORD_VALUES_DIFFER,
    ]
    assert r.remedy_tier is RemedyTier.NO_KNOWN_ROUTE


def test_variables_missing_from_some_granules_need_only_a_build_option():
    fps = _pair()
    fps[1]["data_vars"]["EXTRA"] = dict(fps[1]["data_vars"]["temp"])
    r = check_cubability(fps)
    assert _kinds(r) == [DifferenceKind.VARIABLES_DIFFER]
    assert r.remedy_tier is RemedyTier.BUILD_OPTION


def test_shared_variables_are_still_compared_when_the_variable_sets_differ():
    fps = _pair(codecs=("Zstd",))
    fps[1]["data_vars"]["EXTRA"] = dict(fps[1]["data_vars"]["temp"])
    r = check_cubability(fps)
    assert _kinds(r) == [DifferenceKind.VARIABLES_DIFFER, DifferenceKind.CODECS_DIFFER]


def test_time_units_difference_is_silent_and_needs_only_a_build_option():
    fps = _pair()
    fps[0]["coords"]["time"]["decode_attrs"] = {"units": "minutes since 2020-01-01"}
    fps[1]["coords"]["time"]["decode_attrs"] = {"units": "minutes since 2020-01-02"}
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert _kinds(r) == [DifferenceKind.TIME_ENCODING_DIFFERS]
    assert r.differences[0].silent is True
    assert r.remedy_tier is RemedyTier.BUILD_OPTION


def test_calendar_difference_is_a_time_encoding_difference():
    fps = _pair()
    fps[0]["coords"]["time"]["decode_attrs"] = {
        "units": "days since 2000-01-01",
        "calendar": "standard",
    }
    fps[1]["coords"]["time"]["decode_attrs"] = {
        "units": "days since 2000-01-01",
        "calendar": "noleap",
    }
    assert _kinds(check_cubability(fps)) == [DifferenceKind.TIME_ENCODING_DIFFERS]


def test_scale_factor_difference_is_a_silent_packing_difference():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {"scale_factor": "0.01"}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {"scale_factor": "0.1"}
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert _kinds(r) == [DifferenceKind.PACKING_DIFFERS]
    assert r.differences[0].silent is True
    assert r.remedy_tier is RemedyTier.PROTOTYPE


def test_absent_scale_factor_equals_one_and_absent_add_offset_equals_zero():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {
        "scale_factor": "1.0",
        "add_offset": "0.0",
    }
    assert check_cubability(fps).differences == []


def test_cf_fill_value_difference_is_a_packing_difference():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {"_FillValue": "-9999.0"}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {"_FillValue": "-32767.0"}
    assert _kinds(check_cubability(fps)) == [DifferenceKind.PACKING_DIFFERS]


def test_data_variable_units_difference_has_no_known_route():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {"units": "K"}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {"units": "degC"}
    r = check_cubability(fps)
    assert _kinds(r) == [DifferenceKind.UNITS_DIFFER]
    assert r.differences[0].silent is True
    assert r.remedy_tier is RemedyTier.NO_KNOWN_ROUTE


def test_storage_fill_value_difference_is_silent_and_needs_a_prototype():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["storage_fill_value"] = "0.0"
    fps[1]["data_vars"]["temp"]["storage_fill_value"] = "-9999.0"
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert _kinds(r) == [DifferenceKind.FILL_VALUE_DIFFERS]
    assert r.differences[0].silent is True
    assert r.remedy_tier is RemedyTier.PROTOTYPE


def test_fingerprints_without_attributes_claim_no_attribute_difference():
    """Fingerprints recorded before attributes were captured stay comparable."""
    fps = _pair()
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {"units": "K", "scale_factor": "2.0"}
    fps[1]["data_vars"]["temp"]["storage_fill_value"] = "-9999.0"
    assert check_cubability(fps).differences == []


def test_chunk_length_change_along_the_concat_dim_is_incompatible():
    """Daymet North America: 1 x 1000 x 1000 becomes 10 x 300 x 300 in 2020."""
    fps = _pair()
    fps[1]["data_vars"]["temp"]["chunks"] = [5, 5, 10]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert _kinds(r) == [DifferenceKind.CHUNK_SHAPE_DIFFERS]
    assert "time" in r.differences[0].detail


def test_partial_chunk_in_an_earlier_granule_is_incompatible():
    fps = _pair()
    for fp in fps:
        fp["data_vars"]["temp"]["chunks"] = [4, 5, 10]  # 10 steps, chunks of 4
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert _kinds(r) == [DifferenceKind.INTERIOR_PARTIAL_CHUNK]
    assert r.remedy_tier is RemedyTier.PROTOTYPE


def test_partial_chunk_only_in_the_latest_granule_is_allowed():
    fps = [
        _fp(time_size=8, time_hash="a", time_min=0, time_max=7),
        _fp(time_size=10, time_hash="b", time_min=8, time_max=17),
    ]
    for fp in fps:
        fp["data_vars"]["temp"]["chunks"] = [4, 5, 10]
    assert check_cubability(fps).differences == []


def test_chunk_shape_difference_is_reported_without_a_concat_dim():
    """Granules with no dimension that varies (one file per day, no time axis)."""
    fps = [_fp(), _fp()]
    fps[1]["data_vars"]["temp"]["chunks"] = [1, 2, 10]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCOMPATIBLE
    assert _kinds(r) == [DifferenceKind.CHUNK_SHAPE_DIFFERS]


def test_too_few_fingerprints_have_no_remedy_tier():
    r = check_cubability([_fp()])
    assert r.remedy_tier is None
    assert r.differences == []


@pytest.mark.parametrize("kind", list(DifferenceKind))
def test_every_difference_kind_has_a_tier_and_an_explanation(kind):
    d = Difference(kind=kind, subject="x", detail="y")
    assert isinstance(d.tier, RemedyTier)
    assert isinstance(d.silent, bool)
    assert DIFFERENCE_REMEDIES[kind].strip()


def test_coordinate_missing_from_some_granules_does_not_make_its_dim_a_candidate():
    """Daymet: the `nv` bounds dimension has a coordinate in some years only."""
    fps = _pair()
    del fps[1]["coords"]["lat"]
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert r.concat_dim == "time"


def test_attribute_stored_as_an_array_of_bytes_is_fingerprinted():
    """Some HDF5 files store string attributes as object arrays holding bytes."""
    import numpy as np
    import xarray as xr

    from vzc.pipeline._cubability import extract_fingerprint

    ds = xr.Dataset(
        {"o3": (("lat",), np.zeros(3), {"units": np.array([b"DU"], dtype=object)})},
        coords={"lat": [0.0, 1.0, 2.0]},
    )
    fp = extract_fingerprint(ds)
    assert fp["data_vars"]["o3"]["decode_attrs"]["units"] == "DU"


# --- Cases found in review -------------------------------------------------


def test_reason_skips_a_silent_difference_that_comes_first():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {"units": "K"}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {"units": "degC"}
    fps[1]["data_vars"]["temp"]["chunks"] = [1, 2, 10]
    r = check_cubability(fps)
    assert _kinds(r)[0] is DifferenceKind.UNITS_DIFFER
    assert "chunk shape incompatible" in r.reason


def test_no_tier_is_claimed_when_no_concat_dim_was_found_and_nothing_differed():
    """Half the checks need a concat dim; without one 'no difference' is unknown."""
    fps = [
        _fp(time_size=8, time_hash="a", time_min=0, time_max=7),
        _fp(time_size=10, time_hash="b", time_min=8, time_max=17),
    ]
    fps[1]["dims"]["lat"] = 6
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.INCONCLUSIVE
    assert r.remedy_tier is None


def test_kinds_checked_leaves_out_the_checks_that_need_a_concat_dim():
    r = check_cubability([_fp(), _fp()])  # identical: no concat dim
    assert DifferenceKind.CHUNK_SHAPE_DIFFERS in r.kinds_checked
    assert DifferenceKind.INTERIOR_PARTIAL_CHUNK not in r.kinds_checked
    assert DifferenceKind.DIM_SIZE_DIFFERS not in r.kinds_checked


def test_kinds_checked_includes_the_concat_checks_when_a_concat_dim_is_found():
    r = check_cubability(_pair())
    assert DifferenceKind.INTERIOR_PARTIAL_CHUNK in r.kinds_checked
    assert DifferenceKind.CONCAT_COORD_OVERLAPS in r.kinds_checked


def test_kinds_checked_leaves_out_attributes_the_fingerprints_do_not_record():
    r = check_cubability(_pair())  # _fp() has no decode_attrs
    assert DifferenceKind.TIME_ENCODING_DIFFERS not in r.kinds_checked
    assert DifferenceKind.FILL_VALUE_DIFFERS not in r.kinds_checked
    fps = _pair()
    for fp in fps:
        for entry in [*fp["data_vars"].values(), *fp["coords"].values()]:
            entry["decode_attrs"] = {}
        fp["data_vars"]["temp"]["storage_fill_value"] = None
    r = check_cubability(fps)
    assert DifferenceKind.TIME_ENCODING_DIFFERS in r.kinds_checked
    assert DifferenceKind.FILL_VALUE_DIFFERS in r.kinds_checked


def test_dimension_of_a_variable_only_some_granules_carry_is_ignored():
    fps = _pair()
    fps[1]["data_vars"]["time_bnds"] = {
        "dtype": "float64",
        "dims": ["time", "nv"],
        "chunks": [1, 2],
        "fill_value": None,
        "codecs": [],
    }
    fps[1]["dims"]["nv"] = 2
    r = check_cubability(fps)
    assert r.concat_dim == "time"
    assert _kinds(r) == [DifferenceKind.VARIABLES_DIFFER]
    assert r.remedy_tier is RemedyTier.BUILD_OPTION


def test_chunks_are_not_compared_by_position_when_the_dims_differ():
    fps = _pair()
    fps[1]["data_vars"]["temp"]["dims"] = ["time", "lon", "lat"]
    fps[1]["data_vars"]["temp"]["chunks"] = [1, 10, 5]
    assert _kinds(check_cubability(fps)) == [DifferenceKind.DIMS_DIFFER]


def test_partial_chunk_is_reported_alongside_a_chunk_length_change():
    fps = _pair()  # 10 steps each
    fps[0]["data_vars"]["temp"]["chunks"] = [4, 5, 10]
    fps[1]["data_vars"]["temp"]["chunks"] = [3, 5, 10]
    assert _kinds(check_cubability(fps)) == [
        DifferenceKind.CHUNK_SHAPE_DIFFERS,
        DifferenceKind.INTERIOR_PARTIAL_CHUNK,
    ]


@pytest.mark.parametrize("calendar", [None, "gregorian", "Standard"])
def test_calendars_that_mean_standard_are_not_a_difference(calendar):
    fps = _pair()
    fps[0]["coords"]["time"]["decode_attrs"] = {
        "units": "days since 2000-01-01",
        "calendar": "standard",
    }
    second = {"units": "days since 2000-01-01"}
    if calendar is not None:
        second["calendar"] = calendar
    fps[1]["coords"]["time"]["decode_attrs"] = second
    assert check_cubability(fps).differences == []


def test_units_absent_from_some_granules_are_not_a_units_difference():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {"units": "K"}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {}
    assert check_cubability(fps).differences == []


def test_empty_fingerprints_are_skipped():
    r = check_cubability([_fp(), {}])
    assert r.verdict is CubabilityVerdict.INCONCLUSIVE
    assert "fewer than 2" in r.reason


def test_chunks_named_by_dimension_are_fingerprinted_as_lengths():
    import numpy as np
    import xarray as xr

    from vzc.pipeline._cubability import extract_fingerprint

    ds = xr.Dataset({"temp": (("time", "lat"), np.zeros((4, 3)))})
    ds["temp"].encoding["preferred_chunks"] = {"time": 2, "lat": 3}
    assert extract_fingerprint(ds)["data_vars"]["temp"]["chunks"] == [2, 3]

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
    fill_value=None,
):
    return {
        "dims": {"time": time_size, "lat": 5, "lon": 10},
        "data_vars": {
            "temp": {
                "dtype": dtype,
                "dims": ["time", "lat", "lon"],
                "chunks": [1, 5, 10],
                "fill_value": fill_value,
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


def test_granules_with_no_varying_dim_join_along_a_new_dimension():
    """SWOT passes, or daily files with no time axis: one layout, nothing to
    concatenate along, so they stack on a dimension the store adds."""
    fps = [_fp(), _fp()]  # identical
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert r.concat_dim is None
    assert _kinds(r) == [DifferenceKind.NEEDS_NEW_DIMENSION]
    assert r.differences[0].silent is True
    assert r.remedy_tier is RemedyTier.BUILD_OPTION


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
    assert _kinds(check_cubability(fps)) == [
        DifferenceKind.MISSING_VALUE_MARKER_DIFFERS
    ]


def test_data_variable_units_difference_is_silent():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {"units": "K"}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {"units": "degC"}
    r = check_cubability(fps)
    assert _kinds(r) == [DifferenceKind.UNITS_DIFFER]
    assert r.differences[0].silent is True


def test_storage_fill_value_difference_is_silent():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["storage_fill_value"] = "0.0"
    fps[1]["data_vars"]["temp"]["storage_fill_value"] = "-9999.0"
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert _kinds(r) == [DifferenceKind.FILL_VALUE_DIFFERS]
    assert r.differences[0].silent is True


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
    assert _kinds(r) == [DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS]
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
    assert _kinds(r) == [
        DifferenceKind.NEEDS_NEW_DIMENSION,
        DifferenceKind.CHUNK_SHAPE_DIFFERS,
    ]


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
    fps = [
        _fp(time_size=8, time_hash="a", time_min=0, time_max=7),
        _fp(time_size=10, time_hash="b", time_min=8, time_max=17),
    ]
    fps[1]["dims"]["lat"] = 6  # two candidates: ambiguous
    r = check_cubability(fps)
    assert DifferenceKind.CHUNK_SHAPE_DIFFERS in r.kinds_checked
    assert DifferenceKind.INTERIOR_PARTIAL_CHUNK not in r.kinds_checked
    assert DifferenceKind.DIM_SIZE_DIFFERS not in r.kinds_checked
    assert DifferenceKind.NEEDS_NEW_DIMENSION not in r.kinds_checked


def test_every_structural_check_counts_as_run_when_granules_stack():
    """With no varying dim there is nothing for the concat checks to find."""
    r = check_cubability([_fp(), _fp()])
    assert DifferenceKind.INTERIOR_PARTIAL_CHUNK in r.kinds_checked
    assert DifferenceKind.DIM_SIZE_DIFFERS in r.kinds_checked
    assert DifferenceKind.NEEDS_NEW_DIMENSION in r.kinds_checked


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
        DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS,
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


# --- Lessons from a hand-built SWOT cube ------------------------------------


def test_two_granules_covering_the_same_span_are_coincident_not_overlapping():
    """A forward-stream file and its reprocessed replacement fill one slot."""
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19),
    ]
    r = check_cubability(fps)
    assert _kinds(r) == [DifferenceKind.COINCIDENT_GRANULES]
    assert r.remedy_tier is RemedyTier.BUILD_OPTION


def test_partly_overlapping_granules_are_still_an_overlap():
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=5, time_max=15),
    ]
    assert _kinds(check_cubability(fps)) == [DifferenceKind.CONCAT_COORD_OVERLAPS]


def test_codec_parameter_change_is_seen_when_the_codec_names_match():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["codec_config"] = "level-4"
    fps[1]["data_vars"]["temp"]["codec_config"] = "level-9"
    r = check_cubability(fps)
    assert _kinds(r) == [DifferenceKind.CODEC_PARAMETERS_DIFFER]


def test_codec_parameters_are_not_reported_on_top_of_a_codec_change():
    fps = _pair(codecs=("Zstd",))
    fps[0]["data_vars"]["temp"]["codec_config"] = "x"
    fps[1]["data_vars"]["temp"]["codec_config"] = "y"
    assert _kinds(check_cubability(fps)) == [DifferenceKind.CODECS_DIFFER]


def _fill_pair(*, unwritten):
    fps = _pair()
    fps[0]["data_vars"]["temp"]["storage_fill_value"] = "0.0"
    fps[1]["data_vars"]["temp"]["storage_fill_value"] = "-9999.0"
    if unwritten is not None:
        fps[0]["data_vars"]["temp"]["unwritten_chunks"] = False
        fps[1]["data_vars"]["temp"]["unwritten_chunks"] = unwritten
    return fps


def test_fill_difference_needs_only_a_build_option_when_every_chunk_is_written():
    r = check_cubability(_fill_pair(unwritten=False))
    assert _kinds(r) == [DifferenceKind.FILL_VALUE_DIFFERS]
    assert r.remedy_tier is RemedyTier.BUILD_OPTION


def test_fill_difference_needs_a_prototype_when_a_granule_has_unwritten_chunks():
    r = check_cubability(_fill_pair(unwritten=True))
    assert _kinds(r) == [DifferenceKind.UNWRITTEN_CHUNK_FILL_DIFFERS]
    assert r.differences[0].silent is True
    assert r.remedy_tier is RemedyTier.PROTOTYPE


def test_fill_difference_without_chunk_information_says_so():
    r = check_cubability(_fill_pair(unwritten=None))
    assert _kinds(r) == [DifferenceKind.FILL_VALUE_DIFFERS]
    assert "not recorded" in r.differences[0].detail


def test_a_difference_names_the_granules_on_each_side():
    """A sample can straddle two eras of a record; say where the line falls."""
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19),
        _fp(time_hash="c", time_min=20, time_max=29, codecs=("Zstd",)),
    ]
    r = check_cubability(fps, labels=["G-2019", "G-2020", "G-2021"])
    detail = r.differences[0].detail
    assert "G-2019, G-2020" in detail
    assert "G-2021" in detail
    assert detail.index("G-2020") < detail.index("G-2021")


def test_details_are_unchanged_without_labels():
    r = check_cubability(_pair(codecs=("Zstd",)))
    assert r.differences[0].detail.endswith("('Zstd',)\"]")


# --- Units differences: a category for expert review ------------------------


def _units_pair(first: dict, second: dict, **attrs):
    fps = [
        _fp(time_hash="a", time_min=0, time_max=9),
        _fp(time_hash="b", time_min=10, time_max=19),
        _fp(time_hash="c", time_min=20, time_max=29),
    ]
    for fp, decode in zip(fps, (first, first, second)):
        fp["data_vars"]["temp"]["decode_attrs"] = dict(decode)
    for key, values in attrs.items():
        for fp, value in zip(fps, values):
            fp["data_vars"]["temp"].setdefault("descriptive_attrs", {})[key] = value
    return fps


def test_units_difference_is_for_review_not_a_dead_end():
    r = check_cubability(_units_pair({"units": "K"}, {"units": "degC"}))
    assert _kinds(r) == [DifferenceKind.UNITS_DIFFER]
    assert r.differences[0].tier is RemedyTier.NEEDS_REVIEW
    assert r.remedy_tier is RemedyTier.NEEDS_REVIEW
    assert r.verdict is CubabilityVerdict.FEASIBLE


def test_needs_review_ranks_above_a_build_option_and_below_a_prototype():
    order = list(RemedyTier)
    assert (
        order.index(RemedyTier.BUILD_OPTION)
        < order.index(RemedyTier.NEEDS_REVIEW)
        < order.index(RemedyTier.PROTOTYPE)
    )


def test_units_evidence_says_which_granules_state_which_units():
    fps = _units_pair({"units": "K"}, {"units": "degC"})
    r = check_cubability(fps, labels=["G-2019", "G-2020", "G-2021"])
    evidence = r.differences[0].evidence
    assert evidence["variable"] == "temp"
    assert evidence["role"] == "data variable"
    assert [(s["units"], s["granules"]) for s in evidence["sides"]] == [
        ("K", ["G-2019", "G-2020"]),
        ("degC", ["G-2021"]),
    ]


def test_units_evidence_carries_what_an_expert_needs_to_judge_it():
    """Names say what the variable is; packing says whether the numbers moved."""
    fps = _units_pair(
        {"units": "fraction", "scale_factor": "0.01"},
        {"units": "percent", "scale_factor": "1.0"},
        long_name=["sea ice fraction", "sea ice fraction", "sea ice percent"],
        standard_name=["sea_ice_area_fraction"] * 3,
        valid_max=["1.0", "1.0", "100.0"],
    )
    (units,) = [
        d
        for d in check_cubability(fps).differences
        if d.kind is DifferenceKind.UNITS_DIFFER
    ]
    sides = units.evidence["sides"]
    assert sides[0]["long_name"] == ["sea ice fraction"]
    assert sides[1]["long_name"] == ["sea ice percent"]
    assert sides[0]["standard_name"] == ["sea_ice_area_fraction"]
    assert sides[0]["valid_max"] == ["1.0"]
    assert sides[1]["valid_max"] == ["100.0"]
    assert sides[0]["scale_factor"] == ["0.01"]
    assert sides[1]["scale_factor"] == ["1.0"]
    assert sides[0]["dtype"] == ["float32"]


def test_units_evidence_flags_a_difference_of_spelling_only():
    spelled = check_cubability(_units_pair({"units": "mg m^-3"}, {"units": "MG M^-3"}))
    real = check_cubability(_units_pair({"units": "K"}, {"units": "degC"}))
    assert spelled.differences[0].evidence["spelling_only"] is True
    assert real.differences[0].evidence["spelling_only"] is False


def test_units_evidence_numbers_granules_when_no_labels_are_given():
    r = check_cubability(_units_pair({"units": "K"}, {"units": "degC"}))
    sides = r.differences[0].evidence["sides"]
    assert sides[0]["granules"] == ["granule 1", "granule 2"]
    assert sides[1]["granules"] == ["granule 3"]


def test_coordinate_units_difference_is_marked_as_a_coordinate():
    fps = _pair()
    fps[0]["coords"]["lat"]["decode_attrs"] = {"units": "degrees_north"}
    fps[1]["coords"]["lat"]["decode_attrs"] = {"units": "degree_north"}
    for fp in fps:
        for entry in [*fp["data_vars"].values(), *fp["coords"].values()]:
            entry.setdefault("decode_attrs", {})
    r = check_cubability(fps)
    assert r.differences[0].evidence["role"] == "coordinate"


def test_other_kinds_carry_no_evidence():
    r = check_cubability(_pair(codecs=("Zstd",)))
    assert r.differences[0].evidence is None


# --- Finer kinds -------------------------------------------------------------


def test_chunk_changes_on_and_off_the_join_axis_are_separate_differences():
    """They need different things: a variable-chunk grid, or virtual shards."""
    fps = _pair()
    fps[1]["data_vars"]["temp"]["chunks"] = [5, 2, 10]
    r = check_cubability(fps)
    assert _kinds(r) == [
        DifferenceKind.CHUNK_SHAPE_DIFFERS,
        DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS,
    ]
    assert "lat" in r.differences[0].detail and "time" not in r.differences[0].detail
    assert "time" in r.differences[1].detail and "lat" not in r.differences[1].detail


def test_scale_and_missing_value_marker_changes_are_separate_differences():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {
        "scale_factor": "0.01",
        "missing_value": "-9999.0",
    }
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {
        "scale_factor": "0.1",
        "missing_value": "-1.0",
    }
    r = check_cubability(fps)
    assert _kinds(r) == [
        DifferenceKind.PACKING_DIFFERS,
        DifferenceKind.MISSING_VALUE_MARKER_DIFFERS,
    ]
    assert "missing_value" not in r.differences[0].detail
    assert "scale_factor" not in r.differences[1].detail
    assert all(d.silent for d in r.differences)


# --- "Joins cleanly": the number the headlines count -------------------------


def test_matching_granules_join_cleanly():
    assert check_cubability(_pair()).joins_cleanly is True


def test_a_build_option_still_joins_cleanly():
    fps = _pair()
    fps[0]["coords"]["time"]["decode_attrs"] = {"units": "minutes since 2020-01-01"}
    fps[1]["coords"]["time"]["decode_attrs"] = {"units": "minutes since 2020-01-02"}
    assert check_cubability(fps).joins_cleanly is True


def test_a_silent_difference_that_leaves_values_in_doubt_does_not_join_cleanly():
    """FEASIBLE says a combine will not raise, not that its result is right."""
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {"scale_factor": "0.01"}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {"scale_factor": "0.1"}
    r = check_cubability(fps)
    assert r.verdict is CubabilityVerdict.FEASIBLE
    assert r.joins_cleanly is False


def test_a_units_difference_awaiting_review_does_not_join_cleanly():
    fps = _pair()
    fps[0]["data_vars"]["temp"]["decode_attrs"] = {"units": "K"}
    fps[1]["data_vars"]["temp"]["decode_attrs"] = {"units": "degC"}
    assert check_cubability(fps).joins_cleanly is False


def test_incompatible_granules_do_not_join_cleanly():
    assert check_cubability(_pair(codecs=("Zstd",))).joins_cleanly is False


def test_a_feasible_result_recorded_before_tiers_existed_counts_as_before():
    from vzc.pipeline._cubability import CubabilityResult

    assert CubabilityResult(CubabilityVerdict.FEASIBLE).joins_cleanly is True


# ---------------------------------------------------------------------------
# extract_fingerprint (real xarray Datasets, no mocks)
# ---------------------------------------------------------------------------


def _dataset(n_time=3, t0=0):
    import numpy as np
    import xarray as xr

    time = np.arange(t0, t0 + n_time, dtype="int64")
    lat = np.linspace(-90, 90, 4, dtype="float32")
    temp = np.zeros((n_time, 4), dtype="float32")
    return xr.Dataset(
        {"temp": (("time", "lat"), temp)},
        coords={"time": ("time", time), "lat": ("lat", lat)},
    )


def test_extract_fingerprint_structure_and_json_round_trip():
    from vzc.pipeline._cubability import extract_fingerprint

    fp = extract_fingerprint(_dataset())
    assert fp["dims"] == {"time": 3, "lat": 4}
    temp = fp["data_vars"]["temp"]
    assert temp["dtype"] == "float32"
    assert temp["dims"] == ["time", "lat"]
    # No encoding and eager numpy backing: chunks fall back to the shape.
    assert temp["chunks"] == [3, 4]
    assert temp["fill_value"] is None
    assert temp["codecs"] == []

    time_coord = fp["coords"]["time"]
    assert time_coord["dtype"] == "int64"
    assert time_coord["shape"] == [3]
    assert time_coord["values_hash"]
    assert time_coord["min"] == 0
    assert time_coord["max"] == 2

    round_tripped = fingerprint_from_json(fingerprint_to_json(fp))
    assert round_tripped == fp


def test_extract_fingerprint_prefers_encoding_chunks():
    from vzc.pipeline._cubability import extract_fingerprint

    ds = _dataset()
    ds["temp"].encoding["chunks"] = (1, 4)
    fp = extract_fingerprint(ds)
    assert fp["data_vars"]["temp"]["chunks"] == [1, 4]


def test_extract_fingerprint_zarr_style_int_chunks():
    """ManifestArray-backed variables expose ``.chunks`` as a tuple of ints
    (the Zarr chunk shape), not dask's tuple-of-tuples; both must work."""
    import numpy as np
    import xarray as xr

    from vzc.pipeline._cubability import extract_fingerprint

    class _ZarrStyleArray:
        """Duck array whose .chunks is a flat tuple of ints, like ManifestArray."""

        shape = (3, 4)
        dtype = np.dtype("float32")
        ndim = 2
        chunks = (1, 4)
        size = 12

        def __array_function__(self, func, types, args, kwargs):
            raise NotImplementedError

        def __array_ufunc__(self, ufunc, method, *inputs, **kwargs):
            raise NotImplementedError

    var = xr.Variable(("time", "lat"), _ZarrStyleArray())
    ds = xr.Dataset({"temp": var})
    fp = extract_fingerprint(ds)
    assert fp["data_vars"]["temp"]["chunks"] == [1, 4]


def test_extract_fingerprint_dask_style_tuple_chunks():
    import numpy as np
    import xarray as xr

    from vzc.pipeline._cubability import extract_fingerprint

    class _DaskStyleArray:
        """Duck array whose .chunks is a tuple of per-dim block-size tuples."""

        shape = (4, 4)
        dtype = np.dtype("float32")
        ndim = 2
        chunks = ((2, 2), (4,))
        size = 16

        def __array_function__(self, func, types, args, kwargs):
            raise NotImplementedError

        def __array_ufunc__(self, ufunc, method, *inputs, **kwargs):
            raise NotImplementedError

    var = xr.Variable(("time", "lat"), _DaskStyleArray())
    ds = xr.Dataset({"temp": var})
    fp = extract_fingerprint(ds)
    assert fp["data_vars"]["temp"]["chunks"] == [2, 4]


def test_extract_fingerprint_preserves_falsy_fill_value():
    from vzc.pipeline._cubability import extract_fingerprint

    ds = _dataset()
    ds["temp"].encoding["_FillValue"] = 0.0
    fp = extract_fingerprint(ds)
    assert fp["data_vars"]["temp"]["fill_value"] == "0.0"

    ds2 = _dataset()
    ds2["temp"].encoding["fill_value"] = -9999
    fp2 = extract_fingerprint(ds2)
    assert fp2["data_vars"]["temp"]["fill_value"] == "-9999"


def test_extract_fingerprint_codecs_from_v2_and_v3_encoding_keys():
    from vzc.pipeline._cubability import extract_fingerprint

    class _Blosc:
        pass

    class _Shuffle:
        pass

    ds = _dataset()
    ds["temp"].encoding["compressor"] = _Blosc()
    ds["temp"].encoding["filters"] = [_Shuffle(), None]
    fp = extract_fingerprint(ds)
    assert fp["data_vars"]["temp"]["codecs"] == ["_Blosc", "_Shuffle"]

    ds2 = _dataset()
    ds2["temp"].encoding["codecs"] = ["zstd", _Blosc()]
    fp2 = extract_fingerprint(ds2)
    assert fp2["data_vars"]["temp"]["codecs"] == ["zstd", "_Blosc"]


def test_extract_fingerprint_datetime_coord_endpoints():
    import numpy as np
    import xarray as xr

    from vzc.pipeline._cubability import extract_fingerprint

    time = np.array(
        ["2026-01-01T00:00:00", "2026-01-02T00:00:00"], dtype="datetime64[ns]"
    )
    ds = xr.Dataset(
        {"temp": (("time",), np.zeros(2, dtype="float32"))},
        coords={"time": ("time", time)},
    )
    fp = extract_fingerprint(ds)
    time_coord = fp["coords"]["time"]
    assert time_coord["min"] == "2026-01-01T00:00:00"
    assert time_coord["max"] == "2026-01-02T00:00:00"


def test_extract_fingerprint_feeds_check_cubability_end_to_end():
    """Two granules differing only along time must come out FEASIBLE with
    time detected as the concat dim — the real production data path."""
    from vzc.pipeline._cubability import extract_fingerprint

    fp1 = fingerprint_from_json(
        fingerprint_to_json(extract_fingerprint(_dataset(t0=0)))
    )
    fp2 = fingerprint_from_json(
        fingerprint_to_json(extract_fingerprint(_dataset(t0=3)))
    )
    result = check_cubability([fp1, fp2])
    assert result.verdict is CubabilityVerdict.FEASIBLE
    assert result.concat_dim == "time"


def test_extract_fingerprint_incompatible_dtype_detected_end_to_end():
    import xarray as xr

    from vzc.pipeline._cubability import extract_fingerprint

    ds1 = _dataset(t0=0)
    ds2 = _dataset(t0=3)
    ds2["temp"] = ds2["temp"].astype("float64")
    fps = [extract_fingerprint(xr.Dataset(d)) for d in (ds1, ds2)]
    result = check_cubability(fps)
    assert result.verdict is CubabilityVerdict.INCOMPATIBLE
    assert "dtype" in result.reason

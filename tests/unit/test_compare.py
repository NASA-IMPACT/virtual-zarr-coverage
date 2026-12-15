"""Comparing a survey run with EarthDataVirtualizabilityScore's results table."""

from __future__ import annotations

from typing import Any

from vzc.compare import Label, compare_with_scores, render_comparison
from vzc.pipeline._cubability import (
    CubabilityResult,
    CubabilityVerdict,
    Difference,
    DifferenceKind,
    hardest_tier,
)


def _score(short_name: str = "PRODUCT", **columns: str) -> dict[str, str]:
    """One row of ``results/virtualizability.csv``; a clean grade A by default."""
    row = {
        "grade": "A",
        "short_name": short_name,
        "blocker": "no blocker",
        "parses": "yes",
        "xarray_opens": "yes",
        "chunk_shape_stable": "yes",
        "concat_ok": "yes",
        "dtype_stable": "yes",
        "codec_stable": "yes",
        "vars_shared": "yes",
        "cf_stable": "yes",
    }
    row.update(columns)
    return row


def _collection(concept_id: str = "C1-PROV", short_name: str = "PRODUCT") -> Any:
    return {"concept_id": concept_id, "short_name": short_name, "version": "1"}


def _verdict(concept_id: str = "C1-PROV", **phases: str) -> Any:
    row = {
        "concept_id": concept_id,
        "parse_verdict": "all_pass",
        "dataset_verdict": "all_pass",
        "datatree_verdict": "all_pass",
    }
    row.update(phases)
    return row


def _compared(*kinds: DifferenceKind) -> CubabilityResult:
    differences = [Difference(k, "var", k.value) for k in kinds]
    blocking = [d for d in differences if not d.silent]
    return CubabilityResult(
        CubabilityVerdict.INCOMPATIBLE if blocking else CubabilityVerdict.FEASIBLE,
        concat_dim="time",
        differences=differences,
        remedy_tier=hardest_tier(differences),
        kinds_checked=frozenset(DifferenceKind),
    )


def _one(score: dict[str, str], cube: CubabilityResult, **phases: str):
    rows = compare_with_scores(
        collections=[_collection()],
        verdicts=[_verdict(**phases)],
        cube_results={"C1-PROV": cube},
        scores=[score],
    )
    assert len(rows) == 1
    return rows[0]


def test_agree_when_neither_finds_a_difference():
    row = _one(_score(), _compared())
    assert row.label is Label.AGREE


def test_agree_when_both_find_the_codec_change():
    score = _score(grade="D", codec_stable="no", blocker="H5: codec chain differs")
    row = _one(score, _compared(DifferenceKind.CODECS_DIFFER))
    assert row.label is Label.AGREE


def test_disagree_when_only_the_scores_find_a_codec_change():
    score = _score(grade="D", codec_stable="no", blocker="H5: codec chain differs")
    row = _one(score, _compared())
    assert row.label is Label.DISAGREE
    assert "codec" in row.notes


def test_disagree_when_only_the_survey_finds_a_time_encoding_difference():
    row = _one(_score(), _compared(DifferenceKind.TIME_ENCODING_DIFFERS))
    assert row.label is Label.DISAGREE
    assert "TIME_ENCODING_DIFFERS" in row.notes


def test_each_cf_difference_kind_matches_an_unstable_cf_column():
    score = _score(grade="C", cf_stable="no", blocker="S1: time epochs differ")
    for kind in (
        DifferenceKind.TIME_ENCODING_DIFFERS,
        DifferenceKind.PACKING_DIFFERS,
        DifferenceKind.UNITS_DIFFER,
    ):
        assert _one(score, _compared(kind)).label is Label.AGREE


def test_disagree_when_the_scores_parse_and_the_survey_does_not():
    row = _one(
        _score(),
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        parse_verdict="all_fail",
        dataset_verdict="not_attempted",
    )
    assert row.label is Label.DISAGREE
    assert "parse" in row.notes


def test_agree_when_neither_can_parse():
    score = _score(
        grade="F",
        blocker="H0: parser refused",
        parses="no",
        xarray_opens="—",
        chunk_shape_stable="—",
        concat_ok="—",
        dtype_stable="—",
        codec_stable="—",
        vars_shared="—",
        cf_stable="—",
    )
    row = _one(
        score,
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        parse_verdict="all_fail",
        dataset_verdict="not_attempted",
    )
    assert row.label is Label.AGREE


def test_blind_spot_when_the_deciding_criterion_is_one_the_survey_lacks():
    score = _score(grade="B", blocker="G: two grids; P-sz: small chunks")
    row = _one(score, _compared())
    assert row.label is Label.BLIND_SPOT
    assert "not measured here: G, P-sz" in row.notes


def test_blind_spot_when_the_survey_never_compared_the_granules():
    """L2 products are excluded from cubability, so H3 cannot be checked."""
    score = _score(grade="D", concat_ok="no", blocker="H3: interior partial chunk")
    row = _one(score, CubabilityResult(CubabilityVerdict.EXCLUDED_BY_POLICY))
    assert row.label is Label.BLIND_SPOT
    assert "EXCLUDED_BY_POLICY" in row.notes


def test_partial_chunk_shape_stability_is_not_an_expectation_either_way():
    """`partial` covers both 'smaller variables differ' and 'unestablished'."""
    score = _score(grade="B", chunk_shape_stable="partial", blocker="H2: partial")
    assert _one(score, _compared()).label is Label.AGREE
    assert (
        _one(score, _compared(DifferenceKind.CHUNK_SHAPE_DIFFERS)).label is Label.AGREE
    )


def test_not_comparable_when_the_collection_is_not_in_the_survey():
    rows = compare_with_scores(
        collections=[],
        verdicts=[],
        cube_results={},
        scores=[_score("MISSING")],
    )
    assert [r.label for r in rows] == [Label.NOT_COMPARABLE]
    assert rows[0].short_name == "MISSING"


def test_not_comparable_when_the_survey_skipped_the_collection():
    row = _one(
        _score(),
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        parse_verdict="skipped",
        dataset_verdict="skipped",
    )
    assert row.label is Label.NOT_COMPARABLE


def test_every_version_of_a_short_name_in_the_survey_gets_a_row():
    rows = compare_with_scores(
        collections=[_collection("C1-PROV"), _collection("C2-PROV")],
        verdicts=[_verdict("C1-PROV"), _verdict("C2-PROV")],
        cube_results={"C1-PROV": _compared(), "C2-PROV": _compared()},
        scores=[_score()],
    )
    assert [r.concept_id for r in rows] == ["C1-PROV", "C2-PROV"]


def test_survey_only_findings_are_noted_without_changing_the_label():
    """The scores have no column for the stored fill value."""
    row = _one(_score(), _compared(DifferenceKind.FILL_VALUE_DIFFERS))
    assert row.label is Label.AGREE
    assert "FILL_VALUE_DIFFERS" in row.notes


def test_rendered_comparison_counts_labels_and_lists_rows():
    rows = compare_with_scores(
        collections=[_collection()],
        verdicts=[_verdict()],
        cube_results={"C1-PROV": _compared()},
        scores=[_score(), _score("MISSING")],
    )
    text = render_comparison(rows)
    assert "| AGREE | 1 |" in text
    assert "| NOT_COMPARABLE | 1 |" in text
    assert "| DISAGREE | 0 |" in text
    assert "| PRODUCT | C1-PROV | A |" in text


def _fingerprint(time_start: int, time_size: int, lat_size: int = 5) -> Any:
    """A granule covering `time_size` steps from `time_start`."""
    return {
        "dims": {"time": time_size, "lat": lat_size},
        "data_vars": {
            "temp": {
                "dtype": "float32",
                "dims": ["time", "lat"],
                "chunks": [1, 1],
                "fill_value": None,
                "codecs": ["Zlib"],
            }
        },
        "coords": {
            "time": {
                "dtype": "int64",
                "dims": ["time"],
                "shape": [time_size],
                "values_hash": f"t{time_start}",
                "min": time_start,
                "max": time_start + time_size - 1,
            }
        },
    }


def test_blind_spot_when_a_clean_row_meets_a_survey_that_compared_no_granules():
    """Parse and open agree, but none of the cross-granule columns was checked."""
    row = _one(_score(), CubabilityResult(CubabilityVerdict.EXCLUDED_BY_POLICY))
    assert row.label is Label.BLIND_SPOT
    assert "EXCLUDED_BY_POLICY" in row.notes


def test_a_check_the_survey_could_not_run_is_not_a_disagreement():
    """No concat dim was found, so the survey never looked for partial chunks."""
    from vzc.pipeline._cubability import check_cubability

    cube = check_cubability([_fingerprint(0, 8, 5), _fingerprint(8, 10, 6)])
    assert cube.concat_dim is None
    score = _score(grade="D", concat_ok="no", blocker="H3: interior partial chunk")
    row = _one(score, cube)
    assert row.label is Label.BLIND_SPOT
    assert "H3" in row.notes


def test_attributes_the_fingerprints_lack_are_not_a_disagreement():
    from vzc.pipeline._cubability import check_cubability

    cube = check_cubability([_fingerprint(0, 10), _fingerprint(10, 10)])
    assert cube.verdict is CubabilityVerdict.FEASIBLE
    score = _score(grade="C", cf_stable="no", blocker="S1: time epochs differ")
    row = _one(score, cube)
    assert row.label is Label.BLIND_SPOT
    assert "S1" in row.notes


def test_extents_differing_on_two_axes_match_the_scores_concat_column():
    """The scores file 'granules differ in extent on two axes' under concat_ok."""
    score = _score(grade="D", concat_ok="no", blocker="H3: extents differ")
    assert _one(score, _compared(DifferenceKind.DIM_SIZE_DIFFERS)).label is Label.AGREE


def test_no_time_dimension_matches_granules_that_need_a_new_dimension():
    score = _score(grade="B", time_dim="no", blocker="T: no time dimension")
    row = _one(score, _compared(DifferenceKind.NEEDS_NEW_DIMENSION))
    assert row.label is Label.AGREE


def test_disagree_when_the_scores_see_a_time_dimension_and_the_survey_does_not():
    score = _score(time_dim="yes")
    row = _one(score, _compared(DifferenceKind.NEEDS_NEW_DIMENSION))
    assert row.label is Label.DISAGREE
    assert "time dimension (T)" in row.notes


def test_a_scores_table_without_a_time_dim_column_still_compares():
    assert _one(_score(), _compared()).label is Label.AGREE


def test_a_collection_excluded_by_level_is_compared_on_what_was_measured():
    """SWOT: L2, so excluded from the cube rate, but its granules were compared."""
    cube = _compared(DifferenceKind.CHUNK_SHAPE_DIFFERS)
    cube.verdict = CubabilityVerdict.EXCLUDED_BY_POLICY
    score = _score(grade="D", chunk_shape_stable="no", blocker="H2: chunk shape")
    assert _one(score, cube).label is Label.AGREE


def test_a_chunk_length_change_along_the_join_axis_matches_the_chunk_shape_column():
    score = _score(grade="D", chunk_shape_stable="no", blocker="H2: chunk shape")
    row = _one(score, _compared(DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS))
    assert row.label is Label.AGREE


def test_a_missing_value_marker_change_matches_the_cf_column():
    score = _score(grade="C", cf_stable="no", blocker="S1: fill values differ")
    row = _one(score, _compared(DifferenceKind.MISSING_VALUE_MARKER_DIFFERS))
    assert row.label is Label.AGREE

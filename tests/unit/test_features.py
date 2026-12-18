"""What each collection needs before its granules read as one collection."""

from __future__ import annotations

from typing import Any

import pytest

from vzc.core.taxonomy import Bucket
from vzc.features import (
    FeatureGroup,
    FeatureStatus,
    Readiness,
    count_features,
    readiness,
    required_features,
)
from vzc.pipeline._cubability import (
    CubabilityResult,
    CubabilityVerdict,
    Difference,
    DifferenceKind,
    hardest_tier,
)


def _verdict(**phases: str) -> Any:
    row = {
        "concept_id": "C1",
        "format_family": "NetCDF4",
        "skip_reason": None,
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


def _features(cube=None, failures=(), override=False, **phases):
    return required_features(
        _verdict(**phases),
        cube if cube is not None else _compared(),
        failures=failures,
        override_applied=override,
    )


def _keys(features) -> list[str]:
    return [f.key for f in features]


# --- one collection ----------------------------------------------------------


def test_a_collection_with_nothing_to_fix_needs_no_feature():
    features = _features()
    assert features == []
    assert readiness(features) is Readiness.READY_AS_IS


@pytest.mark.parametrize("kind", list(DifferenceKind))
def test_every_kind_of_difference_is_a_feature_of_its_own(kind):
    (feature,) = _features(_compared(kind))
    assert feature.key == f"difference:{kind.value}"
    assert feature.label
    assert feature.group in (FeatureGroup.JOIN, FeatureGroup.VALUES)


def test_feature_labels_are_all_different():
    labels = [_features(_compared(kind))[0].label for kind in DifferenceKind]
    assert len(set(labels)) == len(labels)


def test_a_feature_status_follows_the_tier_of_its_difference():
    def status(kind):
        return _features(_compared(kind))[0].status

    assert status(DifferenceKind.TIME_ENCODING_DIFFERS) is FeatureStatus.RELEASED
    assert status(DifferenceKind.UNITS_DIFFER) is FeatureStatus.NEEDS_REVIEW
    assert status(DifferenceKind.CODECS_DIFFER) is FeatureStatus.PROTOTYPE
    assert status(DifferenceKind.COORD_VALUES_DIFFER) is FeatureStatus.NONE_KNOWN


def test_a_difference_on_many_variables_is_one_feature():
    cube = _compared(DifferenceKind.CODECS_DIFFER, DifferenceKind.CODECS_DIFFER)
    assert _keys(_features(cube)) == ["difference:CODECS_DIFFER"]


def test_a_missing_parser_is_a_feature_named_for_the_format():
    (feature,) = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("parse", Bucket.NO_PARSER)],
        format_family="HDF4",
        parse_verdict="all_fail",
        dataset_verdict="not_attempted",
        datatree_verdict="not_attempted",
    )
    assert feature.key == "parse:NO_PARSER:HDF4"
    assert "HDF4" in feature.label
    assert feature.group is FeatureGroup.READ
    assert feature.status is FeatureStatus.MISSING


def test_the_same_failure_in_two_phases_is_two_features():
    features = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("parse", Bucket.DECODE_ERROR), ("dataset", Bucket.DECODE_ERROR)],
        parse_verdict="partial_pass",
        dataset_verdict="partial_pass",
        datatree_verdict="partial_pass",
    )
    assert _keys(features) == [
        "parse:DECODE_ERROR:NetCDF4",
        "dataset:DECODE_ERROR:NetCDF4",
    ]
    assert [f.group for f in features] == [FeatureGroup.READ, FeatureGroup.OPEN]


def test_a_failure_of_the_run_not_the_data_is_not_assessed():
    (feature,) = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("parse", Bucket.TIMEOUT)],
        parse_verdict="all_fail",
        dataset_verdict="not_attempted",
        datatree_verdict="not_attempted",
    )
    assert feature.status is FeatureStatus.NOT_ASSESSED
    assert feature.group is FeatureGroup.ASSESS
    assert readiness([feature]) is Readiness.NOT_ASSESSED


def test_a_hierarchical_file_that_opens_as_a_datatree_is_released_but_unjoined():
    features = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("dataset", Bucket.CONFLICTING_DIM_SIZES)],
        dataset_verdict="all_fail",
        datatree_verdict="all_pass",
    )
    assert _keys(features) == ["open:datatree", "assess:join-hierarchical"]
    assert features[0].status is FeatureStatus.RELEASED
    assert features[1].status is FeatureStatus.NOT_ASSESSED


def test_conflicting_dimensions_with_no_datatree_either_is_missing():
    (feature,) = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("dataset", Bucket.CONFLICTING_DIM_SIZES)],
        dataset_verdict="all_fail",
        datatree_verdict="all_fail",
    )
    assert feature.key == "dataset:CONFLICTING_DIM_SIZES:NetCDF4"
    assert feature.status is FeatureStatus.READER_GAP


def test_an_override_is_a_released_feature():
    (feature,) = _features(override=True)
    assert feature.key == "build:override"
    assert feature.status is FeatureStatus.RELEASED
    assert readiness([feature]) is Readiness.READY_WITH_SETTINGS


def test_one_granule_is_not_enough_to_assess_joining():
    cube = CubabilityResult(
        CubabilityVerdict.INCONCLUSIVE, reason="fewer than 2 fingerprints"
    )
    (feature,) = _features(cube)
    assert feature.key == "assess:join-one-granule"
    assert feature.status is FeatureStatus.NOT_ASSESSED


def test_an_ambiguous_join_axis_is_not_assessed():
    cube = CubabilityResult(
        CubabilityVerdict.INCONCLUSIVE,
        reason="ambiguous concat dim: ['lat', 'time']",
        kinds_checked=frozenset({DifferenceKind.CODECS_DIFFER}),
    )
    (feature,) = _features(cube)
    assert feature.key == "assess:join-ambiguous-axis"


def test_a_collection_excluded_by_level_is_described_by_what_its_granules_showed():
    cube = _compared(DifferenceKind.NEEDS_NEW_DIMENSION)
    cube.verdict = CubabilityVerdict.EXCLUDED_BY_POLICY
    assert _keys(_features(cube)) == ["difference:NEEDS_NEW_DIMENSION"]


def test_a_collection_that_was_never_attempted_is_not_assessed():
    (feature,) = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        parse_verdict="not_attempted",
        dataset_verdict="not_attempted",
        datatree_verdict="not_attempted",
    )
    assert feature.key == "assess:not-attempted"


def test_a_skipped_collection_has_no_features_to_report():
    assert (
        required_features(
            _verdict(skip_reason="non_array_format"),
            CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        )
        is None
    )


def test_features_come_in_pipeline_order():
    features = _features(
        _compared(DifferenceKind.UNITS_DIFFER, DifferenceKind.CODECS_DIFFER),
        override=True,
    )
    assert [f.group for f in features] == [
        FeatureGroup.READ,
        FeatureGroup.JOIN,
        FeatureGroup.VALUES,
    ]


# --- readiness ---------------------------------------------------------------


def _with(*kinds: DifferenceKind):
    return _features(_compared(*kinds))


def test_readiness_is_set_by_the_hardest_feature():
    assert readiness(_with(DifferenceKind.TIME_ENCODING_DIFFERS)) is (
        Readiness.READY_WITH_SETTINGS
    )
    assert readiness(_with(DifferenceKind.UNITS_DIFFER)) is Readiness.NEEDS_REVIEW
    assert readiness(
        _with(DifferenceKind.UNITS_DIFFER, DifferenceKind.CODECS_DIFFER)
    ) is (Readiness.BLOCKED)


def test_an_unassessed_part_outranks_everything_but_a_known_blocker():
    one_granule = CubabilityResult(
        CubabilityVerdict.INCONCLUSIVE, reason="fewer than 2 fingerprints"
    )
    assert readiness(_features(one_granule, override=True)) is Readiness.NOT_ASSESSED
    blocked = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("parse", Bucket.COMPOUND_DTYPE), ("parse", Bucket.TIMEOUT)],
        parse_verdict="all_fail",
    )
    assert readiness(blocked) is Readiness.BLOCKED


# --- across collections ------------------------------------------------------


def test_counts_say_how_many_need_a_feature_and_for_how_many_it_is_the_last_one():
    by_collection = {
        "C_OK": _with(),
        "C_CODEC": _with(DifferenceKind.CODECS_DIFFER),
        "C_CODEC_TIME": _with(
            DifferenceKind.CODECS_DIFFER, DifferenceKind.TIME_ENCODING_DIFFERS
        ),
        "C_CODEC_CHUNK": _with(
            DifferenceKind.CODECS_DIFFER, DifferenceKind.CHUNK_SHAPE_DIFFERS
        ),
    }
    counts = {c.feature.key: c for c in count_features(by_collection)}

    codec = counts["difference:CODECS_DIFFER"]
    assert codec.needed_by == ["C_CODEC", "C_CODEC_TIME", "C_CODEC_CHUNK"]
    # A released feature beside it does not stand in the way; a prototype does.
    assert codec.only_one_missing == ["C_CODEC", "C_CODEC_TIME"]
    assert counts["difference:CHUNK_SHAPE_DIFFERS"].only_one_missing == []


def test_a_released_feature_is_never_the_one_thing_missing():
    counts = count_features({"C1": _with(DifferenceKind.TIME_ENCODING_DIFFERS)})
    assert counts[0].needed_by == ["C1"]
    assert counts[0].only_one_missing == []


def test_an_unassessed_collection_is_not_counted_as_one_feature_from_ready():
    features = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("parse", Bucket.COMPOUND_DTYPE), ("parse", Bucket.TIMEOUT)],
        parse_verdict="all_fail",
    )
    counts = {c.feature.key: c for c in count_features({"C1": features})}
    assert counts["parse:COMPOUND_DTYPE:NetCDF4"].only_one_missing == []


def test_counts_are_ordered_by_group_then_by_how_many_need_them():
    by_collection = {
        "A": _with(DifferenceKind.UNITS_DIFFER, DifferenceKind.CODECS_DIFFER),
        "B": _with(DifferenceKind.CODECS_DIFFER, DifferenceKind.CHUNK_SHAPE_DIFFERS),
    }
    keys = [c.feature.key for c in count_features(by_collection)]
    assert keys == [
        "difference:CODECS_DIFFER",
        "difference:CHUNK_SHAPE_DIFFERS",
        "difference:UNITS_DIFFER",
    ]


def test_a_granule_that_opened_without_a_fingerprint_is_its_own_outcome():
    """Not the same as a small sample: the survey failed to look."""
    cube = CubabilityResult(
        CubabilityVerdict.INCONCLUSIVE, reason="fewer than 2 fingerprints"
    )
    (feature,) = required_features(_verdict(), cube, fingerprint_missing=True)
    assert feature.key == "assess:join-no-fingerprint"
    assert feature.status is FeatureStatus.NOT_ASSESSED
    assert "fingerprint" in feature.label


def test_a_missing_fingerprint_is_reported_even_when_others_were_compared():
    features = required_features(
        _verdict(), _compared(DifferenceKind.CODECS_DIFFER), fingerprint_missing=True
    )
    assert _keys(features) == [
        "difference:CODECS_DIFFER",
        "assess:join-no-fingerprint",
    ]


# --- A parser that exists but needs work -------------------------------------


def _hdf4_failure(bucket: Bucket, phase: str = "parse"):
    (feature,) = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[(phase, bucket)],
        format_family="HDF4",
        parse_verdict="all_fail" if phase == "parse" else "all_pass",
        dataset_verdict="not_attempted" if phase == "parse" else "all_fail",
        datatree_verdict="not_attempted" if phase == "parse" else "all_fail",
    )
    return feature


def test_no_parser_at_all_is_missing_but_a_failing_parser_is_a_reader_gap():
    """The two call for different work: write a parser, or extend one."""
    assert _hdf4_failure(Bucket.NO_PARSER).status is FeatureStatus.MISSING
    assert _hdf4_failure(Bucket.MISSING_DATA_REFERENCES).status is (
        FeatureStatus.READER_GAP
    )


@pytest.mark.parametrize(
    "bucket",
    [
        Bucket.MISSING_DATA_REFERENCES,
        Bucket.DIMENSION_NAMES_MISMATCH,
        Bucket.NON_UTF8_TEXT,
        Bucket.NON_NUMERIC_ATTRIBUTE,
        Bucket.PARSER_ASSERTION,
        Bucket.EMPTY_DATASET,
    ],
)
def test_each_way_the_hdf4_parser_falls_short_is_a_feature_of_its_own(bucket):
    feature = _hdf4_failure(bucket)
    assert feature.key == f"parse:{bucket.value}:HDF4"
    assert feature.label.startswith("HDF4 reader: ")
    assert feature.status is FeatureStatus.READER_GAP


def test_reader_gaps_are_kept_apart_by_format():
    """The same shortfall in two parsers is two pieces of work."""
    hdf4 = _hdf4_failure(Bucket.NON_UTF8_TEXT)
    (hdf5,) = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("parse", Bucket.NON_UTF8_TEXT)],
        format_family="HDF5",
        parse_verdict="all_fail",
        dataset_verdict="not_attempted",
        datatree_verdict="not_attempted",
    )
    assert hdf4.key != hdf5.key
    assert hdf5.label.startswith("HDF5 reader: ")


def test_reader_gap_labels_are_all_different():
    from vzc.features import _READER_GAPS

    labels = [_hdf4_failure(bucket).label for bucket in _READER_GAPS]
    assert len(set(labels)) == len(labels)


def test_a_reader_gap_blocks_and_can_be_the_one_thing_missing():
    feature = _hdf4_failure(Bucket.NON_NUMERIC_ATTRIBUTE)
    assert readiness([feature]) is Readiness.BLOCKED
    (count,) = count_features({"C1": [feature]})
    assert count.only_one_missing == ["C1"]


def test_an_ambiguous_join_axis_is_not_assessed_even_with_other_findings():
    """Daymet: two sampled granules from different regions and variables. A
    silent difference was found, but the granules were never lined up."""
    cube = CubabilityResult(
        CubabilityVerdict.INCONCLUSIVE,
        reason="ambiguous concat dim: ['x', 'y']",
        differences=[
            Difference(DifferenceKind.VARIABLES_DIFFER, "(variable set)", "x")
        ],
        remedy_tier=hardest_tier(
            [Difference(DifferenceKind.VARIABLES_DIFFER, "(variable set)", "x")]
        ),
        kinds_checked=frozenset({DifferenceKind.VARIABLES_DIFFER}),
    )
    features = _features(cube)
    assert _keys(features) == [
        "difference:VARIABLES_DIFFER",
        "assess:join-ambiguous-axis",
    ]
    assert readiness(features) is Readiness.NOT_ASSESSED


def test_an_archived_granule_is_not_assessed_and_says_why():
    (feature,) = _features(
        CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
        failures=[("parse", Bucket.ARCHIVED)],
        parse_verdict="all_fail",
        dataset_verdict="not_attempted",
        datatree_verdict="not_attempted",
    )
    assert feature.status is FeatureStatus.NOT_ASSESSED
    assert "archive tier" in feature.label

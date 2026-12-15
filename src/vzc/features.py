"""What each collection needs before its granules read as one collection.

The survey's phases answer "how far did this granule get". A reader of the
results asks something else: what would it take to present this collection as
one coherent virtual store, and which missing capability holds back the most
collections? This module restates the per-phase outcomes as **features**.

A feature is one capability of the tooling, fine enough to act on: a parser
for HDF4 files, a codec chain that changes between granules, a units string
that changes. Each has a status saying where that capability stands today.
A collection is described by the set of features it requires, and
:func:`count_features` turns those sets into the headline table: how many
collections need each feature, and for how many it is the only thing missing.

Features are deliberately fine-grained. Every one belongs to a
:class:`FeatureGroup`, so they can be added up; they cannot be split apart
after the fact.

Everything here is pure: it takes verdicts and results already computed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from vzc.core.taxonomy import Bucket
from vzc.pipeline._cubability import CubabilityResult, DifferenceKind, RemedyTier


class FeatureStatus(StrEnum):
    """Where the capability a feature names stands today."""

    RELEASED = "RELEASED"  # released tools do it, by default or as a build choice
    NEEDS_REVIEW = "NEEDS_REVIEW"  # a person who knows the product has to decide
    PROTOTYPE = "PROTOTYPE"  # done only with unreleased codecs or store features
    MISSING = "MISSING"  # no parser exists for the format
    READER_GAP = "READER_GAP"  # a parser exists and needs a feature or a fix
    NONE_KNOWN = "NONE_KNOWN"  # no way to do it without rewriting the data
    NOT_ASSESSED = "NOT_ASSESSED"  # the survey could not look


class FeatureGroup(StrEnum):
    """The stage of building a virtual store a feature belongs to.

    Declared in pipeline order; listings follow it.
    """

    READ = "Reading a granule"
    OPEN = "Opening it in xarray"
    JOIN = "Joining granules into one array"
    VALUES = "Keeping values right"
    ASSESS = "Not assessed"


class Readiness(StrEnum):
    """Where a collection stands, given everything it requires."""

    READY_AS_IS = "READY_AS_IS"
    READY_WITH_SETTINGS = "READY_WITH_SETTINGS"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    NOT_ASSESSED = "NOT_ASSESSED"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class Feature:
    key: str
    group: FeatureGroup
    label: str
    status: FeatureStatus


@dataclass
class FeatureCount:
    """One row of the headline table.

    `only_one_missing` lists the collections for which this feature is the
    single thing not yet released: build it and they are ready.
    """

    feature: Feature
    needed_by: list[str] = field(default_factory=list)
    only_one_missing: list[str] = field(default_factory=list)


_STATUS_OF_TIER = {
    RemedyTier.BUILD_OPTION: FeatureStatus.RELEASED,
    RemedyTier.NEEDS_REVIEW: FeatureStatus.NEEDS_REVIEW,
    RemedyTier.PROTOTYPE: FeatureStatus.PROTOTYPE,
    RemedyTier.NO_KNOWN_ROUTE: FeatureStatus.NONE_KNOWN,
}

# kind -> (group, label). The status comes from the kind's remedy tier, so
# there is one place that says how hard each difference is.
_DIFFERENCE_FEATURES: dict[DifferenceKind, tuple[FeatureGroup, str]] = {
    DifferenceKind.VARIABLES_DIFFER: (
        FeatureGroup.JOIN,
        "A variable present in only some granules",
    ),
    DifferenceKind.DTYPE_DIFFERS: (
        FeatureGroup.JOIN,
        "A data type that changes between granules",
    ),
    DifferenceKind.DIMS_DIFFER: (
        FeatureGroup.JOIN,
        "A variable laid out on different dimensions in different granules",
    ),
    DifferenceKind.CODECS_DIFFER: (
        FeatureGroup.JOIN,
        "A codec chain that changes between granules",
    ),
    DifferenceKind.CODEC_PARAMETERS_DIFFER: (
        FeatureGroup.JOIN,
        "Codec parameters that change between granules",
    ),
    DifferenceKind.NEEDS_NEW_DIMENSION: (
        FeatureGroup.JOIN,
        "Granules with no axis to join along (a new dimension)",
    ),
    DifferenceKind.DIM_SIZE_DIFFERS: (
        FeatureGroup.JOIN,
        "Granules of different extent off the join axis",
    ),
    DifferenceKind.COORD_VALUES_DIFFER: (
        FeatureGroup.JOIN,
        "Granules on different coordinates off the join axis",
    ),
    DifferenceKind.CHUNK_SHAPE_DIFFERS: (
        FeatureGroup.JOIN,
        "A chunk shape that changes off the join axis",
    ),
    DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS: (
        FeatureGroup.JOIN,
        "A chunk length that changes along the join axis",
    ),
    DifferenceKind.INTERIOR_PARTIAL_CHUNK: (
        FeatureGroup.JOIN,
        "Granule lengths that are not a whole number of chunks",
    ),
    DifferenceKind.COINCIDENT_GRANULES: (
        FeatureGroup.JOIN,
        "More than one granule for the same slot",
    ),
    DifferenceKind.CONCAT_COORD_OVERLAPS: (
        FeatureGroup.JOIN,
        "Granules that overlap along the join axis",
    ),
    DifferenceKind.TIME_ENCODING_DIFFERS: (
        FeatureGroup.VALUES,
        "Time units or calendar set per granule",
    ),
    DifferenceKind.UNITS_DIFFER: (
        FeatureGroup.VALUES,
        "A units string that changes between granules",
    ),
    DifferenceKind.PACKING_DIFFERS: (
        FeatureGroup.VALUES,
        "A scale factor or offset that changes between granules",
    ),
    DifferenceKind.MISSING_VALUE_MARKER_DIFFERS: (
        FeatureGroup.VALUES,
        "A missing-value marker that changes between granules",
    ),
    DifferenceKind.FILL_VALUE_DIFFERS: (
        FeatureGroup.VALUES,
        "A stored fill value that changes, with every chunk written",
    ),
    DifferenceKind.UNWRITTEN_CHUNK_FILL_DIFFERS: (
        FeatureGroup.VALUES,
        "A stored fill value that changes, with unwritten chunks",
    ),
}

# What a reader failure means as a capability the format's parser lacks,
# phrased to follow "<format> reader: ". A parser that exists and fails is a
# different piece of work from a parser that does not exist, and the same
# shortfall in two parsers is two pieces of work, so every gap is kept apart
# by format family.
_READER_GAPS: dict[Bucket, str] = {
    Bucket.CANT_OPEN_FILE: "files it cannot open as that format",
    Bucket.GROUP_STRUCTURE: "groups that do not align with their parents",
    Bucket.DECODE_ERROR: "an encoding it cannot decode",
    Bucket.VARIABLE_CHUNKS: "variable-length chunks inside one file",
    Bucket.UNSUPPORTED_CODEC: "a codec it does not implement",
    Bucket.UNSUPPORTED_FILTER: "an HDF5 filter it does not implement",
    Bucket.SHARDING_UNSUPPORTED: "sharded Zarr sources",
    Bucket.NON_STANDARD_HDF5: "an HDF5 feature outside the common format",
    Bucket.COMPOUND_DTYPE: "compound (struct) data types",
    Bucket.STRING_DTYPE: "variable-length string data",
    Bucket.AMBIGUOUS_ARRAY_TRUTH: "a bug (an array used as true or false)",
    Bucket.CONFLICTING_DIM_SIZES: "groups whose dimensions conflict",
    Bucket.UNDEFINED_FILL_VALUE: "variables whose fill value is undefined",
    Bucket.EMPTY_DATASET: "a file it opens but finds no variables in",
    Bucket.NON_UTF8_TEXT: "names or attributes that are not UTF-8 text",
    Bucket.DIMENSION_NAMES_MISMATCH: (
        "dimension names that do not match an array's rank"
    ),
    Bucket.MISSING_DATA_REFERENCES: (
        "a layout without the data-block references it expects"
    ),
    Bucket.NON_NUMERIC_ATTRIBUTE: "a text attribute where it expects a number",
    Bucket.PARSER_ASSERTION: "a structure it asserts cannot occur",
    Bucket.OTHER: "a failure not yet classified",
}

# Failures of the run, not of the data: nothing is learned about the collection.
_NOT_ASSESSED_LABELS: dict[Bucket, str] = {
    Bucket.TIMEOUT: "Not assessed: the attempt timed out",
    Bucket.FORBIDDEN: "Not assessed: access was refused",
    Bucket.NETWORK_ERROR: "Not assessed: the network failed",
    Bucket.SAMPLE_INVALID: "Not assessed: the sampled granule had no usable link",
    Bucket.AUTH_UNAVAILABLE: "Not assessed: no credentials for the provider",
    Bucket.NOT_PREFETCHED: "Not assessed: the granule was not in the cache",
    Bucket.ARCHIVED: (
        "Not assessed: the granule is in an S3 archive tier and has to be "
        "restored before it can be read"
    ),
}

_PHASE_GROUP = {"parse": FeatureGroup.READ, "dataset": FeatureGroup.OPEN}


def _failure_feature(phase: str, bucket: Bucket, family: str) -> Feature | None:
    if bucket in _NOT_ASSESSED_LABELS:
        return Feature(
            f"assess:{bucket.value}",
            FeatureGroup.ASSESS,
            _NOT_ASSESSED_LABELS[bucket],
            FeatureStatus.NOT_ASSESSED,
        )
    group = _PHASE_GROUP.get(phase, FeatureGroup.OPEN)
    if bucket is Bucket.NO_PARSER:
        return Feature(
            f"{phase}:{bucket.value}:{family}",
            group,
            f"A parser for {family} files",
            FeatureStatus.MISSING,
        )
    gap = _READER_GAPS.get(bucket)
    if gap is None:
        return None
    return Feature(
        f"{phase}:{bucket.value}:{family}",
        group,
        f"{family} reader: {gap}",
        FeatureStatus.READER_GAP,
    )


def required_features(
    verdict: Mapping[str, Any],
    cube: CubabilityResult,
    *,
    failures: Iterable[tuple[str, Bucket]] = (),
    override_applied: bool = False,
    fingerprint_missing: bool = False,
) -> list[Feature] | None:
    """The features one collection requires, in pipeline order.

    `verdict` is the collection's row of per-phase verdicts, `cube` its
    cubability result, `failures` the distinct ``(phase, bucket)`` pairs among
    its failed granule attempts (phase is ``"parse"`` or ``"dataset"``), and
    `override_applied` whether a per-collection override was used.
    `fingerprint_missing` says a granule opened as a Dataset but yielded no
    fingerprint, so it dropped out of the comparison without a failure row.

    Returns ``None`` for a collection skipped before sampling (not array
    data): features do not apply to it. An empty list means the collection
    needs nothing.
    """
    if verdict.get("skip_reason"):
        return None

    family = str(verdict.get("format_family") or "unknown-format")
    features: dict[str, Feature] = {}

    def add(feature: Feature | None) -> None:
        if feature is not None:
            features.setdefault(feature.key, feature)

    failures = list(dict.fromkeys(failures))
    dataset_ok = verdict.get("dataset_verdict") == "all_pass"
    opens_as_tree = not dataset_ok and verdict.get("datatree_verdict") == "all_pass"

    if verdict.get("parse_verdict") == "not_attempted" and not failures:
        add(
            Feature(
                "assess:not-attempted",
                FeatureGroup.ASSESS,
                "Not assessed: no granule was attempted",
                FeatureStatus.NOT_ASSESSED,
            )
        )

    if override_applied:
        add(
            Feature(
                "build:override",
                FeatureGroup.READ,
                "A per-collection reader setting (a variable dropped, a group chosen)",
                FeatureStatus.RELEASED,
            )
        )

    for phase, bucket in failures:
        if opens_as_tree and phase == "dataset":
            continue  # the DataTree route below is how these open
        add(_failure_feature(phase, bucket, family))

    if opens_as_tree:
        add(
            Feature(
                "open:datatree",
                FeatureGroup.OPEN,
                "Opening as a DataTree, not one flat Dataset",
                FeatureStatus.RELEASED,
            )
        )
        add(
            Feature(
                "assess:join-hierarchical",
                FeatureGroup.ASSESS,
                "Not assessed: joining granules of hierarchical files",
                FeatureStatus.NOT_ASSESSED,
            )
        )

    for difference in cube.differences:
        group, label = _DIFFERENCE_FEATURES[difference.kind]
        add(
            Feature(
                f"difference:{difference.kind.value}",
                group,
                label,
                _STATUS_OF_TIER[difference.tier],
            )
        )

    if fingerprint_missing:
        add(
            Feature(
                "assess:join-no-fingerprint",
                FeatureGroup.ASSESS,
                "Not assessed: a granule opened but its fingerprint could not "
                "be taken, so it was left out of the comparison",
                FeatureStatus.NOT_ASSESSED,
            )
        )
    elif (
        dataset_ok
        and cube.kinds_checked
        and DifferenceKind.DIM_SIZE_DIFFERS not in cube.kinds_checked
    ):
        # The granules were compared, but more than one dimension varied, so
        # no join axis was chosen and the checks that need one did not run.
        # This holds whatever else was found: a sample that mixes regions or
        # product variants is not evidence about any one of them.
        add(
            Feature(
                "assess:join-ambiguous-axis",
                FeatureGroup.ASSESS,
                "Not assessed: more than one dimension varies between the "
                "sampled granules, so they were not lined up",
                FeatureStatus.NOT_ASSESSED,
            )
        )
    elif dataset_ok and cube.remedy_tier is None and not cube.differences:
        add(
            Feature(
                "assess:join-one-granule",
                FeatureGroup.ASSESS,
                "Not assessed: fewer than two granules to compare",
                FeatureStatus.NOT_ASSESSED,
            )
        )

    order = list(FeatureGroup)
    return sorted(features.values(), key=lambda f: order.index(f.group))


_BLOCKING = (
    FeatureStatus.PROTOTYPE,
    FeatureStatus.MISSING,
    FeatureStatus.READER_GAP,
    FeatureStatus.NONE_KNOWN,
)


def readiness(features: Iterable[Feature]) -> Readiness:
    """Where a collection stands, set by the hardest feature it requires.

    A known blocker outranks an unassessed part, which outranks a review
    item: a collection is not called ready, or one decision from ready, while
    part of it has not been looked at.
    """
    statuses = {f.status for f in features}
    if statuses & set(_BLOCKING):
        return Readiness.BLOCKED
    if FeatureStatus.NOT_ASSESSED in statuses:
        return Readiness.NOT_ASSESSED
    if FeatureStatus.NEEDS_REVIEW in statuses:
        return Readiness.NEEDS_REVIEW
    if statuses:
        return Readiness.READY_WITH_SETTINGS
    return Readiness.READY_AS_IS


def count_features(
    features_by_collection: Mapping[str, Iterable[Feature]],
) -> list[FeatureCount]:
    """The headline table: per feature, who needs it and whom it would unlock.

    A collection is "one feature from ready" when exactly one of its features
    is not released and nothing about it went unassessed. Rows are ordered by
    group, then by how many collections need the feature.
    """
    counts: dict[str, FeatureCount] = {}
    for cid, features in features_by_collection.items():
        features = list(features)
        outstanding = [f for f in features if f.status is not FeatureStatus.RELEASED]
        for feature in features:
            count = counts.setdefault(feature.key, FeatureCount(feature))
            count.needed_by.append(cid)
            if (
                outstanding == [feature]
                and feature.status is not FeatureStatus.NOT_ASSESSED
            ):
                count.only_one_missing.append(cid)
    order = list(FeatureGroup)
    return sorted(
        counts.values(),
        key=lambda c: (order.index(c.feature.group), -len(c.needed_by)),
    )

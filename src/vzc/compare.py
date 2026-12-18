"""Compare a survey run with EarthDataVirtualizabilityScore's results table.

`EarthDataVirtualizabilityScore <https://github.com/alex-s-gardner/EarthDataVirtualizabilityScore>`_
grades a fixed list of collections on byte-level criteria and publishes one row
per collection in ``results/virtualizability.csv``. Surveying the same
collections here (``vzc discover --short-names``) gives two independent
readings of the same archives, and this module lines them up criterion by
criterion.

Each collection gets one label:

- ``AGREE``: every criterion the scores have a reading for was measured here
  too and came out the same.
- ``DISAGREE``: at least one criterion both sides measured came out
  differently. The cause is a bug on one side, a different VirtualiZarr
  version, or a different sample of granules; the notes say which criterion.
- ``BLIND_SPOT``: nothing disagreed, but the scores have a reading this
  survey lacks: a criterion it does not measure, or a check it could not run
  for this collection (no concat dimension found, cubability not reached).
- ``NOT_COMPARABLE``: the collection is not in the survey run, or no criterion
  was measured by both.

The comparison is pure: it takes rows already loaded and does no I/O.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from vzc.pipeline._cubability import (
    CubabilityResult,
    CubabilityVerdict,
    DifferenceKind,
)


class Label(StrEnum):
    AGREE = "AGREE"
    DISAGREE = "DISAGREE"
    BLIND_SPOT = "BLIND_SPOT"
    NOT_COMPARABLE = "NOT_COMPARABLE"


@dataclass(frozen=True)
class ComparisonRow:
    short_name: str
    concept_id: str
    grade: str
    parse: str
    dataset: str
    cube: str
    remedy_tier: str
    label: Label
    notes: str


@dataclass(frozen=True)
class _Criterion:
    """A cross-granule criterion both sides measure."""

    column: str  # column of virtualizability.csv
    criterion_id: str  # the scores' ID for it
    name: str
    flagged: frozenset[str]  # column values that mean "the granules differ"
    kinds: frozenset[DifferenceKind]  # the survey's kinds for the same thing


# `chunk_shape_stable` is "partial" both when smaller variables differ and when
# agreement could not be established, so only "no" is taken as a finding.
_CRITERIA: tuple[_Criterion, ...] = (
    _Criterion(
        "chunk_shape_stable",
        "H2",
        "chunk shape",
        frozenset({"no"}),
        frozenset(
            {
                DifferenceKind.CHUNK_SHAPE_DIFFERS,
                DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS,
            }
        ),
    ),
    _Criterion(
        "concat_ok",
        "H3",
        "concatenation",
        frozenset({"no"}),
        # The scores file two findings here: a short chunk inside the joined
        # array, and granules whose extents differ on two or more axes.
        frozenset(
            {DifferenceKind.INTERIOR_PARTIAL_CHUNK, DifferenceKind.DIM_SIZE_DIFFERS}
        ),
    ),
    _Criterion(
        "dtype_stable",
        "H4",
        "data type",
        frozenset({"no"}),
        frozenset({DifferenceKind.DTYPE_DIFFERS}),
    ),
    _Criterion(
        "codec_stable",
        "H5",
        "codec chain",
        frozenset({"no"}),
        frozenset({DifferenceKind.CODECS_DIFFER}),
    ),
    _Criterion(
        "vars_shared",
        "V",
        "variable set",
        frozenset({"no", "partial"}),
        frozenset({DifferenceKind.VARIABLES_DIFFER}),
    ),
    _Criterion(
        "time_dim",
        "T",
        "time dimension",
        frozenset({"no", "partial"}),
        frozenset({DifferenceKind.NEEDS_NEW_DIMENSION}),
    ),
    _Criterion(
        "cf_stable",
        "S1",
        "CF attributes",
        frozenset({"no", "partial"}),
        frozenset(
            {
                DifferenceKind.TIME_ENCODING_DIFFERS,
                DifferenceKind.PACKING_DIFFERS,
                DifferenceKind.MISSING_VALUE_MARKER_DIFFERS,
                DifferenceKind.UNITS_DIFFER,
            }
        ),
    ),
)

_PARSE_ID = "H0"
_CRITERION_ID = re.compile(r"(?:^|;\s*)(H\d|V|S1|P-md|P-sz|G|T):")
_SURVEY_PHASE = {"all_pass": "yes", "all_fail": "no", "partial_pass": "partial"}


def _field(row: Any, name: str) -> Any:
    return row.get(name) if isinstance(row, Mapping) else getattr(row, name, None)


def _phase_note(phase: str, score_value: str, survey_verdict: str) -> str | None:
    """Compare one single-granule phase. Returns ``""`` on agreement, a note on
    disagreement, and ``None`` when either side has no reading."""
    survey_value = _SURVEY_PHASE.get(survey_verdict)
    if score_value not in ("yes", "no") or survey_value is None:
        return None
    if score_value == survey_value:
        return ""
    return f"{phase}: scores say {score_value}, survey says {survey_verdict}"


def _compare_one(
    score: Mapping[str, str],
    concept_id: str,
    verdict: Mapping[str, Any],
    cube: CubabilityResult,
) -> ComparisonRow:
    disagreements: list[str] = []
    other_notes: list[str] = []
    n_compared = 0
    measured_ids: set[str] = set()

    parse_note = _phase_note("parse", score.get("parses", ""), verdict["parse_verdict"])
    if parse_note is not None:
        n_compared += 1
        measured_ids.add(_PARSE_ID)
        if parse_note:
            disagreements.append(parse_note)
    dataset_note = _phase_note(
        "xarray open", score.get("xarray_opens", ""), verdict["dataset_verdict"]
    )
    if dataset_note is not None:
        n_compared += 1
        if dataset_note:
            disagreements.append(dataset_note)

    # A criterion counts as measured only if the survey looked for every kind
    # it maps to: the checks that need a concat dimension, and the attribute
    # checks on older fingerprints, may not have run.
    kinds = {d.kind for d in cube.differences}
    matched: set[DifferenceKind] = set()
    unchecked: list[str] = []
    for criterion in _CRITERIA:
        matched |= criterion.kinds
        value = score.get(criterion.column, "")
        if value == "yes":
            scores_flag = False
        elif value in criterion.flagged:
            scores_flag = True
        else:
            scores_flag = None  # the scores have no definite reading
        if not criterion.kinds <= cube.kinds_checked:
            if scores_flag is not None:
                unchecked.append(criterion.criterion_id)
            continue
        measured_ids.add(criterion.criterion_id)
        if scores_flag is None:
            continue
        n_compared += 1
        found = sorted(k.value for k in kinds & criterion.kinds)
        label = f"{criterion.name} ({criterion.criterion_id})"
        if scores_flag and not found:
            disagreements.append(
                f"{label}: scores find a difference, survey finds none"
            )
        elif found and not scores_flag:
            disagreements.append(
                f"{label}: survey finds {', '.join(found)}, scores say stable"
            )
    survey_only = sorted(k.value for k in kinds - matched)
    if survey_only:
        other_notes.append(
            "survey only (no matching column in the scores): " + ", ".join(survey_only)
        )

    deciding = set(_CRITERION_ID.findall(score.get("blocker", "")))
    unmeasured = sorted((deciding - measured_ids) | set(unchecked))

    if disagreements:
        label = Label.DISAGREE
    elif n_compared == 0:
        label = Label.NOT_COMPARABLE
        other_notes.insert(0, "no criterion was measured by both")
    elif unmeasured:
        label = Label.BLIND_SPOT
        why = f"scores' criteria not measured here: {', '.join(unmeasured)}"
        if unchecked and cube.kinds_checked:
            why += " (no concat dimension found, or attributes not recorded)"
        elif unchecked:
            why += f" (cubability {cube.verdict.value})"
        other_notes.insert(0, why)
    else:
        label = Label.AGREE

    return ComparisonRow(
        short_name=score.get("short_name", ""),
        concept_id=concept_id,
        grade=score.get("grade", ""),
        parse=verdict["parse_verdict"],
        dataset=verdict["dataset_verdict"],
        cube=cube.verdict.value,
        remedy_tier=cube.remedy_tier.value if cube.remedy_tier else "-",
        label=label,
        notes="; ".join(disagreements + other_notes),
    )


def compare_with_scores(
    *,
    collections: Sequence[Any],
    verdicts: Sequence[Mapping[str, Any]],
    cube_results: Mapping[str, CubabilityResult],
    scores: Sequence[Mapping[str, str]],
) -> list[ComparisonRow]:
    """Line a survey run up against the scores, one row per surveyed collection.

    `collections` are the survey's collection records (anything with
    ``concept_id`` and ``short_name``), `verdicts` and `cube_results` are what
    ``render`` computes, and `scores` are the rows of
    ``results/virtualizability.csv``. Rows come back in the scores' order. A
    short name surveyed in several versions gets one row per version; one that
    was not surveyed gets a single ``NOT_COMPARABLE`` row.
    """
    concept_ids: dict[str, list[str]] = {}
    for c in collections:
        concept_ids.setdefault(_field(c, "short_name"), []).append(
            _field(c, "concept_id")
        )
    verdict_by_id = {v["concept_id"]: v for v in verdicts}
    not_attempted = CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED)

    rows: list[ComparisonRow] = []
    for score in scores:
        short_name = score.get("short_name", "")
        surveyed = [
            cid for cid in concept_ids.get(short_name, []) if cid in verdict_by_id
        ]
        if not surveyed:
            rows.append(
                ComparisonRow(
                    short_name=short_name,
                    concept_id="-",
                    grade=score.get("grade", ""),
                    parse="-",
                    dataset="-",
                    cube="-",
                    remedy_tier="-",
                    label=Label.NOT_COMPARABLE,
                    notes="not in the survey run",
                )
            )
            continue
        for cid in surveyed:
            rows.append(
                _compare_one(
                    score, cid, verdict_by_id[cid], cube_results.get(cid, not_attempted)
                )
            )
    return rows


def render_comparison(
    rows: Sequence[ComparisonRow], *, virtualizarr_version: str | None = None
) -> str:
    """Render the comparison as Markdown: label counts, then one row each."""
    lines = ["# Survey compared with EarthDataVirtualizabilityScore\n"]
    lines.append(
        "One row per collection the scores grade (one per version surveyed). The two "
        "sides sample granules independently and may run different "
        "VirtualiZarr versions"
        + (f" (this survey ran {virtualizarr_version})" if virtualizarr_version else "")
        + ", so a DISAGREE row is a lead to follow up, not a verdict on either.\n"
    )
    counts = Counter(r.label for r in rows)
    lines.append("| Label | Collections |\n|---|---:|")
    for label in Label:
        lines.append(f"| {label.value} | {counts[label]} |")
    lines.append("")
    lines.append(
        "| short_name | concept_id | grade | parse | dataset | cube | remedy tier "
        "| label | notes |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        lines.append(
            f"| {r.short_name} | {r.concept_id} | {r.grade} | {r.parse} | "
            f"{r.dataset} | {r.cube} | {r.remedy_tier} | {r.label.value} | "
            f"{r.notes or '-'} |"
        )
    lines.append("")
    return "\n".join(lines)

"""Shared TypedDicts for record-shaped dicts that flow between pipeline phases.

The primary on-disk row types (``CollectionRow``, ``GranuleRow``) live in
:mod:`vzc.state._io` as dataclasses. The TypedDicts here cover
ephemeral records that don't persist: pending-work joins, per-collection
verdicts, and per-granule structural fingerprints used by Cubability.
"""

from __future__ import annotations

from datetime import datetime
from typing import NotRequired, TypedDict


class PendingGranule(TypedDict):
    """A pending-work row joined from collections + granules by ``attempt._pending_granules``."""

    collection_concept_id: str
    granule_concept_id: str
    data_url: str | None
    daac: str | None
    provider: str | None
    format_family: str | None
    # The collection's own S3 credentials endpoint from CMR, when it has one.
    s3_credentials_endpoint: NotRequired[str | None]


class VerdictRow(TypedDict):
    """Per-collection verdict row produced by ``collection_verdicts``.

    ``parse_verdict``, ``dataset_verdict``, and ``datatree_verdict`` are one of
    'all_pass', 'partial_pass', 'all_fail', 'not_attempted', 'skipped'.

    ``top_bucket`` is the representative failure taxonomy bucket for the
    collection (first parse failure if any, else first dataset failure).
    Empty string means no failure was recorded.
    """

    concept_id: str
    # Name and archive size from CMR, for readable and weighted reporting.
    # Absent on rows from digests written before they were carried.
    short_name: NotRequired[str | None]
    version: NotRequired[str | None]
    num_granules: NotRequired[int | None]
    daac: str | None
    format_family: str | None
    skip_reason: str | None
    processing_level: str | None
    parse_verdict: str
    dataset_verdict: str
    datatree_verdict: str
    top_bucket: str


class VarInfo(TypedDict):
    """Per-data-variable fingerprint entry used by the cubability check."""

    dtype: str
    dims: list[str]
    chunks: list[int]
    fill_value: str | None
    codecs: list[str]
    # Attributes a CF decoder reads (units, calendar, scale_factor, add_offset,
    # _FillValue, missing_value), as strings. Absent on fingerprints recorded
    # before these were captured.
    decode_attrs: NotRequired[dict[str, str]]
    # Fill value of the stored array (the HDF5 or Zarr one, not CF's).
    storage_fill_value: NotRequired[str | None]
    # Attributes that say what the variable is (long_name, standard_name,
    # valid range). Not compared; kept as evidence for reviewing a units
    # difference.
    descriptive_attrs: NotRequired[dict[str, str]]
    # Digest of the codec chain including its parameters.
    codec_config: NotRequired[str]
    # True when the chunk manifest has chunks with no reference.
    unwritten_chunks: NotRequired[bool]


class CoordInfo(TypedDict):
    """Per-coord fingerprint entry used by the cubability check."""

    dtype: str
    dims: list[str]
    shape: list[int]
    values_hash: str
    min: str | int | float | None
    max: str | int | float | None
    decode_attrs: NotRequired[dict[str, str]]
    descriptive_attrs: NotRequired[dict[str, str]]


class Fingerprint(TypedDict):
    """Per-granule fingerprint shape captured after Phase 4 succeeds."""

    dims: dict[str, int]
    data_vars: dict[str, VarInfo]
    coords: dict[str, CoordInfo]


class SampleCollection(TypedDict):
    """Collection row subset that ``sample_one_collection`` consumes."""

    concept_id: str
    time_start: datetime | str | None
    time_end: datetime | str | None
    num_granules: int | None
    daac: str | None
    skip_reason: str | None
    has_cloud_opendap: bool
    # The collection's format family, used to pick the data file among a
    # granule's links when it has several.
    format_family: NotRequired[str | None]

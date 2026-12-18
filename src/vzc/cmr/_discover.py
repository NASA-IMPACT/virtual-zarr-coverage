"""Phase 1 (discover): enumerate cloud-hosted EOSDIS collections into ``state.json``."""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import earthaccess

from vzc.core.formats import classify_format
from vzc.cmr._opendap import (
    cloud_opendap_service_ids,
    collection_has_cloud_opendap,
)
from vzc.cmr._providers import get_eosdis_providers
from vzc.state._io import (
    CollectionRow,
    load_state,
    save_state,
    upsert_collections,
)

_LOGGER = logging.getLogger(__name__)


def _parse_iso(s: str | None) -> str | None:
    """Normalize a CMR ISO timestamp to a single ``isoformat`` string."""
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s).isoformat()
    except ValueError:
        return None


def _first_format(coll: dict[str, Any]) -> str | None:
    archive = coll.get("umm", {}).get("ArchiveAndDistributionInformation", {})
    # Prefer FileDistributionInformation (actual distributed format).
    infos = archive.get("FileDistributionInformation") or []
    if isinstance(infos, dict):
        infos = [infos]
    for info in infos:
        fmt = info.get("Format") if isinstance(info, dict) else None
        if fmt:
            return fmt
    # Fall back to FileArchiveInformation (format as archived).
    archive_infos = archive.get("FileArchiveInformation") or []
    if isinstance(archive_infos, dict):
        archive_infos = [archive_infos]
    for info in archive_infos:
        fmt = info.get("Format") if isinstance(info, dict) else None
        if fmt:
            return fmt
    return None


def _first_temporal(coll: dict[str, Any]) -> tuple[str | None, str | None]:
    extents = coll.get("umm", {}).get("TemporalExtents", [])
    for ex in extents:
        rdts = ex.get("RangeDateTimes", [])
        for rdt in rdts:
            return _parse_iso(rdt.get("BeginningDateTime")), _parse_iso(
                rdt.get("EndingDateTime")
            )
    return None, None


def _s3_credentials_endpoint(umm: dict[str, Any]) -> str | None:
    """CMR's S3 credentials endpoint for the collection, if it is an HTTPS URL."""
    info = umm.get("DirectDistributionInformation") or {}
    endpoint = info.get("S3CredentialsAPIEndpoint")
    if isinstance(endpoint, str) and endpoint.startswith("https://"):
        return endpoint
    return None


def collection_row_from_umm(coll: dict[str, Any]) -> CollectionRow:
    """Extract a :class:`CollectionRow` from a CMR UMM-JSON dict."""
    meta = coll.get("meta", {})
    umm = coll.get("umm", {})
    concept_id = meta.get("concept-id")
    provider = meta.get("provider-id")
    daac = provider
    centers = umm.get("DataCenters", [])
    if centers and isinstance(centers, list):
        daac = centers[0].get("ShortName", provider)
    declared = _first_format(coll)
    family = classify_format(declared, None)
    time_start, time_end = _first_temporal(coll)
    processing_level = (umm.get("ProcessingLevel") or {}).get("Id")
    has_opendap = collection_has_cloud_opendap(coll, cloud_opendap_service_ids())

    # processing_level is recorded for analysis but does not gate sampling:
    # per-granule virtualization (parsability/datasetability) is independent
    # of processing level. Only cubability filters by level (CUBE_MIN_RANK).
    if family is not None:
        skip_reason = None
    elif declared is None:
        skip_reason = "format_unknown"
    else:
        skip_reason = "non_array_format"

    return CollectionRow(
        concept_id=concept_id,
        short_name=umm.get("ShortName"),
        version=umm.get("Version"),
        daac=daac,
        provider=provider,
        format_family=family.value if family else None,
        format_declared=declared,
        num_granules=None,
        time_start=time_start,
        time_end=time_end,
        processing_level=processing_level,
        skip_reason=skip_reason,
        has_cloud_opendap=has_opendap,
        s3_credentials_endpoint=_s3_credentials_endpoint(umm),
        popularity_rank=None,
        usage_score=None,
        discovered_at=datetime.now(timezone.utc).isoformat(),
        umm_json=coll,
    )


def fetch_collection_dicts(
    limit: int | None = None,
    *,
    top_per_provider: int | None = None,
    top_total: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, tuple[int, int | None]] | None]:
    """Fetch UMM-JSON dicts for CMR collections. No state writes.

    Returns ``(dicts, score_map)``:

    - ``dicts`` are raw UMM-JSON dicts; see :func:`collection_row_from_umm`
      for the typed row shape.
    - ``score_map`` is ``{concept_id: (rank, usage_score)}`` in top-N modes,
      where ``rank`` is 1-based popularity order. ``usage_score`` is ``None``
      when the collection has no entry in CMR's community-usage-metrics
      (notably ESA-distributed Sentinels). ``score_map`` itself is ``None`` in
      non-top modes.

    Modes (mutually exclusive):

    - Default: all cloud-hosted EOSDIS collections, optionally capped by ``limit``.
    - ``top_per_provider=N``: top-N per provider by ``usage_score``.
    - ``top_total=N``: top-N across providers by ``usage_score``.
    """
    if top_per_provider is not None and top_total is not None:
        raise ValueError("top_per_provider and top_total are mutually exclusive")

    providers = get_eosdis_providers()

    if top_per_provider is not None or top_total is not None:
        from vzc.cmr._popularity import (
            all_top_collection_ids,
            top_collection_ids_total,
        )

        if top_per_provider is not None:
            pairs = all_top_collection_ids(providers, num_per_provider=top_per_provider)
        else:
            assert top_total is not None  # guaranteed by the outer condition
            pairs = top_collection_ids_total(providers, num_total=top_total)
        if not pairs:
            return [], {}
        score_map: dict[str, tuple[int, int | None]] = {
            cid: (rank, score) for rank, (cid, score) in enumerate(pairs, start=1)
        }
        ids = [cid for cid, _ in pairs]
        dicts: list[dict] = []
        BATCH = 100
        _LOGGER.info(
            "fetching UMM-JSON for %d top collection(s) in batches of %d",
            len(ids),
            BATCH,
        )
        for i in range(0, len(ids), BATCH):
            batch = ids[i : i + BATCH]
            results = earthaccess.search_datasets(concept_id=batch, count=len(batch))
            dicts.extend(
                c.render_dict if hasattr(c, "render_dict") else c for c in results
            )
            _LOGGER.info("fetched %d/%d", min(i + BATCH, len(ids)), len(ids))
        return dicts, score_map

    count = -1 if limit is None else limit
    scope = f"limit={limit}" if limit is not None else "all"
    _LOGGER.info("searching cloud-hosted EOSDIS collections (%s)", scope)
    results = earthaccess.search_datasets(
        cloud_hosted=True, provider=providers, count=count
    )
    dicts = [c.render_dict if hasattr(c, "render_dict") else c for c in results]
    _LOGGER.info("fetched %d collection(s)", len(dicts))
    return dicts, None


class ShortNamesCSVError(ValueError):
    """A ``--short-names`` CSV is unusable (no ``short_name`` column or no rows)."""


@dataclass
class ShortNameMatch:
    """Outcome of one ``--short-names`` CSV row's CMR lookup.

    ``found`` lists ``(concept_id, version)`` for every collection the row
    matched, in CMR's order. ``status`` is ``"unmatched"`` for zero matches,
    ``"ambiguous"`` for more than one, and ``"resolved"`` otherwise.
    """

    short_name: str
    version: str | None
    found: list[tuple[str, str | None]] = field(default_factory=list)

    @property
    def status(self) -> str:
        if not self.found:
            return "unmatched"
        if len(self.found) > 1:
            return "ambiguous"
        return "resolved"

    @property
    def label(self) -> str:
        """``short_name`` or ``short_name v<version>``, as in the ``--list`` table."""
        if self.version is None:
            return self.short_name
        return f"{self.short_name} v{self.version}"


def read_short_names_csv(path: str | Path) -> list[tuple[str, str | None]]:
    """Read ``(short_name, version)`` pairs from a CSV with a header row.

    The ``short_name`` column is required; ``version`` is optional (a missing
    column or an empty cell both mean "any version"). Other columns are
    ignored. Header names and values are whitespace-stripped, rows with a
    blank ``short_name`` are skipped, and duplicate pairs are dropped keeping
    first-seen order. Raises :class:`ShortNamesCSVError` when the
    ``short_name`` column is missing or no rows remain.
    """
    path = Path(path)
    pairs: dict[tuple[str, str | None], None] = {}
    # utf-8-sig tolerates the BOM that spreadsheet exports prepend.
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = [h.strip() for h in next(reader, [])]
        if "short_name" not in header:
            raise ShortNamesCSVError(f"{path}: CSV header has no 'short_name' column")
        sn_idx = header.index("short_name")
        ver_idx = header.index("version") if "version" in header else None
        for record in reader:
            short_name = record[sn_idx].strip() if sn_idx < len(record) else ""
            if not short_name:
                continue
            version = None
            if ver_idx is not None and ver_idx < len(record):
                version = record[ver_idx].strip() or None
            pairs.setdefault((short_name, version))
    if not pairs:
        raise ShortNamesCSVError(f"{path}: CSV has no rows with a short_name")
    return list(pairs)


def fetch_short_name_dicts(
    pairs: list[tuple[str, str | None]],
) -> tuple[list[dict[str, Any]], list[ShortNameMatch]]:
    """Fetch UMM-JSON dicts for explicit ``(short_name, version)`` pairs.

    One CMR query per pair, scoped like the default mode (cloud-hosted,
    EOSDIS providers) and filtered by ``short_name`` plus ``version`` when
    one is given. No state writes.

    Returns ``(dicts, matches)``. ``dicts`` holds every matched collection
    once (de-duplicated by concept ID, first-seen order); a pair matching
    several collections keeps all of them. ``matches`` has one
    :class:`ShortNameMatch` per input pair, so callers can report pairs that
    matched nothing or more than one collection. Neither case raises; both
    are logged at ``WARNING``.
    """
    providers = get_eosdis_providers()
    by_id: dict[str, dict[str, Any]] = {}
    matches: list[ShortNameMatch] = []
    _LOGGER.info("searching CMR for %d (short_name, version) pair(s)", len(pairs))
    for i, (short_name, version) in enumerate(pairs, start=1):
        params: dict[str, Any] = {"short_name": short_name}
        if version is not None:
            params["version"] = version
        results = earthaccess.search_datasets(
            cloud_hosted=True, provider=providers, count=-1, **params
        )
        match = ShortNameMatch(short_name=short_name, version=version)
        for c in results:
            coll = c.render_dict if hasattr(c, "render_dict") else c
            concept_id = coll.get("meta", {}).get("concept-id")
            match.found.append((concept_id, coll.get("umm", {}).get("Version")))
            by_id.setdefault(concept_id, coll)
        matches.append(match)
        if match.status == "unmatched":
            _LOGGER.warning(
                "%s: no cloud-hosted EOSDIS collection matched", match.label
            )
        elif match.status == "ambiguous":
            _LOGGER.warning(
                "%s: matched %d collections (%s); keeping all",
                match.label,
                len(match.found),
                ", ".join(cid for cid, _ in match.found),
            )
        _LOGGER.info("searched %d/%d", i, len(pairs))
    return list(by_id.values()), matches


def sampling_mode_string(
    limit: int | None,
    top_per_provider: int | None,
    top_total: int | None,
    short_names: str | Path | None = None,
) -> str:
    if short_names is not None:
        return f"short-names={Path(short_names).name}"
    if top_per_provider is not None:
        return f"top-per-provider={top_per_provider}"
    if top_total is not None:
        return f"top={top_total}"
    if limit is not None:
        return f"limit={limit}"
    return "all"


def build_collection_rows(
    dicts: list[dict[str, Any]],
    *,
    score_map: dict[str, tuple[int, int | None]] | None = None,
) -> list[CollectionRow]:
    """Turn UMM-JSON dicts into :class:`CollectionRow` instances.

    When ``score_map`` is provided (top-N discovery modes), each row's
    ``popularity_rank`` and ``usage_score`` come from the map.
    """
    rows: list[CollectionRow] = []
    for coll in dicts:
        row = collection_row_from_umm(coll)
        if score_map is not None and row.concept_id in score_map:
            rank, score = score_map[row.concept_id]
            row.popularity_rank = rank
            row.usage_score = score
        rows.append(row)
    return rows


def _persist_rows(rows: list[CollectionRow], sampling_mode: str) -> None:
    """Upsert ``rows`` into ``output/state.json`` and record the sampling mode."""
    from vzc._config import DEFAULT_STATE_PATH

    state = load_state(DEFAULT_STATE_PATH)
    upsert_collections(state, rows)
    state.run_meta["sampling_mode"] = sampling_mode
    save_state(state, DEFAULT_STATE_PATH)


def discover_short_names(
    path: str | Path, *, dry_run: bool = False
) -> tuple[list[CollectionRow], list[ShortNameMatch]]:
    """Discover the collections listed in a ``short_name[,version]`` CSV.

    Reads the CSV with :func:`read_short_names_csv`, queries CMR with
    :func:`fetch_short_name_dicts`, and (unless ``dry_run``) upserts the
    matched collections into ``output/state.json`` exactly like the other
    discover modes. Returns ``(rows, matches)``; ``matches`` has one entry
    per CSV pair, including those that matched nothing or several collections.
    """
    pairs = read_short_names_csv(path)
    dicts, matches = fetch_short_name_dicts(pairs)
    rows = build_collection_rows(dicts)
    if not dry_run:
        _persist_rows(rows, sampling_mode_string(None, None, None, path))
    return rows, matches


def discover(
    *,
    limit: int | None = None,
    top: int | None = None,
    top_per_provider: int | None = None,
    short_names: str | Path | None = None,
) -> int:
    """Enumerate EOSDIS collections and persist to ``output/state.json``.

    Reads / writes ``output/state.json`` (relative to the current working
    directory). See :func:`fetch_collection_dicts` for the three mutually-
    exclusive scope modes (``limit``, ``top``, ``top_per_provider``).
    ``short_names`` is a fourth, also mutually exclusive: the path of a CSV
    listing the exact collections to discover (see
    :func:`discover_short_names`, which also returns the per-row outcomes).
    Returns the number of collections written. Progress is emitted at
    ``logging.INFO`` on the ``vzc.cmr._discover`` logger.
    """
    if short_names is not None:
        if limit is not None or top is not None or top_per_provider is not None:
            raise ValueError(
                "short_names is mutually exclusive with limit, top and top_per_provider"
            )
        rows, _ = discover_short_names(short_names)
        return len(rows)

    dicts, score_map = fetch_collection_dicts(
        limit=limit,
        top_per_provider=top_per_provider,
        top_total=top,
    )
    rows = build_collection_rows(dicts, score_map=score_map)
    _persist_rows(rows, sampling_mode_string(limit, top_per_provider, top))
    return len(rows)

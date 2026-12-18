"""Virtual store feasibility analysis: fingerprint extraction and cubability checks.

A collection's sampled granules are reduced to one fingerprint each, and
:func:`check_cubability` compares them. It reports two things:

- a **verdict** — would combining these granules with released tools raise?
- every **difference** it found between the granules, each classed by kind
  and by what it would take to join the granules anyway (:class:`RemedyTier`).

The differences are kept separate from the verdict because some of them do not
stop a combine: it runs without error and the result is wrong, or right only
if the store was built a particular way. Those are marked ``silent``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast

import numpy as np

from vzc.core.types import CoordInfo, Fingerprint, VarInfo

if TYPE_CHECKING:
    import xarray as xr


class CubabilityVerdict(StrEnum):
    """Outcome categories for a collection's cubability check.

    - `FEASIBLE`: no difference that stops a combine was found and a concat
      dimension was identified. Silent differences may still be present; see
      ``CubabilityResult.differences``.
    - `INCOMPATIBLE`: at least one structural or coordinate check failed.
    - `INCONCLUSIVE`: could not decide (e.g., ambiguous concat dim, too few
      fingerprints, all granules identical).
    - `NOT_ATTEMPTED`: the collection did not reach the cubability gate (usually
      because Phase 4 was not `all_pass`).
    - `EXCLUDED_BY_POLICY`: the collection is below the cube processing-level
      threshold (e.g., L2 swath products) and is not expected to combine into a
      single cube. See ``processing_level.CUBE_MIN_RANK``.
    """

    FEASIBLE = "FEASIBLE"
    INCOMPATIBLE = "INCOMPATIBLE"
    INCONCLUSIVE = "INCONCLUSIVE"
    NOT_ATTEMPTED = "NOT_ATTEMPTED"
    EXCLUDED_BY_POLICY = "EXCLUDED_BY_POLICY"


class RemedyTier(StrEnum):
    """What it takes to read granules that differ as one array.

    Members are declared from easiest to hardest; :func:`hardest_tier` relies
    on that order.

    - `NO_DIFFERENCE`: the sampled granules agree on everything compared.
    - `BUILD_OPTION`: released tools produce a correct store if it is built a
      particular way (load a coordinate, keep only the shared variables).
    - `NEEDS_REVIEW`: whether the difference matters is a question about the
      data, not the tools, and someone who knows the product has to answer
      it. The evidence to do so is stored with the difference.
    - `PROTOTYPE`: the granules have been joined only with codecs and store
      features that are not in released Zarr, VirtualiZarr or Icechunk.
    - `NO_KNOWN_ROUTE`: no way to present the granules as one array without
      rewriting or reinterpreting the data is known to this survey.
    """

    NO_DIFFERENCE = "NO_DIFFERENCE"
    BUILD_OPTION = "BUILD_OPTION"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    PROTOTYPE = "PROTOTYPE"
    NO_KNOWN_ROUTE = "NO_KNOWN_ROUTE"


class DifferenceKind(StrEnum):
    """A way in which a collection's sampled granules disagree."""

    VARIABLES_DIFFER = "VARIABLES_DIFFER"
    DTYPE_DIFFERS = "DTYPE_DIFFERS"
    DIMS_DIFFER = "DIMS_DIFFER"
    CODECS_DIFFER = "CODECS_DIFFER"
    CODEC_PARAMETERS_DIFFER = "CODEC_PARAMETERS_DIFFER"
    TIME_ENCODING_DIFFERS = "TIME_ENCODING_DIFFERS"
    UNITS_DIFFER = "UNITS_DIFFER"
    PACKING_DIFFERS = "PACKING_DIFFERS"
    MISSING_VALUE_MARKER_DIFFERS = "MISSING_VALUE_MARKER_DIFFERS"
    FILL_VALUE_DIFFERS = "FILL_VALUE_DIFFERS"
    UNWRITTEN_CHUNK_FILL_DIFFERS = "UNWRITTEN_CHUNK_FILL_DIFFERS"
    NEEDS_NEW_DIMENSION = "NEEDS_NEW_DIMENSION"
    DIM_SIZE_DIFFERS = "DIM_SIZE_DIFFERS"
    COORD_VALUES_DIFFER = "COORD_VALUES_DIFFER"
    CHUNK_SHAPE_DIFFERS = "CHUNK_SHAPE_DIFFERS"
    CONCAT_CHUNK_LENGTH_DIFFERS = "CONCAT_CHUNK_LENGTH_DIFFERS"
    INTERIOR_PARTIAL_CHUNK = "INTERIOR_PARTIAL_CHUNK"
    COINCIDENT_GRANULES = "COINCIDENT_GRANULES"
    CONCAT_COORD_OVERLAPS = "CONCAT_COORD_OVERLAPS"


# kind -> (tier, silent). ``silent`` means a combine with released tools does
# not raise on this difference, so the verdict alone does not show it. It is a
# claim about VirtualiZarr, checked against a real combine in
# tests/unit/test_fingerprint_virtual.py; a VirtualiZarr upgrade that changes
# what raises shows up there.
_KIND_INFO: dict[DifferenceKind, tuple[RemedyTier, bool]] = {
    DifferenceKind.VARIABLES_DIFFER: (RemedyTier.BUILD_OPTION, True),
    DifferenceKind.DTYPE_DIFFERS: (RemedyTier.PROTOTYPE, False),
    DifferenceKind.DIMS_DIFFER: (RemedyTier.NO_KNOWN_ROUTE, False),
    DifferenceKind.CODECS_DIFFER: (RemedyTier.PROTOTYPE, False),
    DifferenceKind.CODEC_PARAMETERS_DIFFER: (RemedyTier.PROTOTYPE, False),
    DifferenceKind.TIME_ENCODING_DIFFERS: (RemedyTier.BUILD_OPTION, True),
    DifferenceKind.UNITS_DIFFER: (RemedyTier.NEEDS_REVIEW, True),
    DifferenceKind.PACKING_DIFFERS: (RemedyTier.PROTOTYPE, True),
    DifferenceKind.MISSING_VALUE_MARKER_DIFFERS: (RemedyTier.PROTOTYPE, True),
    DifferenceKind.FILL_VALUE_DIFFERS: (RemedyTier.BUILD_OPTION, True),
    DifferenceKind.UNWRITTEN_CHUNK_FILL_DIFFERS: (RemedyTier.PROTOTYPE, True),
    DifferenceKind.NEEDS_NEW_DIMENSION: (RemedyTier.BUILD_OPTION, True),
    DifferenceKind.COINCIDENT_GRANULES: (RemedyTier.BUILD_OPTION, True),
    DifferenceKind.DIM_SIZE_DIFFERS: (RemedyTier.NO_KNOWN_ROUTE, False),
    DifferenceKind.COORD_VALUES_DIFFER: (RemedyTier.NO_KNOWN_ROUTE, False),
    DifferenceKind.CHUNK_SHAPE_DIFFERS: (RemedyTier.PROTOTYPE, False),
    DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS: (RemedyTier.PROTOTYPE, False),
    DifferenceKind.INTERIOR_PARTIAL_CHUNK: (RemedyTier.PROTOTYPE, False),
    DifferenceKind.CONCAT_COORD_OVERLAPS: (RemedyTier.NO_KNOWN_ROUTE, False),
}

# One sentence per kind on why it sits in its tier. Rendered in the report.
DIFFERENCE_REMEDIES: dict[DifferenceKind, str] = {
    DifferenceKind.VARIABLES_DIFFER: (
        "VirtualiZarr joins them, and a variable reads as its fill value "
        "wherever a granule lacks it. Build the store over the variables "
        "every granule carries to avoid that."
    ),
    DifferenceKind.DTYPE_DIFFERS: (
        "A Zarr array has one data type; joining needs a per-chunk cast, "
        "which only prototype codecs provide."
    ),
    DifferenceKind.DIMS_DIFFER: (
        "The variable is laid out on different dimensions in different granules."
    ),
    DifferenceKind.CODECS_DIFFER: (
        "A Zarr array has one codec chain; joining needs a codec chosen per "
        "chunk, which only prototype codecs provide."
    ),
    DifferenceKind.CODEC_PARAMETERS_DIFFER: (
        "The codecs match by name but not by parameter. Some parameters (a "
        "deflate level) do not change decoding and could be made equal when "
        "building; others (a shuffle element size) do, and need a codec "
        "chosen per chunk."
    ),
    DifferenceKind.TIME_ENCODING_DIFFERS: (
        "Load the variable when building the store so each granule is decoded "
        "with its own units and calendar. Kept as virtual references, every "
        "granule is decoded with the first granule's."
    ),
    DifferenceKind.UNITS_DIFFER: (
        "One array carries one units string, so some granules would be "
        "mislabelled. Whether that is a relabelling of the same quantity or "
        "a real change in the numbers is for someone who knows the product "
        "to say; the units, names, valid ranges and packing of each side "
        "are recorded for that."
    ),
    DifferenceKind.PACKING_DIFFERS: (
        "One array applies one scale factor and offset to every chunk; "
        "joining needs them set per chunk, which only prototype codecs provide."
    ),
    DifferenceKind.MISSING_VALUE_MARKER_DIFFERS: (
        "One array has one _FillValue and missing_value, so values marked "
        "missing with another number would read as data; remapping the "
        "marker per chunk needs prototype codecs."
    ),
    DifferenceKind.FILL_VALUE_DIFFERS: (
        "One array has one stored fill value. With every chunk written it is "
        "never read in a Zarr v3 store, so write v3 (Icechunk); in Zarr v2 or "
        "Kerchunk output it is also the missing-value mask when the variable "
        "has no CF _FillValue."
    ),
    DifferenceKind.UNWRITTEN_CHUNK_FILL_DIFFERS: (
        "A granule leaves chunks unwritten, and they read as the array's one "
        "stored fill value, which is not that granule's; a fill value per "
        "chunk needs prototype codecs."
    ),
    DifferenceKind.NEEDS_NEW_DIMENSION: (
        "No dimension varies between the granules, so there is nothing to "
        "concatenate along: give each granule a position on a new dimension "
        "(a time, or a cycle and pass) when building the store."
    ),
    DifferenceKind.COINCIDENT_GRANULES: (
        "Two granules cover the same span along the concat dimension, as a "
        "forward-stream file and its reprocessed replacement do; choose one "
        "per slot when building the store."
    ),
    DifferenceKind.DIM_SIZE_DIFFERS: (
        "The granules differ in extent on a dimension other than the one they "
        "would be joined along, so they are not slices of one array."
    ),
    DifferenceKind.COORD_VALUES_DIFFER: (
        "The granules sit on different coordinates away from the concat "
        "dimension, so they are not slices of one grid."
    ),
    DifferenceKind.CHUNK_SHAPE_DIFFERS: (
        "A Zarr array has one regular chunk grid. A chunk shape that changes "
        "off the join axis needs the old and new chunks presented as one "
        "grid (virtual shards), a prototype."
    ),
    DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS: (
        "A chunk length that changes along the join axis needs a "
        "variable-chunk grid, a prototype."
    ),
    DifferenceKind.INTERIOR_PARTIAL_CHUNK: (
        "A granule whose length is not a multiple of its chunk length leaves "
        "a short chunk inside the joined array; that needs a variable-chunk "
        "grid, a prototype."
    ),
    DifferenceKind.CONCAT_COORD_OVERLAPS: (
        "The granules overlap along the concat dimension; the sample may mix "
        "several series (tiles, orbits, product variants)."
    ),
}


@dataclass(frozen=True)
class Difference:
    """One way the sampled granules of a collection disagree.

    `subject` is the variable, coordinate or dimension concerned; `detail` is
    the evidence in words. `evidence` holds the same in structured form for
    kinds a person has to judge (currently `UNITS_DIFFER`): JSON-ready, so it
    travels in the summary digest.
    """

    kind: DifferenceKind
    subject: str
    detail: str
    evidence: dict[str, Any] | None = field(default=None, hash=False)

    @property
    def tier(self) -> RemedyTier:
        return _KIND_INFO[self.kind][0]

    @property
    def silent(self) -> bool:
        """True when a combine with released tools does not raise on this."""
        return _KIND_INFO[self.kind][1]


def hardest_tier(differences: list[Difference]) -> RemedyTier:
    """The tier of the hardest difference; `NO_DIFFERENCE` for an empty list."""
    order = list(RemedyTier)
    return max(
        (d.tier for d in differences),
        key=order.index,
        default=RemedyTier.NO_DIFFERENCE,
    )


@dataclass
class CubabilityResult:
    """Result of a cubability check for a single collection.

    `concat_dim` is populated when the check successfully identified a concat
    dimension; it may be set even when the verdict is `INCOMPATIBLE` (for
    example, when the concat dim was identified but the coord ranges overlap).

    `differences` lists every disagreement found between the granules, and
    `remedy_tier` is the tier of the hardest one. `kinds_checked` names the
    kinds that were looked for: the checks that need a concat dimension are
    left out when none was found, and the attribute checks when the
    fingerprints do not record attributes. A kind missing from it was not
    ruled out.

    `remedy_tier` is `None` when the granules were not compared (fewer than
    two fingerprints, or the collection never reached this phase), and when
    no concat dimension was found and nothing differed: `NO_DIFFERENCE` is
    only claimed once every structural check has run. With no concat
    dimension and some differences, it is the hardest one found, a lower
    bound.
    """

    verdict: CubabilityVerdict
    reason: str = ""
    concat_dim: str | None = None
    differences: list[Difference] = field(default_factory=list)
    remedy_tier: RemedyTier | None = None
    kinds_checked: frozenset[DifferenceKind] = frozenset()

    @property
    def joins_cleanly(self) -> bool:
        """True when released tools join the granules and the result is right.

        `FEASIBLE` alone says a combine will not raise. It still holds for
        collections with silent differences that leave values wrong or
        undecided (packing, units, a fill value over unwritten chunks). This
        is the stricter test the headline "cubable" counts use: feasible, and
        nothing harder than a build option. A result with no tier recorded
        (from a digest that predates tiers) counts as it did then.
        """
        return self.verdict is CubabilityVerdict.FEASIBLE and self.remedy_tier in (
            None,
            RemedyTier.NO_DIFFERENCE,
            RemedyTier.BUILD_OPTION,
        )


# Attributes that say what a variable is. They decide nothing here; they are
# kept so a person reviewing a units difference can tell what changed.
_DESCRIPTIVE_ATTRS = (
    "long_name",
    "standard_name",
    "valid_min",
    "valid_max",
    "valid_range",
)

# Attributes a CF decoder reads. A difference in any of them changes the
# values a reader gets from the same stored bytes.
_DECODE_ATTRS = (
    "units",
    "calendar",
    "scale_factor",
    "add_offset",
    "_FillValue",
    "missing_value",
)


def _scalar_str(value: Any) -> str:
    """A stable string for an attribute or fill value, for equality checks."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    arr = np.asarray(value)
    if arr.size == 1:
        item = arr.reshape(-1)[0]
        if isinstance(item, np.generic):
            item = item.item()
        if isinstance(item, bytes):
            return item.decode("utf-8", errors="replace")
        if isinstance(item, (bool, int, float)):
            return repr(item)
        return str(item)
    return str(arr.tolist())


def extract_fingerprint(ds: xr.Dataset) -> Fingerprint:
    """Extract a JSON-serializable fingerprint from an xarray Dataset.

    Safe to call on any xr.Dataset; uses only metadata plus coord byte hashes.
    Never reads data_var values.

    A variable VirtualiZarr leaves virtual is backed by a ``ManifestArray``,
    whose chunk shape, codecs and fill value live on the array's Zarr metadata
    and whose CF attributes are still in ``attrs``. A variable it loads is a
    decoded numpy array, whose CF attributes have moved to ``encoding``. Both
    are read here.
    """

    def _dtype_str(x: Any) -> str:
        return str(np.dtype(x.dtype)) if hasattr(x, "dtype") else str(type(x))

    def _zarr_metadata(var: Any) -> Any:
        # ``var.data`` would load a lazily indexed variable; the array object
        # xarray holds is enough to tell a ManifestArray from anything else.
        variable = getattr(var, "variable", var)
        return getattr(getattr(variable, "_data", None), "metadata", None)

    def _codecs(var: Any) -> list[str]:
        enc = getattr(var, "encoding", {}) or {}
        codecs: list[str] = []
        if "compressor" in enc and enc["compressor"] is not None:
            codecs.append(type(enc["compressor"]).__name__)
        for f in enc.get("filters") or []:
            if f is not None:
                codecs.append(type(f).__name__)
        if not codecs and "codecs" in enc and enc["codecs"] is not None:
            for c in enc["codecs"]:
                codecs.append(type(c).__name__ if not isinstance(c, str) else c)
        if not codecs:
            for c in getattr(_zarr_metadata(var), "codecs", None) or []:
                codecs.append(type(c).__name__)
        return codecs

    def _chunks(var: Any) -> list[int]:
        # An "unchunked" backing dataset (contiguous HDF5, eager xarray var) is
        # one chunk equal to the variable's shape — Zarr has no other way to
        # represent it. Fall through to shape so cross-granule compatibility
        # can compare chunk-vs-chunk instead of treating absence as no signal.
        enc = getattr(var, "encoding", {}) or {}
        ch = enc.get("chunks")
        preferred = enc.get("preferred_chunks")
        if not ch and isinstance(preferred, dict):
            # Keyed by dimension name; a dimension it omits is one chunk.
            ch = tuple(
                int(preferred.get(d, size)) for d, size in zip(var.dims, var.shape)
            )
        ch = ch or None
        if ch is None:
            # A ManifestArray's chunk shape is on its Zarr metadata. Older
            # VirtualiZarr also exposed it as ``.chunks``; 2.8 does not.
            grid = getattr(_zarr_metadata(var), "chunk_grid", None)
            ch = getattr(grid, "chunk_shape", None)
        if ch is None and hasattr(var, "chunks") and var.chunks is not None:
            # dask reports one tuple of chunk lengths per dimension; a
            # ManifestArray reports one length per dimension.
            ch = tuple(
                int(c[0]) if isinstance(c, (tuple, list)) else int(c)
                for c in var.chunks
            )
        if ch is None:
            ch = tuple(var.shape)
        return list(ch)

    def _fill_value(var: Any) -> str | None:
        enc = getattr(var, "encoding", {}) or {}
        # `or` would drop legitimate falsy fill values (0, 0.0); only an
        # absent/None _FillValue falls through to the Zarr-style key.
        fv = enc.get("_FillValue")
        if fv is None:
            fv = enc.get("fill_value")
        return repr(fv) if fv is not None else None

    def _storage_fill_value(var: Any) -> str | None:
        fv = getattr(_zarr_metadata(var), "fill_value", None)
        return _scalar_str(fv) if fv is not None else None

    def _codec_config(var: Any) -> str | None:
        """Digest of the codec chain with its parameters, names included."""
        metadata = _zarr_metadata(var)
        if metadata is None:
            return None
        try:
            codecs = metadata.to_dict().get("codecs")
            text = json.dumps(codecs, sort_keys=True, default=str)
        except Exception:
            return None
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def _unwritten_chunks(var: Any) -> bool | None:
        """Whether the manifest has chunks with no reference (never written)."""
        variable = getattr(var, "variable", var)
        manifest = getattr(getattr(variable, "_data", None), "manifest", None)
        if manifest is None:
            return None
        try:
            total = int(np.prod(manifest.shape_chunk_grid))
            paths = getattr(manifest, "_paths", None)
            if paths is not None:
                written = int((np.asarray(paths) != "").sum())
            else:
                written = sum(1 for _ in manifest.iter_nonempty_paths())
        except Exception:
            return None
        return written < total

    def _decode_attrs(var: Any) -> dict[str, str]:
        merged = {**(getattr(var, "attrs", {}) or {})}
        merged.update(getattr(var, "encoding", {}) or {})
        out: dict[str, str] = {}
        for key in _DECODE_ATTRS:
            if merged.get(key) is not None:
                try:
                    out[key] = _scalar_str(merged[key])
                except Exception:
                    out[key] = str(merged[key])
        return out

    def _descriptive_attrs(var: Any) -> dict[str, str]:
        attrs = getattr(var, "attrs", {}) or {}
        out: dict[str, str] = {}
        for key in _DESCRIPTIVE_ATTRS:
            if attrs.get(key) is not None:
                try:
                    out[key] = _scalar_str(attrs[key])
                except Exception:
                    out[key] = str(attrs[key])
        return out

    data_vars: dict[str, VarInfo] = {}
    for name, var in ds.data_vars.items():
        data_vars[str(name)] = VarInfo(
            dtype=_dtype_str(var),
            dims=[str(d) for d in var.dims],
            chunks=_chunks(var),
            fill_value=_fill_value(var),
            codecs=_codecs(var),
            decode_attrs=_decode_attrs(var),
            storage_fill_value=_storage_fill_value(var),
            descriptive_attrs=_descriptive_attrs(var),
        )
        codec_config = _codec_config(var)
        if codec_config is not None:
            data_vars[str(name)]["codec_config"] = codec_config
        unwritten = _unwritten_chunks(var)
        if unwritten is not None:
            data_vars[str(name)]["unwritten_chunks"] = unwritten

    coords: dict[str, CoordInfo] = {}
    for name, var in ds.coords.items():
        try:
            arr = np.asarray(var.values)
        except Exception:
            arr = None
        values_hash = (
            hashlib.sha256(arr.tobytes()).hexdigest() if arr is not None else ""
        )
        mn = mx = None
        if arr is not None and arr.size > 0:
            try:
                flat = arr.ravel()
                sorted_flat = np.sort(flat)
                mn = _coord_endpoint(sorted_flat[0], arr.dtype)
                mx = _coord_endpoint(sorted_flat[-1], arr.dtype)
            except Exception:
                pass
        coords[str(name)] = CoordInfo(
            dtype=_dtype_str(var),
            dims=[str(d) for d in var.dims],
            shape=[int(s) for s in arr.shape] if arr is not None else [],
            values_hash=values_hash,
            min=mn,
            max=mx,
            decode_attrs=_decode_attrs(var),
            descriptive_attrs=_descriptive_attrs(var),
        )

    return Fingerprint(
        dims={str(k): int(v) for k, v in ds.sizes.items()},
        data_vars=data_vars,
        coords=coords,
    )


def fingerprint_to_json(fp: Fingerprint) -> str:
    """Serialize a fingerprint dict to a compact, sort-stable JSON string."""
    return json.dumps(fp, default=str, sort_keys=True)


def fingerprint_from_json(s: str | None) -> Fingerprint | None:
    """Parse a fingerprint JSON string back into a dict. Returns `None` on empty or malformed input."""
    if not s:
        return None
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return None


def _in_every(name_sets: list[set[str]]) -> set[str]:
    """Names present in every one of `name_sets`."""
    return name_sets[0].intersection(*name_sets[1:])


def _variable_set_differences(fps: list[Fingerprint]) -> list[Difference]:
    names_sets = [set(fp["data_vars"].keys()) for fp in fps]
    if len({frozenset(s) for s in names_sets}) <= 1:
        return []
    not_shared = set().union(*names_sets) - _in_every(names_sets)
    return [
        Difference(
            DifferenceKind.VARIABLES_DIFFER,
            "(variable set)",
            f"variables differ: {sorted(not_shared)}",
        )
    ]


def _as_float(s: str | None, default: float) -> float | str:
    """Numeric value of a packing attribute; the raw string if it isn't one."""
    if s is None:
        return default
    try:
        return float(s)
    except ValueError:
        return s


def _sides(values: list[Any], labels: list[str] | None) -> str:
    """Which granules hold which value: ``" [G1, G2 | G3]"``, or ``""``.

    A sample can straddle two eras of a record. Naming the granules on each
    side of a difference shows whether it splits the sample cleanly in two.
    """
    if labels is None:
        return ""
    groups: dict[str, list[str]] = {}
    for value, label in zip(values, labels):
        groups.setdefault(str(value), []).append(label)
    return " [" + " | ".join(", ".join(g) for g in groups.values()) + "]"


def _calendar(name: str | None) -> str:
    """CF's default calendar is ``standard``, which ``gregorian`` also names."""
    lowered = (name or "standard").lower()
    return "standard" if lowered == "gregorian" else lowered


def _attributes_recorded(fps: list[Fingerprint], key: str) -> bool:
    """True when every data variable and coordinate entry carries `key`."""
    entries = [
        e for fp in fps for e in [*fp["data_vars"].values(), *fp["coords"].values()]
    ]
    if key == "storage_fill_value":
        entries = [e for fp in fps for e in fp["data_vars"].values()]
    return bool(entries) and all(key in e for e in entries)


def _units_evidence(
    name: str, entries: list[Any], labels: list[str] | None, role: str
) -> dict[str, Any]:
    """What a reviewer needs to judge a units difference, one side per string.

    Each side lists the granules stating that units string and the distinct
    values, among those granules, of the attributes that say what the variable
    is (names, valid range) and how its numbers are stored (dtype, scale,
    offset). `spelling_only` is a fact, not a judgment: the strings are equal
    once case and everything but letters and digits are ignored.
    """
    names = labels or [f"granule {k + 1}" for k in range(len(entries))]
    by_units: dict[str, list[int]] = {}
    for k, entry in enumerate(entries):
        units = entry["decode_attrs"].get("units")
        if units:
            by_units.setdefault(units, []).append(k)

    def distinct(indices: list[int], get: Any) -> list[str]:
        seen: list[str] = []
        for k in indices:
            value = get(entries[k])
            if value is not None and value not in seen:
                seen.append(value)
        return seen

    sides = []
    for units, indices in by_units.items():
        side: dict[str, Any] = {
            "units": units,
            "granules": [names[k] for k in indices],
            "dtype": distinct(indices, lambda e: e.get("dtype")),
        }
        for key in ("scale_factor", "add_offset"):
            side[key] = distinct(indices, lambda e, key=key: e["decode_attrs"].get(key))
        for key in _DESCRIPTIVE_ATTRS:
            side[key] = distinct(
                indices, lambda e, key=key: e.get("descriptive_attrs", {}).get(key)
            )
        sides.append(side)

    def bare(units: str) -> str:
        return "".join(c for c in units.lower() if c.isalnum())

    return {
        "variable": name,
        "role": role,
        "spelling_only": len({bare(u) for u in by_units}) == 1,
        "sides": sides,
    }


def _attribute_differences(
    name: str,
    entries: list[Any],
    labels: list[str] | None = None,
    role: str = "data variable",
) -> list[Difference]:
    """Differences in what a decoder would do with one variable's bytes.

    `entries` holds the variable's fingerprint entry from every granule. A
    granule whose fingerprint predates attribute capture has no
    ``decode_attrs`` key; then nothing is claimed either way.
    """
    out: list[Difference] = []
    if all("decode_attrs" in e for e in entries):
        attrs = [e["decode_attrs"] for e in entries]
        # A granule that states no units makes no claim to compare.
        units = {a["units"] for a in attrs if a.get("units")}
        calendars = {_calendar(a.get("calendar")) for a in attrs}
        is_time = any(" since " in u for u in units)
        if is_time and (len(units) > 1 or len(calendars) > 1):
            parts = []
            if len(units) > 1:
                parts.append(f"units {sorted(str(u) for u in units)}")
            if len(calendars) > 1:
                parts.append(f"calendar {sorted(str(c) for c in calendars)}")
            out.append(
                Difference(
                    DifferenceKind.TIME_ENCODING_DIFFERS,
                    name,
                    f"{name} is encoded with different "
                    + " and ".join(parts)
                    + _sides(
                        [(a.get("units"), _calendar(a.get("calendar"))) for a in attrs],
                        labels,
                    ),
                )
            )
        elif len(units) > 1:
            out.append(
                Difference(
                    DifferenceKind.UNITS_DIFFER,
                    name,
                    f"{name} has different units: {sorted(str(u) for u in units)}"
                    + _sides([a.get("units") for a in attrs], labels),
                    _units_evidence(name, entries, labels, role),
                )
            )

        # An absent scale_factor decodes as 1 and an absent add_offset as 0.
        per_granule = {
            "scale_factor": [_as_float(a.get("scale_factor"), 1.0) for a in attrs],
            "add_offset": [_as_float(a.get("add_offset"), 0.0) for a in attrs],
            "_FillValue": [a.get("_FillValue") for a in attrs],
            "missing_value": [a.get("missing_value") for a in attrs],
        }
        for kind, keys, wording in (
            (
                DifferenceKind.PACKING_DIFFERS,
                ("scale_factor", "add_offset"),
                "is packed differently",
            ),
            (
                DifferenceKind.MISSING_VALUE_MARKER_DIFFERS,
                ("_FillValue", "missing_value"),
                "marks missing values differently",
            ),
        ):
            differing = [
                f"{key} {sorted({str(v) for v in per_granule[key]})}"
                for key in keys
                if len(set(per_granule[key])) > 1
            ]
            if differing:
                out.append(
                    Difference(
                        kind,
                        name,
                        f"{name} {wording}: "
                        + "; ".join(differing)
                        + _sides(list(zip(*(per_granule[k] for k in keys))), labels),
                    )
                )

    if all("storage_fill_value" in e for e in entries):
        fills = {e["storage_fill_value"] for e in entries}
        if len(fills) > 1:
            detail = (
                f"{name} has different stored fill values: "
                f"{sorted(str(f) for f in fills)}"
            )
            sides = _sides([e["storage_fill_value"] for e in entries], labels)
            if not all("unwritten_chunks" in e for e in entries):
                kind = DifferenceKind.FILL_VALUE_DIFFERS
                detail += " (unwritten chunks not recorded)"
            elif any(e["unwritten_chunks"] for e in entries):
                kind = DifferenceKind.UNWRITTEN_CHUNK_FILL_DIFFERS
                detail += ", and a sampled granule has unwritten chunks"
            else:
                kind = DifferenceKind.FILL_VALUE_DIFFERS
                detail += "; every sampled chunk is written"
            out.append(Difference(kind, name, detail + sides))
    return out


def _shared_data_vars(fps: list[Fingerprint]) -> list[str]:
    """Data variables every granule carries, in the first granule's order."""
    shared = _in_every([set(fp["data_vars"]) for fp in fps])
    return [name for name in fps[0]["data_vars"] if name in shared]


def _per_variable_differences(
    fps: list[Fingerprint], labels: list[str] | None = None
) -> list[Difference]:
    out: list[Difference] = []
    for name in _shared_data_vars(fps):
        entries = [fp["data_vars"][name] for fp in fps]
        dtypes = {e["dtype"] for e in entries}
        if len(dtypes) > 1:
            out.append(
                Difference(
                    DifferenceKind.DTYPE_DIFFERS,
                    name,
                    f"variable {name} has inconsistent dtype: {sorted(dtypes)}"
                    + _sides([e["dtype"] for e in entries], labels),
                )
            )
        dims_set = {tuple(e["dims"]) for e in entries}
        if len(dims_set) > 1:
            out.append(
                Difference(
                    DifferenceKind.DIMS_DIFFER,
                    name,
                    f"variable {name} has inconsistent dims: "
                    f"{sorted(str(d) for d in dims_set)}",
                )
            )
        codecs_set = {tuple(e["codecs"]) for e in entries}
        if len(codecs_set) > 1:
            out.append(
                Difference(
                    DifferenceKind.CODECS_DIFFER,
                    name,
                    f"variable {name} has inconsistent codecs: "
                    f"{sorted(str(c) for c in codecs_set)}"
                    + _sides([tuple(e["codecs"]) for e in entries], labels),
                )
            )
        elif all("codec_config" in e for e in entries):
            if len({e["codec_config"] for e in entries}) > 1:
                out.append(
                    Difference(
                        DifferenceKind.CODEC_PARAMETERS_DIFFER,
                        name,
                        f"variable {name} uses codecs {entries[0]['codecs']} "
                        "with different parameters"
                        + _sides([e["codec_config"] for e in entries], labels),
                    )
                )
        out.extend(_attribute_differences(name, entries, labels))
    return out


def _coord_attribute_differences(
    fps: list[Fingerprint], labels: list[str] | None = None
) -> list[Difference]:
    out: list[Difference] = []
    shared = _in_every([set(fp["coords"]) for fp in fps])
    for name in sorted(shared):
        out.extend(
            _attribute_differences(
                name, [fp["coords"][name] for fp in fps], labels, role="coordinate"
            )
        )
    return out


def _detect_concat_dim(
    fps: list[Fingerprint],
) -> tuple[CubabilityVerdict, str, str | None]:
    # A dimension some granules lack belongs to a variable they lack, which
    # VARIABLES_DIFFER already reports; it says nothing about the concat dim.
    all_dims = _in_every([set(fp["dims"]) for fp in fps])
    # Dims whose size varies are primary candidates for the concat dim.
    # Dims whose coord hash varies (but size is constant) are secondary: they
    # are only considered if no size-varying dim exists.
    size_varying: list[str] = []
    hash_only_varying: list[str] = []
    for d in all_dims:
        sizes = {fp["dims"].get(d) for fp in fps}
        # A coordinate some granules lack says nothing about whether the
        # granules that have it agree, so only present ones are compared.
        coord_hashes = {
            fp["coords"][d]["values_hash"] for fp in fps if d in fp["coords"]
        }
        if len(sizes) > 1:
            size_varying.append(d)
        elif len(coord_hashes) > 1:
            hash_only_varying.append(d)

    # Prefer size-varying dims as concat candidates.
    if size_varying:
        candidates = size_varying
    else:
        candidates = hash_only_varying

    if len(candidates) == 0:
        # Nothing varies: the granules share one layout and stack on a new
        # dimension. FEASIBLE with no concat dim is how the caller sees that.
        return CubabilityVerdict.FEASIBLE, "", None
    if len(candidates) > 1:
        return (
            CubabilityVerdict.INCONCLUSIVE,
            f"ambiguous concat dim: {sorted(candidates)}",
            None,
        )
    return CubabilityVerdict.FEASIBLE, "", candidates[0]


def _non_concat_dim_size_differences(
    fps: list[Fingerprint], concat_dim: str
) -> list[Difference]:
    out: list[Difference] = []
    all_dims = _in_every([set(fp["dims"]) for fp in fps]) - {concat_dim}
    for d in sorted(all_dims):
        sizes = {fp["dims"].get(d) for fp in fps}
        if len(sizes) > 1:
            out.append(
                Difference(
                    DifferenceKind.DIM_SIZE_DIFFERS,
                    d,
                    f"non-concat dim {d} size varies: "
                    f"{sorted(s for s in sizes if s is not None)}",
                )
            )
    return out


def _non_concat_coord_differences(
    fps: list[Fingerprint], concat_dim: str
) -> list[Difference]:
    out: list[Difference] = []
    coord_names = set().union(*(fp["coords"].keys() for fp in fps))
    for name in sorted(coord_names):
        samples = [fp["coords"].get(name) for fp in fps]
        if any(s is None for s in samples):
            continue  # missing on some granules; tolerate
        if concat_dim in samples[0].get("dims", []):  # type: ignore[union-attr]
            continue
        hashes = {s["values_hash"] for s in samples}  # type: ignore[index]
        if len(hashes) > 1:
            out.append(
                Difference(
                    DifferenceKind.COORD_VALUES_DIFFER,
                    name,
                    f"non-concat coord {name} differs across granules",
                )
            )
    return out


def _chunk_shape_differences(
    fps: list[Fingerprint],
    concat_dim: str | None,
    labels: list[str] | None = None,
) -> list[Difference]:
    """Variables whose chunk shape differs between granules, on any dimension.

    Along the concat dimension a difference matters as much as across it: a
    Zarr array has one chunk length per dimension.
    """
    out: list[Difference] = []
    for name in _shared_data_vars(fps):
        dims = fps[0]["data_vars"][name]["dims"]
        if len({tuple(fp["data_vars"][name]["dims"]) for fp in fps}) > 1:
            continue  # reported as DIMS_DIFFER; positions do not line up
        chunks_lists = [fp["data_vars"][name]["chunks"] for fp in fps]
        off_axis: list[str] = []
        on_axis: list[str] = []
        for i, d in enumerate(dims):
            vals = {c[i] for c in chunks_lists if i < len(c)}
            if len(vals) <= 1:
                continue
            if d == concat_dim:
                on_axis.append(
                    f"variable {name} chunk length differs along concat dim "
                    f"{d}: {sorted(vals)}"
                )
            else:
                off_axis.append(
                    f"variable {name} chunk shape incompatible on dim {d}: "
                    f"{sorted(vals)}"
                )
        sides = _sides([tuple(c) for c in chunks_lists], labels)
        # Two kinds because they need different things: a chunk shape that
        # changes off the join axis, and a chunk length that changes along it.
        for kind, parts in (
            (DifferenceKind.CHUNK_SHAPE_DIFFERS, off_axis),
            (DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS, on_axis),
        ):
            if parts:
                out.append(Difference(kind, name, "; ".join(parts) + sides))
    return out


def _latest_granule_index(fps: list[Fingerprint], concat_dim: str) -> int | None:
    """Index of the sampled granule that comes last along the concat dim."""
    ends: list[Any] = []
    for fp in fps:
        c = fp["coords"].get(concat_dim)
        if c is None or c["max"] is None:
            return None
        ends.append(c["max"])
    try:
        return max(range(len(fps)), key=lambda k: ends[k])
    except TypeError:
        return None


def _interior_partial_chunk_differences(
    fps: list[Fingerprint], concat_dim: str
) -> list[Difference]:
    """Variables where a granule's length is not a whole number of chunks.

    Only the record's final granule may end in a short chunk. The sampled
    granule that comes last is given the benefit of the doubt; where the
    sample's order is unknown, one such granule is.
    """
    out: list[Difference] = []
    latest = _latest_granule_index(fps, concat_dim)
    for name in _shared_data_vars(fps):
        entries = [fp["data_vars"][name] for fp in fps]
        dims = entries[0]["dims"]
        if concat_dim not in dims or len({tuple(e["dims"]) for e in entries}) > 1:
            continue
        axis = dims.index(concat_dim)
        if any(axis >= len(e["chunks"]) for e in entries):
            continue
        # Each granule is held to its own chunk length, so this still reports
        # when the chunk length also changes between granules.
        chunk_lengths = [e["chunks"][axis] for e in entries]
        if not all(isinstance(c, int) and c > 0 for c in chunk_lengths):
            continue
        partial = [
            (k, fp["dims"].get(concat_dim))
            for k, fp in enumerate(fps)
            if (fp["dims"].get(concat_dim) or 0) % chunk_lengths[k]
        ]
        if latest is not None:
            partial = [(k, size) for k, size in partial if k != latest]
        elif len(partial) < 2:
            partial = []
        if partial:
            sizes = sorted({size for _, size in partial if size is not None})
            out.append(
                Difference(
                    DifferenceKind.INTERIOR_PARTIAL_CHUNK,
                    name,
                    f"variable {name}: granule length {sizes} along {concat_dim} "
                    f"is not a multiple of chunk length "
                    f"{sorted(set(chunk_lengths))}",
                )
            )
    return out


def _coord_endpoint(val: Any, dtype: Any) -> Any:
    """Convert a coord endpoint to a JSON-native, orderable form based on dtype."""
    try:
        if np.issubdtype(dtype, np.datetime64):
            return np.datetime_as_string(val, unit="s")
        if np.issubdtype(dtype, np.integer):
            return int(val)
        if np.issubdtype(dtype, np.floating):
            return float(val)
    except (TypeError, ValueError):
        pass
    return str(val)


def _concat_coord_overlap_differences(
    fps: list[Fingerprint], concat_dim: str, labels: list[str] | None = None
) -> list[Difference]:
    """Check that the concat-dim coord ranges are monotonically non-overlapping.

    min/max are stored as native JSON values (ISO datetime strings, ints, floats,
    or strings) so Python's built-in comparison operators work directly.
    """
    out: list[Difference] = []
    ranges: list[tuple[str | int | float, str | int | float]] = []
    seen: dict[str, list[str]] = {}
    for k, fp in enumerate(fps):
        c = fp["coords"].get(concat_dim)
        if c is None or c["min"] is None or c["max"] is None:
            return []  # no coord data; skip
        # Granules with the very same coordinate values fill one slot twice.
        # That is its own, milder finding; each slot is compared once below.
        slot = seen.setdefault(c["values_hash"], [])
        slot.append(labels[k] if labels else f"granule {k + 1}")
        if c["values_hash"] and len(slot) > 1:
            continue
        # min/max are non-None here; the union still includes str|int|float.
        mn: str | int | float = c["min"]
        mx: str | int | float = c["max"]
        ranges.append((mn, mx))
    doubled = [g for h, g in seen.items() if h and len(g) > 1]
    if doubled:
        out.append(
            Difference(
                DifferenceKind.COINCIDENT_GRANULES,
                concat_dim,
                f"granules cover the same span along {concat_dim}: "
                + "; ".join(", ".join(g) for g in doubled),
            )
        )

    try:
        # Values within a single collection are always the same type (datetime string,
        # int, or float), so cross-type comparison won't occur in practice; the
        # except TypeError below handles any edge cases.
        ranges.sort(key=lambda r: cast(Any, r[0]))
        for (mn1, mx1), (mn2, mx2) in zip(ranges, ranges[1:]):
            if cast(Any, mx1) > cast(Any, mn2):
                out.append(
                    Difference(
                        DifferenceKind.CONCAT_COORD_OVERLAPS,
                        concat_dim,
                        f"concat coord {concat_dim} overlaps or reverses between "
                        f"{mn1}..{mx1} and {mn2}..{mx2}",
                    )
                )
                break
    except TypeError:
        # Mixed incompatible types; should not occur if extraction is consistent.
        pass
    return out


def check_cubability(
    fingerprints: list[Fingerprint], labels: list[str] | None = None
) -> CubabilityResult:
    """
    Compare a collection's per-granule fingerprints.

    Every check runs and every difference is kept, so the result says all the
    ways the granules disagree and not only the first. The verdict is
    `INCOMPATIBLE` when any difference would stop a combine with released
    tools; `reason` is the first of those.

    `labels` names the granules, one per fingerprint. When given, a
    difference's detail ends with which granules fall on each side of it.
    """
    if labels is not None and len(labels) != len(fingerprints):
        raise ValueError("labels must match fingerprints one to one")
    kept = [k for k, fp in enumerate(fingerprints) if fp]
    fps = [fingerprints[k] for k in kept]
    if labels is not None:
        labels = [labels[k] for k in kept]
    if len(fps) < 2:
        return CubabilityResult(
            CubabilityVerdict.INCONCLUSIVE, reason="fewer than 2 fingerprints"
        )

    differences: list[Difference] = []
    differences += _variable_set_differences(fps)
    differences += _per_variable_differences(fps, labels)
    differences += _coord_attribute_differences(fps, labels)

    concat_verdict, concat_reason, concat_dim = _detect_concat_dim(fps)
    # No dimension varies: the granules stack on a new one. Then the checks
    # that need a concat dim have nothing to find, and count as run.
    stacks = concat_dim is None and concat_verdict is CubabilityVerdict.FEASIBLE
    if stacks:
        differences.append(
            Difference(
                DifferenceKind.NEEDS_NEW_DIMENSION,
                "(new dimension)",
                "no dimension varies between the granules; they join along a new one",
            )
        )
    if concat_dim is not None:
        differences += _non_concat_dim_size_differences(fps, concat_dim)
        differences += _non_concat_coord_differences(fps, concat_dim)
    differences += _chunk_shape_differences(fps, concat_dim, labels)
    if concat_dim is not None:
        differences += _interior_partial_chunk_differences(fps, concat_dim)
        differences += _concat_coord_overlap_differences(fps, concat_dim, labels)

    checked = {
        DifferenceKind.VARIABLES_DIFFER,
        DifferenceKind.DTYPE_DIFFERS,
        DifferenceKind.DIMS_DIFFER,
        DifferenceKind.CODECS_DIFFER,
        DifferenceKind.CHUNK_SHAPE_DIFFERS,
    }
    if concat_dim is not None or stacks:
        checked.add(DifferenceKind.CONCAT_CHUNK_LENGTH_DIFFERS)
    if all("codec_config" in e for fp in fps for e in fp["data_vars"].values()) and any(
        fp["data_vars"] for fp in fps
    ):
        checked.add(DifferenceKind.CODEC_PARAMETERS_DIFFER)
    if _attributes_recorded(fps, "decode_attrs"):
        checked |= {
            DifferenceKind.TIME_ENCODING_DIFFERS,
            DifferenceKind.UNITS_DIFFER,
            DifferenceKind.PACKING_DIFFERS,
            DifferenceKind.MISSING_VALUE_MARKER_DIFFERS,
        }
    if _attributes_recorded(fps, "storage_fill_value"):
        checked |= {
            DifferenceKind.FILL_VALUE_DIFFERS,
            DifferenceKind.UNWRITTEN_CHUNK_FILL_DIFFERS,
        }
    if concat_dim is not None or stacks:
        checked |= {
            DifferenceKind.NEEDS_NEW_DIMENSION,
            DifferenceKind.DIM_SIZE_DIFFERS,
            DifferenceKind.COORD_VALUES_DIFFER,
            DifferenceKind.INTERIOR_PARTIAL_CHUNK,
            DifferenceKind.COINCIDENT_GRANULES,
            DifferenceKind.CONCAT_COORD_OVERLAPS,
        }

    blocking = [d for d in differences if not d.silent]
    if blocking:
        verdict, reason = CubabilityVerdict.INCOMPATIBLE, blocking[0].detail
    elif concat_dim is None and not stacks:
        verdict, reason = concat_verdict, concat_reason
    else:
        verdict, reason = CubabilityVerdict.FEASIBLE, ""

    return CubabilityResult(
        verdict,
        reason,
        concat_dim,
        differences=differences,
        remedy_tier=(
            hardest_tier(differences) if differences or concat_dim is not None else None
        ),
        kinds_checked=frozenset(checked),
    )

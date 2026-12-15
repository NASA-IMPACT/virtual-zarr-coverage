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
    - `PROTOTYPE`: the granules have been joined only with codecs and store
      features that are not in released Zarr, VirtualiZarr or Icechunk.
    - `NO_KNOWN_ROUTE`: no way to present the granules as one array without
      rewriting or reinterpreting the data is known to this survey.
    """

    NO_DIFFERENCE = "NO_DIFFERENCE"
    BUILD_OPTION = "BUILD_OPTION"
    PROTOTYPE = "PROTOTYPE"
    NO_KNOWN_ROUTE = "NO_KNOWN_ROUTE"


class DifferenceKind(StrEnum):
    """A way in which a collection's sampled granules disagree."""

    VARIABLES_DIFFER = "VARIABLES_DIFFER"
    DTYPE_DIFFERS = "DTYPE_DIFFERS"
    DIMS_DIFFER = "DIMS_DIFFER"
    CODECS_DIFFER = "CODECS_DIFFER"
    TIME_ENCODING_DIFFERS = "TIME_ENCODING_DIFFERS"
    UNITS_DIFFER = "UNITS_DIFFER"
    PACKING_DIFFERS = "PACKING_DIFFERS"
    FILL_VALUE_DIFFERS = "FILL_VALUE_DIFFERS"
    DIM_SIZE_DIFFERS = "DIM_SIZE_DIFFERS"
    COORD_VALUES_DIFFER = "COORD_VALUES_DIFFER"
    CHUNK_SHAPE_DIFFERS = "CHUNK_SHAPE_DIFFERS"
    INTERIOR_PARTIAL_CHUNK = "INTERIOR_PARTIAL_CHUNK"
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
    DifferenceKind.TIME_ENCODING_DIFFERS: (RemedyTier.BUILD_OPTION, True),
    DifferenceKind.UNITS_DIFFER: (RemedyTier.NO_KNOWN_ROUTE, True),
    DifferenceKind.PACKING_DIFFERS: (RemedyTier.PROTOTYPE, True),
    DifferenceKind.FILL_VALUE_DIFFERS: (RemedyTier.PROTOTYPE, True),
    DifferenceKind.DIM_SIZE_DIFFERS: (RemedyTier.NO_KNOWN_ROUTE, False),
    DifferenceKind.COORD_VALUES_DIFFER: (RemedyTier.NO_KNOWN_ROUTE, False),
    DifferenceKind.CHUNK_SHAPE_DIFFERS: (RemedyTier.PROTOTYPE, False),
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
    DifferenceKind.TIME_ENCODING_DIFFERS: (
        "Load the variable when building the store so each granule is decoded "
        "with its own units and calendar. Kept as virtual references, every "
        "granule is decoded with the first granule's."
    ),
    DifferenceKind.UNITS_DIFFER: (
        "The stored numbers mean different things in different granules; "
        "one array would mislabel some of them."
    ),
    DifferenceKind.PACKING_DIFFERS: (
        "One array applies one scale, offset and fill value to every chunk; "
        "joining needs them set per chunk, which only prototype codecs provide."
    ),
    DifferenceKind.FILL_VALUE_DIFFERS: (
        "One array has one fill value for chunks that were never written; "
        "it matters only where a granule leaves chunks unwritten, and then "
        "needs a per-chunk fill, which only prototype codecs provide."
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
        "A Zarr array has one regular chunk grid; joining needs a "
        "variable-chunk grid or virtual shards, both prototypes."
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
    the evidence in words.
    """

    kind: DifferenceKind
    subject: str
    detail: str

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
        fv = enc.get("_FillValue") or enc.get("fill_value")
        return repr(fv) if fv is not None else None

    def _storage_fill_value(var: Any) -> str | None:
        fv = getattr(_zarr_metadata(var), "fill_value", None)
        return _scalar_str(fv) if fv is not None else None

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
        )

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


def _attribute_differences(name: str, entries: list[Any]) -> list[Difference]:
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
                    f"{name} is encoded with different " + " and ".join(parts),
                )
            )
        elif len(units) > 1:
            out.append(
                Difference(
                    DifferenceKind.UNITS_DIFFER,
                    name,
                    f"{name} has different units: {sorted(str(u) for u in units)}",
                )
            )

        # An absent scale_factor decodes as 1 and an absent add_offset as 0.
        packing = {
            "scale_factor": {_as_float(a.get("scale_factor"), 1.0) for a in attrs},
            "add_offset": {_as_float(a.get("add_offset"), 0.0) for a in attrs},
            "_FillValue": {a.get("_FillValue") for a in attrs},
            "missing_value": {a.get("missing_value") for a in attrs},
        }
        differing = [
            f"{key} {sorted(str(v) for v in values)}"
            for key, values in packing.items()
            if len(values) > 1
        ]
        if differing:
            out.append(
                Difference(
                    DifferenceKind.PACKING_DIFFERS,
                    name,
                    f"{name} is packed differently: " + "; ".join(differing),
                )
            )

    if all("storage_fill_value" in e for e in entries):
        fills = {e["storage_fill_value"] for e in entries}
        if len(fills) > 1:
            out.append(
                Difference(
                    DifferenceKind.FILL_VALUE_DIFFERS,
                    name,
                    f"{name} has different stored fill values: "
                    f"{sorted(str(f) for f in fills)}",
                )
            )
    return out


def _shared_data_vars(fps: list[Fingerprint]) -> list[str]:
    """Data variables every granule carries, in the first granule's order."""
    shared = _in_every([set(fp["data_vars"]) for fp in fps])
    return [name for name in fps[0]["data_vars"] if name in shared]


def _per_variable_differences(fps: list[Fingerprint]) -> list[Difference]:
    out: list[Difference] = []
    for name in _shared_data_vars(fps):
        entries = [fp["data_vars"][name] for fp in fps]
        dtypes = {e["dtype"] for e in entries}
        if len(dtypes) > 1:
            out.append(
                Difference(
                    DifferenceKind.DTYPE_DIFFERS,
                    name,
                    f"variable {name} has inconsistent dtype: {sorted(dtypes)}",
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
                    f"{sorted(str(c) for c in codecs_set)}",
                )
            )
        out.extend(_attribute_differences(name, entries))
    return out


def _coord_attribute_differences(fps: list[Fingerprint]) -> list[Difference]:
    out: list[Difference] = []
    shared = _in_every([set(fp["coords"]) for fp in fps])
    for name in sorted(shared):
        out.extend(_attribute_differences(name, [fp["coords"][name] for fp in fps]))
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
        return (
            CubabilityVerdict.INCONCLUSIVE,
            "all granules identical; cannot identify concat dim",
            None,
        )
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
    fps: list[Fingerprint], concat_dim: str | None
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
        parts: list[str] = []
        for i, d in enumerate(dims):
            vals = {c[i] for c in chunks_lists if i < len(c)}
            if len(vals) <= 1:
                continue
            if d == concat_dim:
                parts.append(
                    f"variable {name} chunk length differs along concat dim "
                    f"{d}: {sorted(vals)}"
                )
            else:
                parts.append(
                    f"variable {name} chunk shape incompatible on dim {d}: "
                    f"{sorted(vals)}"
                )
        if parts:
            out.append(
                Difference(DifferenceKind.CHUNK_SHAPE_DIFFERS, name, "; ".join(parts))
            )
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
    fps: list[Fingerprint], concat_dim: str
) -> list[Difference]:
    """Check that the concat-dim coord ranges are monotonically non-overlapping.

    min/max are stored as native JSON values (ISO datetime strings, ints, floats,
    or strings) so Python's built-in comparison operators work directly.
    """
    ranges: list[tuple[str | int | float, str | int | float]] = []
    for fp in fps:
        c = fp["coords"].get(concat_dim)
        if c is None or c["min"] is None or c["max"] is None:
            return []  # no coord data; skip
        # min/max are non-None here; the union still includes str|int|float.
        mn: str | int | float = c["min"]
        mx: str | int | float = c["max"]
        ranges.append((mn, mx))

    try:
        # Values within a single collection are always the same type (datetime string,
        # int, or float), so cross-type comparison won't occur in practice; the
        # except TypeError below handles any edge cases.
        ranges.sort(key=lambda r: cast(Any, r[0]))
        for (mn1, mx1), (mn2, mx2) in zip(ranges, ranges[1:]):
            if cast(Any, mx1) > cast(Any, mn2):
                return [
                    Difference(
                        DifferenceKind.CONCAT_COORD_OVERLAPS,
                        concat_dim,
                        f"concat coord {concat_dim} overlaps or reverses between "
                        f"{mn1}..{mx1} and {mn2}..{mx2}",
                    )
                ]
    except TypeError:
        # Mixed incompatible types; should not occur if extraction is consistent.
        return []
    return []


def check_cubability(fingerprints: list[Fingerprint]) -> CubabilityResult:
    """
    Compare a collection's per-granule fingerprints.

    Every check runs and every difference is kept, so the result says all the
    ways the granules disagree and not only the first. The verdict is
    `INCOMPATIBLE` when any difference would stop a combine with released
    tools; `reason` is the first of those.
    """
    fps = [fp for fp in fingerprints if fp]
    if len(fps) < 2:
        return CubabilityResult(
            CubabilityVerdict.INCONCLUSIVE, reason="fewer than 2 fingerprints"
        )

    differences: list[Difference] = []
    differences += _variable_set_differences(fps)
    differences += _per_variable_differences(fps)
    differences += _coord_attribute_differences(fps)

    concat_verdict, concat_reason, concat_dim = _detect_concat_dim(fps)
    if concat_dim is not None:
        differences += _non_concat_dim_size_differences(fps, concat_dim)
        differences += _non_concat_coord_differences(fps, concat_dim)
    differences += _chunk_shape_differences(fps, concat_dim)
    if concat_dim is not None:
        differences += _interior_partial_chunk_differences(fps, concat_dim)
        differences += _concat_coord_overlap_differences(fps, concat_dim)

    checked = {
        DifferenceKind.VARIABLES_DIFFER,
        DifferenceKind.DTYPE_DIFFERS,
        DifferenceKind.DIMS_DIFFER,
        DifferenceKind.CODECS_DIFFER,
        DifferenceKind.CHUNK_SHAPE_DIFFERS,
    }
    if _attributes_recorded(fps, "decode_attrs"):
        checked |= {
            DifferenceKind.TIME_ENCODING_DIFFERS,
            DifferenceKind.UNITS_DIFFER,
            DifferenceKind.PACKING_DIFFERS,
        }
    if _attributes_recorded(fps, "storage_fill_value"):
        checked.add(DifferenceKind.FILL_VALUE_DIFFERS)
    if concat_dim is not None:
        checked |= {
            DifferenceKind.DIM_SIZE_DIFFERS,
            DifferenceKind.COORD_VALUES_DIFFER,
            DifferenceKind.INTERIOR_PARTIAL_CHUNK,
            DifferenceKind.CONCAT_COORD_OVERLAPS,
        }

    blocking = [d for d in differences if not d.silent]
    if blocking:
        verdict, reason = CubabilityVerdict.INCOMPATIBLE, blocking[0].detail
    elif concat_dim is None:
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

"""Attempt pipeline: Phase 3 (Parsability), Phase 4a (Datasetability), Phase 4b (Datatreeability)."""

from __future__ import annotations

import logging
import tempfile
import threading
import time
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq

from virtual_tiff import VirtualTIFF
from virtualizarr.parsers.dmrpp import DMRPPParser
from virtualizarr.parsers.fits import FITSParser
from virtualizarr.parsers.hdf import HDFParser
from virtualizarr.parsers.hdf4 import HDF4Parser
from virtualizarr.parsers.netcdf3 import NetCDF3Parser
from virtualizarr.parsers.zarr import ZarrParser

from vzc._config import (
    AccessMode,
    DEFAULT_OVERRIDES_PATH,
    DEFAULT_SHARD_SIZE,
    DEFAULT_TIMEOUT_S,
)
from vzc.core.formats import FormatFamily
from vzc.core.taxonomy import SKIPPED_BY_OVERRIDE
from vzc.core.types import PendingGranule
from vzc.pipeline._overrides import (
    CollectionOverride,
    OverrideRegistry,
    apply_to_dataset_call,
    apply_to_datatree_call,
)
from vzc.pipeline._stores import (
    AuthUnavailable,
    ReadOnlyCacheStore,
    StoreCache,
    s3_archive_status,
)
from vzc.state._io import SurveyState

_LOG = logging.getLogger(__name__)


class ConsecutiveForbiddenError(RuntimeError):
    """Too many consecutive 403s in direct mode — almost always out-of-region compute.

    Raised (not ``SystemExit``, so library callers stay in control) by the
    attempt loop; the CLI converts it to a nonzero exit with the message.
    """


@dataclass
class AttemptResult:
    """One row of the append-only per-attempt Parquet log.

    Records independent outcomes for Phase 3 (Parsability), Phase 4a
    (Datasetability), and Phase 4b (Datatreeability) of a single granule
    attempt, plus identifying fields (collection, granule, DAAC, format family)
    and, on success, the fingerprint used by the Cubability phase.

    `dataset_success` and `datatree_success` are `None` when the respective
    phase was not attempted — either because parsing failed (error fields all
    `None`) or because a collection override skipped it (`*_error_type` set
    to `SKIPPED_BY_OVERRIDE`).  `success` is `True` when parse succeeded AND
    at least one of dataset or datatree succeeded.
    """

    collection_concept_id: str | None = None
    granule_concept_id: str | None = None
    daac: str | None = None
    format_family: str | None = None
    parser: str | None = None
    attempted_at: datetime | None = None

    # Phase 3: Parsability
    parse_success: bool = False
    parse_error_type: str | None = None
    parse_error_message: str | None = None
    parse_error_traceback: str | None = None
    parse_duration_s: float = 0.0

    # Phase 4a: Datasetability (None = not attempted because parse failed)
    dataset_success: bool | None = None
    dataset_error_type: str | None = None
    dataset_error_message: str | None = None
    dataset_error_traceback: str | None = None
    dataset_duration_s: float = 0.0

    # Phase 4b: Datatreeability (None = not attempted because parse failed)
    datatree_success: bool | None = None
    datatree_error_type: str | None = None
    datatree_error_message: str | None = None
    datatree_error_traceback: str | None = None
    datatree_duration_s: float = 0.0

    # Overall
    success: bool = False  # parse_success AND (dataset_success OR datatree_success)
    override_applied: bool = False
    timed_out: bool = False
    timed_out_phase: str | None = (
        None  # "parse", "dataset", "datatree", or "fingerprint"
    )
    duration_s: float = 0.0
    fingerprint: str | None = None

    # Read validation (None = not run). ``read_checked`` is False when it was
    # asked for and could not run; ``read_error`` then says why.
    read_checked: bool | None = None
    read_equal: int | None = None
    read_different: int | None = None
    read_skipped: int | None = None
    read_different_variables: str | None = None
    read_error: str | None = None


# Families whose parser opens the file with fsspec instead of reading through
# the object-store registry. They are handed a local path in external mode
# and fsspec credentials in direct mode.
FSSPEC_FAMILIES = frozenset({FormatFamily.HDF4})


class EmptyDataset(Exception):
    """The granule opened as a Dataset holding no variables at all."""


class EmptyDataTree(Exception):
    """The granule opened as a DataTree in which no group holds a variable."""


def dispatch_parser(
    family: FormatFamily,
    kwargs: Mapping[str, Any] | None = None,
    fsspec_storage_options: Mapping[str, Any] | None = None,
) -> Any | None:
    """Return a freshly-instantiated VirtualiZarr parser, or None if unsupported.

    `fsspec_storage_options` are passed on to parsers that open the file with
    fsspec (see ``FSSPEC_FAMILIES``) and ignored by the rest.
    """
    kw = dict(kwargs or {})
    if family in (FormatFamily.NETCDF4, FormatFamily.HDF5):
        return HDFParser(**kw)
    if family is FormatFamily.HDF4:
        # VirtualiZarr's HDF4 parser drives kerchunk's HDF4 decoder. It is
        # new and has been exercised on few products, so a failure here is
        # usually a gap in the parser, and is reported as one.
        if fsspec_storage_options and "reader_options" not in kw:
            kw["reader_options"] = {"storage_options": dict(fsspec_storage_options)}
        return HDF4Parser(**kw)
    if family is FormatFamily.NETCDF3:
        return NetCDF3Parser(**kw)
    if family is FormatFamily.DMRPP:
        return DMRPPParser(**kw)
    if family is FormatFamily.FITS:
        return FITSParser(**kw)
    if family is FormatFamily.ZARR:
        return ZarrParser(**kw)
    if family is FormatFamily.GEOTIFF:
        # A cloud-optimized GeoTIFF holds reduced-resolution overviews beside
        # the image. Read together they share dimension names at different
        # sizes, and neither a Dataset nor a DataTree opens. The image is the
        # data, so read it alone unless an override asks otherwise.
        kw.setdefault("ifd", 0)
        return VirtualTIFF(**kw)
    return None


def _has_no_variables(opened: Any) -> bool:
    """True for an xarray Dataset or DataTree that holds no variable anywhere.

    A parser can return a store with nothing in it without raising (the HDF4
    parser does for some products). Counting that as a pass would report an
    unreadable collection as readable.
    """
    import xarray as xr

    if isinstance(opened, xr.DataTree):
        return not any(len(node.variables) for node in opened.subtree)
    if isinstance(opened, xr.Dataset):
        return len(opened.variables) == 0
    return False


def _build_registry(store: Any, url: str) -> Any:
    """Build an ObjectStoreRegistry pointing the URL's scheme+bucket at `store`."""
    from urllib.parse import urlparse

    from obspec_utils.registry import ObjectStoreRegistry

    parsed = urlparse(url)
    scheme = parsed.scheme or "s3"
    bucket = parsed.netloc
    return ObjectStoreRegistry({f"{scheme}://{bucket}": store})


def _truncate(s: str, limit: int) -> str:
    return s if len(s) <= limit else s[:limit] + "...[truncated]"


@dataclass(frozen=True)
class GranuleInfo:
    """Survey-side identifying fields for one granule.

    Used as the input bundle for :class:`SingleGranuleAttempt`. ``provider``
    is needed when the caller wants the attempt to construct its own store
    via a :class:`StoreCache`; pass-through callers that already have a store
    can leave it ``None``.
    """

    url: str
    family: FormatFamily
    collection_concept_id: str | None = None
    granule_concept_id: str | None = None
    daac: str | None = None
    provider: str | None = None
    # The collection's own S3 credentials endpoint; see s3_credentials_endpoint().
    s3_credentials_endpoint: str | None = None


@dataclass(frozen=True)
class SingleGranuleAttempt:
    """One single-granule attempt: the shared core for survey, probe, repro.

    ``run()`` delegates to :func:`attempt_one`. Either ``store`` or ``cache``
    must be set: ``store`` skips store construction (the caller built one),
    ``cache`` uses :class:`StoreCache` to fetch credentials and (optionally)
    cache bytes on disk.

    The dataclass shape exists so the survey, the ``probe`` diagnostic, and
    ``repro`` reproduction scripts can hand the same input bundle to the
    same code path. When ``attempt.py`` changes (e.g., the timeout discipline,
    fingerprint extraction, override application), all three follow.
    """

    granule: "GranuleInfo"
    override: "CollectionOverride | None" = None
    timeout_s: float = DEFAULT_TIMEOUT_S
    store: Any = None
    cache: "StoreCache | None" = None
    # Also read the granule back through the virtual store and compare it
    # with the cached file. Needs a cache-backed store (``--access external``).
    read_check: bool = False

    def run(self) -> "AttemptResult":
        store = self.store
        if store is None:
            if self.cache is None:
                raise ValueError(
                    "SingleGranuleAttempt: either `store` or `cache` must be set"
                )
            if not self.granule.provider:
                raise ValueError(
                    "SingleGranuleAttempt: granule.provider is required to "
                    "construct a store via cache"
                )
            # The endpoint is passed only when known, so a cache that predates
            # it (and test doubles) keep working.
            endpoint = (
                {"credentials_endpoint": self.granule.s3_credentials_endpoint}
                if self.granule.s3_credentials_endpoint
                else {}
            )
            store = self.cache.get_store(
                provider=self.granule.provider, url=self.granule.url, **endpoint
            )

        # External mode: short-circuit when the granule isn't in the cache.
        # Without this preflight, the parser feeds a missing file to
        # h5py/async-tiff and the resulting FileNotFoundError gets mangled
        # across the C/Python boundary into an opaque SystemError ("returned
        # a result with an exception set"), masking what is really an
        # operator precondition: prefetch wasn't run for this URL.
        if isinstance(store, ReadOnlyCacheStore):
            from urllib.parse import urlparse

            path = urlparse(self.granule.url).path.lstrip("/")
            if not store.is_cached(path):
                return AttemptResult(
                    collection_concept_id=self.granule.collection_concept_id,
                    granule_concept_id=self.granule.granule_concept_id,
                    daac=self.granule.daac,
                    format_family=self.granule.family.value,
                    parse_error_type="NotPrefetched",
                    parse_error_message=(
                        f"granule not in cache: {self.granule.url} — "
                        "run `vzc prefetch` first."
                    ),
                    attempted_at=datetime.now(timezone.utc),
                )

        # S3 credentials in the form fsspec and botocore take: for the archive
        # check below, and for parsers that open files with fsspec. None
        # outside direct mode, and for cache doubles that predate this.
        fsspec_storage_options: dict[str, str] | None = None
        offers_credentials = getattr(self.cache, "fsspec_s3_options", None)
        if offers_credentials is not None and self.granule.provider:
            try:
                fsspec_storage_options = offers_credentials(
                    self.granule.provider,
                    url=self.granule.url,
                    **(
                        {"credentials_endpoint": self.granule.s3_credentials_endpoint}
                        if self.granule.s3_credentials_endpoint
                        else {}
                    ),
                )
            except Exception:
                # A parser that needs them cannot go on without them. For
                # the rest they only serve the archive check, which is
                # best-effort; the store already has what it needs to read.
                if self.granule.family in FSSPEC_FAMILIES:
                    raise

        # An object in an S3 archive tier cannot be read until it is restored.
        # Ask with a HEAD request first, which does not count as access, and
        # record the granule as unread instead of failing on it.
        archived = s3_archive_status(self.granule.url, fsspec_storage_options)
        if archived:
            return AttemptResult(
                collection_concept_id=self.granule.collection_concept_id,
                granule_concept_id=self.granule.granule_concept_id,
                daac=self.granule.daac,
                format_family=self.granule.family.value,
                parse_error_type="ArchivedObject",
                parse_error_message=(
                    f"object is in the {archived} tier of S3 Intelligent-Tiering "
                    "and has to be restored before it can be read"
                ),
                attempted_at=datetime.now(timezone.utc),
            )
        if self.granule.family not in FSSPEC_FAMILIES:
            fsspec_storage_options = None

        read_check_path: Path | None = None
        if self.read_check and isinstance(store, ReadOnlyCacheStore):
            from urllib.parse import urlparse

            read_check_path = store.cached_file(
                urlparse(self.granule.url).path.lstrip("/")
            )

        return attempt_one(
            url=self.granule.url,
            family=self.granule.family,
            store=store,
            timeout_s=int(self.timeout_s),
            collection_concept_id=self.granule.collection_concept_id,
            granule_concept_id=self.granule.granule_concept_id,
            daac=self.granule.daac,
            override=self.override,
            read_check_path=read_check_path,
            fsspec_storage_options=fsspec_storage_options,
        )


# Daemon workers orphaned by timeouts, kept for leak accounting. Each is
# typically parked on network I/O with no way to cancel it from Python; a
# systematically slow DAAC can pile these up within one run, so every new
# leak logs how many stragglers are still alive.
_leaked_workers: list[threading.Thread] = []


def _note_leaked_worker(thread: threading.Thread, url: str) -> None:
    _leaked_workers[:] = [t for t in _leaked_workers if t.is_alive()]
    _leaked_workers.append(thread)
    _LOG.warning(
        "timeout leaked a worker thread (stuck on %s); "
        "%d leaked worker thread(s) still alive in this process",
        url,
        len(_leaked_workers),
    )


def attempt_one(
    *,
    url: str,
    family: FormatFamily,
    store: Any,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    collection_concept_id: str | None = None,
    granule_concept_id: str | None = None,
    daac: str | None = None,
    override: CollectionOverride | None = None,
    read_check_path: Path | None = None,
    fsspec_storage_options: Mapping[str, Any] | None = None,
) -> AttemptResult:
    """Try to open one granule through both phases. Always returns a result; never raises.

    With `read_check_path` (a local copy of the granule), a granule that
    parses is also read back through the virtual store and compared with that
    file; see :mod:`vzc.pipeline._readcheck`. HDF5 and netCDF-4 only.
    """
    ov = override or CollectionOverride()
    result = AttemptResult(
        collection_concept_id=collection_concept_id,
        granule_concept_id=granule_concept_id,
        daac=daac,
        format_family=family.value,
        attempted_at=datetime.now(timezone.utc),
        override_applied=not ov.is_empty(),
    )

    parser = dispatch_parser(
        family,
        kwargs=ov.parser_kwargs,
        fsspec_storage_options=fsspec_storage_options,
    )
    if parser is None:
        result.parse_error_type = "NoParserAvailable"
        result.parse_error_message = (
            f"No VirtualiZarr parser registered for {family.value}"
        )
        return result

    result.parser = type(parser).__name__
    scratch: tempfile.TemporaryDirectory[str] | None = None
    if family in FSSPEC_FAMILIES:
        # These parsers open the file with fsspec and read it in many small
        # requests. They are given a local file instead: the cached one in
        # external mode, or a copy fetched whole from the live store. In
        # region the whole-file fetch takes about a second, where parsing
        # one MOD09GA granule through S3 took 54 s and another passed 180 s.
        # The references the parser writes are then local paths, which is
        # all the survey needs from them.
        from urllib.parse import urlparse

        from obstore.store import LocalStore

        path = urlparse(url).path.lstrip("/")
        if isinstance(store, ReadOnlyCacheStore):
            local = store.cached_file(path)
        else:
            scratch = tempfile.TemporaryDirectory(prefix="vzc-")
            local = Path(scratch.name) / (Path(path).name or "granule")
            try:
                with local.open("wb") as f:
                    for chunk in store.get(path).stream(min_chunk_size=8 * 1024 * 1024):
                        f.write(bytes(chunk))
            except BaseException as exc:
                scratch.cleanup()
                result.parse_error_type = type(exc).__name__
                result.parse_error_message = _truncate(str(exc), 2048)
                result.parse_error_traceback = _truncate(traceback.format_exc(), 4096)
                return result
        url = local.as_uri()
        store = LocalStore(prefix=str(local.parent))
    registry = _build_registry(store, url)

    # Worker-private result: the daemon thread writes phase outcomes here, not
    # into `result`. The main thread merges a phase's fields into `result` only
    # after that phase's event has fired (`Event.wait` establishes
    # happens-before), so a worker that outlives the timeout can never mutate
    # the row after it has been handed to the ResultWriter.
    wres = AttemptResult()
    manifest_ref: list = []
    dataset_ref: list = []
    datatree_ref: list = []

    # One event per phase; set by the worker as each phase completes
    # (whether by success, exception, or early-exit).
    parse_done = threading.Event()
    dataset_done = threading.Event()
    datatree_done = threading.Event()
    fingerprint_done = threading.Event()

    def _runner() -> None:
        # The three phase blocks below catch `BaseException` (not `Exception`)
        # so the per-phase event still fires and the result row still gets
        # populated when a parser raises something exotic (e.g. `SystemExit`
        # from a misbehaving third-party library). Do not narrow to
        # `Exception` without replacing this safety net.
        #
        # This does NOT suppress user interrupts: `KeyboardInterrupt` is
        # delivered to the main thread, not this daemon worker, and the
        # `event.wait` loop below remains interruptible.

        # Phase 3: Parsability
        try:
            t = time.monotonic()
            ms = parser(url=url, registry=registry)
            wres.parse_duration_s = time.monotonic() - t
            manifest_ref.append(ms)
            wres.parse_success = True
        except BaseException as exc:
            tb_str = _truncate(traceback.format_exc(), 4096)
            wres.parse_error_type = type(exc).__name__
            wres.parse_error_message = _truncate(str(exc), 2048)
            wres.parse_error_traceback = tb_str
        finally:
            parse_done.set()

        if not wres.parse_success:
            dataset_done.set()
            datatree_done.set()
            fingerprint_done.set()
            return

        # Phase 4a: Datasetability
        if ov.skip_dataset:
            wres.dataset_success = None  # not attempted
            wres.dataset_error_type = SKIPPED_BY_OVERRIDE
            wres.dataset_error_message = "phase skipped by collection override"
            dataset_done.set()
        else:
            try:
                t = time.monotonic()
                ds = apply_to_dataset_call(manifest_ref[0], ov.dataset_kwargs)
                if _has_no_variables(ds):
                    raise EmptyDataset("the file opened with no variables")
                wres.dataset_duration_s = time.monotonic() - t
                dataset_ref.append(ds)
                wres.dataset_success = True
            except BaseException as exc:
                tb_str = _truncate(traceback.format_exc(), 4096)
                wres.dataset_success = False
                wres.dataset_error_type = type(exc).__name__
                wres.dataset_error_message = _truncate(str(exc), 2048)
                wres.dataset_error_traceback = tb_str
            finally:
                dataset_done.set()

        # Phase 4b: Datatreeability
        if ov.skip_datatree:
            wres.datatree_success = None  # not attempted
            wres.datatree_error_type = SKIPPED_BY_OVERRIDE
            wres.datatree_error_message = "phase skipped by collection override"
            datatree_done.set()
        else:
            try:
                t = time.monotonic()
                dt = apply_to_datatree_call(manifest_ref[0], ov.datatree_kwargs)
                if _has_no_variables(dt):
                    raise EmptyDataTree("no group holds a variable")
                wres.datatree_duration_s = time.monotonic() - t
                datatree_ref.append(dt)
                wres.datatree_success = True
            except BaseException as exc:
                tb_str = _truncate(traceback.format_exc(), 4096)
                wres.datatree_success = False
                wres.datatree_error_type = type(exc).__name__
                wres.datatree_error_message = _truncate(str(exc), 2048)
                wres.datatree_error_traceback = tb_str
            finally:
                datatree_done.set()

        # Fingerprint (feeds the Cubability phase): best-effort, but inside
        # the budget — extract_fingerprint loads coordinate values through
        # the store, which is live S3 I/O in direct mode and must not run
        # unbounded on the main thread after the timeout loop.
        try:
            if wres.dataset_success is True and dataset_ref:
                from vzc.pipeline._cubability import (
                    extract_fingerprint,
                    fingerprint_to_json,
                )

                wres.fingerprint = fingerprint_to_json(
                    extract_fingerprint(dataset_ref[0])
                )
        except BaseException as exc:
            # Don't fail the attempt, but make the failure visible so a
            # regression in extract_fingerprint can't silently disable the
            # cubability phase.
            _LOG.warning(
                "fingerprint extraction failed for %s: %s: %s",
                granule_concept_id,
                type(exc).__name__,
                exc,
            )
        finally:
            fingerprint_done.set()

    # Daemon thread: if the worker hangs on a blocking I/O call we still want
    # the interpreter to exit cleanly once the outer process is done.
    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()

    t0 = time.monotonic()
    deadline = t0 + timeout_s
    # timeout_s is the total budget across all phases (fingerprint included),
    # not a per-phase cap. Each event.wait gets the remaining budget so a
    # single granule can't consume a multiple of timeout_s of wall time.
    phase_completed: dict[str, bool] = {}
    for phase_name, event in [
        ("parse", parse_done),
        ("dataset", dataset_done),
        ("datatree", datatree_done),
        ("fingerprint", fingerprint_done),
    ]:
        remaining = deadline - time.monotonic()
        phase_completed[phase_name] = remaining > 0 and event.wait(timeout=remaining)
        if not phase_completed[phase_name]:
            elapsed = time.monotonic() - t0
            result.timed_out = True
            result.timed_out_phase = phase_name
            msg = (
                f"{phase_name} did not complete within {timeout_s}s "
                f"overall budget (elapsed {elapsed:.1f}s)"
            )
            if phase_name == "parse":
                result.parse_error_type = "TimeoutError"
                result.parse_error_message = msg
            elif phase_name == "dataset":
                result.dataset_success = False
                result.dataset_error_type = "TimeoutError"
                result.dataset_error_message = msg
            elif phase_name == "datatree":
                result.datatree_success = False
                result.datatree_error_type = "TimeoutError"
                result.datatree_error_message = msg
            # "fingerprint": all survey phases completed; timed_out_phase
            # records what hung and the row simply carries no fingerprint.
            break

    # Merge completed phases from the worker-private result. The timed-out
    # phase (and any phase after it) is deliberately not merged: the timeout
    # verdict above stands even if the worker finished the phase a moment
    # after the deadline, and `wres` may still be mutating.
    for prefix in ("parse", "dataset", "datatree"):
        if not phase_completed.get(prefix):
            continue
        for suffix in (
            "success",
            "error_type",
            "error_message",
            "error_traceback",
            "duration_s",
        ):
            field = f"{prefix}_{suffix}"
            setattr(result, field, getattr(wres, field))
    if phase_completed.get("fingerprint"):
        result.fingerprint = wres.fingerprint

    result.duration_s = time.monotonic() - t0

    # Compute overall success: parse AND at least one of dataset/datatree succeeded.
    if result.parse_success and (
        result.dataset_success is True or result.datatree_success is True
    ):
        result.success = True

    if result.timed_out and thread.is_alive():
        _note_leaked_worker(thread, url)

    if (
        read_check_path is not None
        and manifest_ref
        and family in (FormatFamily.NETCDF4, FormatFamily.HDF5)
    ):
        try:
            from vzc.pipeline._readcheck import compare_with_source

            check = compare_with_source(
                manifest_ref[0],
                read_check_path,
                group=cast("str | None", ov.parser_kwargs.get("group")),
            )
            result.read_checked = True
            result.read_equal = check.equal
            result.read_different = check.different
            result.read_skipped = check.skipped
            result.read_different_variables = (
                ", ".join(check.different_variables[:20]) or None
            )
        except Exception as exc:
            result.read_checked = False
            result.read_error = _truncate(f"{type(exc).__name__}: {exc}", 2048)

    if scratch is not None:
        scratch.cleanup()
    return result


_SCHEMA_FIELDS: dict[str, pa.DataType] = {
    "collection_concept_id": pa.string(),
    "granule_concept_id": pa.string(),
    "daac": pa.string(),
    "format_family": pa.string(),
    "parser": pa.string(),
    "attempted_at": pa.timestamp("us", tz="UTC"),
    "parse_success": pa.bool_(),
    "parse_error_type": pa.string(),
    "parse_error_message": pa.string(),
    "parse_error_traceback": pa.string(),
    "parse_duration_s": pa.float64(),
    "dataset_success": pa.bool_(),  # nullable
    "dataset_error_type": pa.string(),
    "dataset_error_message": pa.string(),
    "dataset_error_traceback": pa.string(),
    "dataset_duration_s": pa.float64(),
    "datatree_success": pa.bool_(),  # nullable
    "datatree_error_type": pa.string(),
    "datatree_error_message": pa.string(),
    "datatree_error_traceback": pa.string(),
    "datatree_duration_s": pa.float64(),
    "success": pa.bool_(),
    "override_applied": pa.bool_(),
    "timed_out": pa.bool_(),
    "timed_out_phase": pa.string(),
    "duration_s": pa.float64(),
    "fingerprint": pa.string(),
    "read_checked": pa.bool_(),  # nullable
    "read_equal": pa.int64(),
    "read_different": pa.int64(),
    "read_skipped": pa.int64(),
    "read_different_variables": pa.string(),
    "read_error": pa.string(),
}
_SCHEMA = pa.schema(_SCHEMA_FIELDS)


class ResultWriter:
    """Append-only, DAAC-partitioned Parquet writer. Rotates shards every `shard_size` rows."""

    def __init__(self, base_dir: Path, shard_size: int = DEFAULT_SHARD_SIZE):
        self.base_dir = Path(base_dir)
        self.shard_size = shard_size
        self._buffers: dict[str, list[AttemptResult]] = {}
        self._shard_index: dict[str, int] = {}

    def _shard_path(self, daac: str) -> Path:
        idx = self._shard_index.get(daac, 0)
        d = self.base_dir / f"DAAC={daac}"
        d.mkdir(parents=True, exist_ok=True)
        while (d / f"part-{idx:04d}.parquet").exists():
            idx += 1
        self._shard_index[daac] = idx
        return d / f"part-{idx:04d}.parquet"

    def append(self, r: AttemptResult) -> None:
        """Buffer a result. Flushes a new shard once the buffer hits `shard_size`."""
        daac = r.daac or "UNKNOWN"
        self._buffers.setdefault(daac, []).append(r)
        if len(self._buffers[daac]) >= self.shard_size:
            self._flush(daac)

    def _flush(self, daac: str) -> None:
        buf = self._buffers.get(daac)
        if not buf:
            return
        cols: dict[str, list] = {field.name: [] for field in _SCHEMA}
        for r in buf:
            cols["collection_concept_id"].append(r.collection_concept_id)
            cols["granule_concept_id"].append(r.granule_concept_id)
            cols["daac"].append(r.daac)
            cols["format_family"].append(r.format_family)
            cols["parser"].append(r.parser)
            cols["attempted_at"].append(r.attempted_at)
            cols["parse_success"].append(r.parse_success)
            cols["parse_error_type"].append(r.parse_error_type)
            cols["parse_error_message"].append(r.parse_error_message)
            cols["parse_error_traceback"].append(r.parse_error_traceback)
            cols["parse_duration_s"].append(r.parse_duration_s)
            cols["dataset_success"].append(r.dataset_success)
            cols["dataset_error_type"].append(r.dataset_error_type)
            cols["dataset_error_message"].append(r.dataset_error_message)
            cols["dataset_error_traceback"].append(r.dataset_error_traceback)
            cols["dataset_duration_s"].append(r.dataset_duration_s)
            cols["datatree_success"].append(r.datatree_success)
            cols["datatree_error_type"].append(r.datatree_error_type)
            cols["datatree_error_message"].append(r.datatree_error_message)
            cols["datatree_error_traceback"].append(r.datatree_error_traceback)
            cols["datatree_duration_s"].append(r.datatree_duration_s)
            cols["success"].append(r.success)
            cols["override_applied"].append(r.override_applied)
            cols["timed_out"].append(r.timed_out)
            cols["timed_out_phase"].append(r.timed_out_phase)
            cols["duration_s"].append(r.duration_s)
            cols["fingerprint"].append(r.fingerprint)
            cols["read_checked"].append(r.read_checked)
            cols["read_equal"].append(r.read_equal)
            cols["read_different"].append(r.read_different)
            cols["read_skipped"].append(r.read_skipped)
            cols["read_different_variables"].append(r.read_different_variables)
            cols["read_error"].append(r.read_error)
        pq.write_table(pa.table(cols, schema=_SCHEMA), self._shard_path(daac))
        self._shard_index[daac] = self._shard_index.get(daac, 0) + 1
        self._buffers[daac] = []

    def close(self) -> None:
        """Flush every DAAC's remaining buffered rows to a final shard."""
        for daac in list(self._buffers.keys()):
            self._flush(daac)


_HDF5_FAMILIES = {FormatFamily.NETCDF4, FormatFamily.HDF5}


def _family_for(collection_family: str | None, url: str | None) -> str | None:
    """The format family to parse a sampled file as.

    Normally the collection's. When the file's own extension names a
    different kind of format, the file wins: a collection can declare one
    format and keep its data in another (OPERA RTC declares HDF5 and holds
    its imagery in GeoTIFFs). netCDF-4 and HDF5 are one kind, so a ``.h5``
    file in a netCDF-4 collection changes nothing.
    """
    from vzc.core.formats import classify_format

    by_extension = classify_format(None, url) if url else None
    if by_extension is None or collection_family is None:
        return collection_family
    try:
        declared = FormatFamily(collection_family)
    except ValueError:
        return collection_family
    if by_extension is declared or (
        by_extension in _HDF5_FAMILIES and declared in _HDF5_FAMILIES
    ):
        return collection_family
    return by_extension.value


def s3_credentials_endpoint(collection: Any) -> str | None:
    """The collection's own S3 credentials endpoint.

    CMR's ``DirectDistributionInformation.S3CredentialsAPIEndpoint`` names
    where temporary credentials for the collection's bucket are issued. It is
    per collection, not per provider. ``discover`` keeps it on the collection
    row; state written before it did still has the CMR record to read it
    from. Returns ``None`` when there is none or it is not an HTTPS URL; the
    caller then falls back to the provider's default.
    """
    from vzc.cmr._discover import _s3_credentials_endpoint

    kept = getattr(collection, "s3_credentials_endpoint", None)
    if kept:
        return kept
    record = getattr(collection, "umm_json", None) or {}
    return _s3_credentials_endpoint(record.get("umm") or {})


def _pending_attempts(
    state: "SurveyState",
    access: AccessMode,
    results_dir: Path,
) -> list[PendingGranule]:
    """Return granule rows that have no Parquet result yet, projected as PendingGranule.

    Joins :class:`SurveyState` granules with their collection's daac, provider,
    and format_family, filters out collections with a non-empty ``skip_reason``,
    and excludes pairs already present in the Parquet log under ``results_dir``.
    """
    from vzc.state._io import pending_granules

    pending = pending_granules(state, results_dir)
    coll_by_id = state.collections_by_id()
    out: list[PendingGranule] = []
    for g in pending:
        coll = coll_by_id[g.collection_concept_id]
        data_url = g.url_for(access)
        out.append(
            PendingGranule(
                collection_concept_id=g.collection_concept_id,
                granule_concept_id=g.granule_concept_id,
                data_url=data_url,
                daac=coll.daac,
                provider=coll.provider,
                format_family=_family_for(coll.format_family, data_url),
                s3_credentials_endpoint=s3_credentials_endpoint(coll),
            )
        )
    return out


def attempt(
    *,
    access: AccessMode = "direct",
    timeout_s: int = DEFAULT_TIMEOUT_S,
    read_check: bool = False,
) -> int:
    """Attempt every pending granule. Returns count attempted in this call.

    With ``read_check=True`` each granule that parses is also read back
    through the virtual store and compared with the cached file; this needs
    ``access="external"``, the only mode with the granule on disk.

    Reads ``output/state.json`` and ``output/results/`` (relative to cwd).
    With ``access="external"``, reads granule bytes from the cache at
    ``VZC_CACHE_DIR`` (default ``~/.cache/virtual-zarr-coverage``)
    and fails fast on miss — run ``prefetch`` first. With ``access="direct"``
    the cache is unused (in-region S3 is fast and free).
    """
    from vzc._config import (
        DEFAULT_RESULTS,
        DEFAULT_STATE_PATH,
        cache_dir as _cache_dir,
    )
    from vzc.state._io import load_state

    state = load_state(DEFAULT_STATE_PATH)
    return _run_attempt(
        state,
        access=access,
        timeout_s=timeout_s,
        results_dir=DEFAULT_RESULTS,
        cache_dir=_cache_dir() if access == "external" else None,
        read_check=read_check,
    )


def _run_attempt(
    state: "SurveyState",
    *,
    access: AccessMode,
    timeout_s: int,
    results_dir: Path,
    cache_dir: Path | None,
    shard_size: int = DEFAULT_SHARD_SIZE,
    overrides_path: Path | str = DEFAULT_OVERRIDES_PATH,
    skip_override_validation: bool = False,
    read_check: bool = False,
) -> int:
    """Run the attempt loop against an explicit state + paths.

    Used by :func:`attempt` (with state loaded from ``output/state.json``)
    and by :func:`vzc.snapshot.run` (with state loaded from a
    locked-sample JSON, results pinned under ``output/snapshots/<slug>/``).
    """
    results_dir = Path(results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)

    if access == "external" and cache_dir is None:
        raise ValueError("access='external' requires cache_dir; run prefetch first.")
    if read_check and access != "external":
        raise ValueError(
            "read_check compares against the cached granule, so it needs "
            "--access external (run prefetch first)."
        )

    override_registry = OverrideRegistry.from_toml(overrides_path)
    format_for: dict[str, FormatFamily] = {}
    for c in state.collections:
        if c.format_family is None:
            continue
        try:
            format_for[c.concept_id] = FormatFamily(c.format_family)
        except ValueError:
            continue
    if not skip_override_validation:
        override_registry.validate(format_for=format_for)

    pending = _pending_attempts(state, access, results_dir)

    writer = ResultWriter(results_dir, shard_size=shard_size)
    cache = StoreCache(access=access, cache_dir=cache_dir)

    from vzc.core.taxonomy import Bucket, classify

    consecutive_forbidden = 0
    FORBIDDEN_ABORT_THRESHOLD = 5

    # Per-collection progress: precompute how many distinct collections we'll touch
    collection_order: list[str] = []
    collection_size: dict[str, int] = {}
    for row in pending:
        cid = row["collection_concept_id"]
        if cid not in collection_size:
            collection_order.append(cid)
            collection_size[cid] = 0
        collection_size[cid] += 1
    total_collections = len(collection_order)

    current_collection: str | None = None
    collection_idx = 0
    collection_pass = 0
    collection_fail = 0

    def _flush_collection_progress() -> None:
        if current_collection is None:
            return
        total = collection_pass + collection_fail
        _LOG.info(
            "[%d/%d] %s: %d/%d passed",
            collection_idx,
            total_collections,
            current_collection,
            collection_pass,
            total,
        )

    def _attempt_row(row: PendingGranule) -> AttemptResult:
        """Build an AttemptResult for one pending granule via SingleGranuleAttempt.

        Returns a synthetic SampleInvalid / AuthUnavailable row for cases that
        can't reach the shared core (no format family or URL, or a credential
        fetch failure).
        """
        family_str = row["format_family"]
        family = FormatFamily(family_str) if family_str else None
        if family is None or not row["data_url"] or not row["provider"]:
            return AttemptResult(
                collection_concept_id=row["collection_concept_id"],
                granule_concept_id=row["granule_concept_id"],
                daac=row["daac"],
                format_family=family_str,
                parse_error_type="SampleInvalid",
                parse_error_message="missing format family, data URL, or provider",
                attempted_at=datetime.now(timezone.utc),
            )
        try:
            return SingleGranuleAttempt(
                granule=GranuleInfo(
                    url=row["data_url"],
                    family=family,
                    collection_concept_id=row["collection_concept_id"],
                    granule_concept_id=row["granule_concept_id"],
                    daac=row["daac"],
                    provider=row["provider"],
                    s3_credentials_endpoint=row.get("s3_credentials_endpoint"),
                ),
                override=override_registry.for_collection(row["collection_concept_id"]),
                timeout_s=timeout_s,
                cache=cache,
                read_check=read_check,
            ).run()
        except AuthUnavailable as e:
            return AttemptResult(
                collection_concept_id=row["collection_concept_id"],
                granule_concept_id=row["granule_concept_id"],
                daac=row["daac"],
                format_family=family_str,
                parse_error_type="AuthUnavailable",
                parse_error_message=str(e),
                attempted_at=datetime.now(timezone.utc),
            )

    n = 0
    try:
        for i, row in enumerate(pending, 1):
            cid = row["collection_concept_id"]
            if cid != current_collection:
                _flush_collection_progress()
                current_collection = cid
                collection_idx += 1
                collection_pass = 0
                collection_fail = 0

            result = _attempt_row(row)
            writer.append(result)
            n += 1
            if result.success:
                collection_pass += 1
                _LOG.info("  %s: pass", row["granule_concept_id"])
            else:
                collection_fail += 1
                err = next(
                    (
                        e
                        for e in (
                            result.parse_error_type,
                            result.dataset_error_type,
                            result.datatree_error_type,
                        )
                        if e and e != SKIPPED_BY_OVERRIDE
                    ),
                    "unknown",
                )
                _LOG.info("  %s: fail (%s)", row["granule_concept_id"], err)

            if access == "direct" and not result.success:
                parse_bucket = classify(
                    result.parse_error_type, result.parse_error_message
                )
                dataset_bucket = classify(
                    result.dataset_error_type, result.dataset_error_message
                )
                if (
                    parse_bucket is Bucket.FORBIDDEN
                    or dataset_bucket is Bucket.FORBIDDEN
                ):
                    consecutive_forbidden += 1
                else:
                    consecutive_forbidden = 0
            else:
                consecutive_forbidden = 0

            if consecutive_forbidden >= FORBIDDEN_ABORT_THRESHOLD:
                raise ConsecutiveForbiddenError(
                    f"{consecutive_forbidden} consecutive direct-S3 requests returned 403/Forbidden.\n"
                    "This usually means you are running outside AWS us-west-2. NASA S3\n"
                    "buckets only permit direct access from in-region compute.\n\n"
                    "Try re-running with: --access external\n"
                    "Sampled URLs are recorded for both modes; no resampling is needed.\n"
                )

        _flush_collection_progress()
    finally:
        writer.close()
    return n

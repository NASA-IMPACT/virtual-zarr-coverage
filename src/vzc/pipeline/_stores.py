"""Store construction + on-disk granule cache.

Two halves of the same module:

**Cache layout + I/O** (used by ``prefetch`` and ``attempt --access external``):

* :func:`cache_layout_path` — stable on-disk path for a URL.
* :class:`CacheSizeTracker` — soft cap accounting (consulted by prefetch).
* :func:`download_url_to_cache` — streams bytes through a live store into
  the cache. Atomic via ``.tmp`` rename.
* :class:`ReadOnlyCacheStore` — implements ``ReadableStore``, raises
  ``FileNotFoundError`` on miss. No fall-through to origin.

**Store construction + auth** (used by ``attempt`` and ``prefetch``):

* :func:`make_https_store` — live ``HTTPStore`` for an EDL-authed URL
  (used by prefetch and investigate scripts).
* :class:`DAACStoreCache` — caches per-provider S3 credentials (50-min TTL)
  and builds per-bucket ``S3Store`` objects.
* :class:`StoreCache` — read-side dispatcher: ``access="direct"`` returns a
  live ``S3Store``; ``access="external"`` returns a ``ReadOnlyCacheStore``
  pointing at the cache (fail-fast on miss).
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from urllib.parse import urlparse

from obstore.store import LocalStore

from obspec_utils.protocols import ReadableStore

if TYPE_CHECKING:
    from collections.abc import Buffer

    from obspec import GetOptions, GetResult, GetResultAsync, ObjectMeta
    from obstore.store import HTTPStore, S3Store


_DEFAULT_STREAM_CHUNK = 8 * 1024 * 1024  # 8 MiB
_LOGGER = logging.getLogger(__name__)
_CAP_WARNING_EMITTED = False


class AuthUnavailable(Exception):
    """Raised when a store cannot be built for the requested access mode."""


# ---------------------------------------------------------------------------
# Cache layout + size accounting (shared between read side and write side)
# ---------------------------------------------------------------------------


def cache_layout_path(cache_dir: Path, url: str) -> Path:
    """Return the on-disk path the cache uses for *url*.

    Layout: ``<cache_dir>/<scheme>/<host>/<sha256(scheme://host/path)>``.
    Stable; called from both the writer (prefetch) and the reader
    (:class:`ReadOnlyCacheStore`).
    """
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"url must be scheme://host/..., got {url!r}")
    full_url = f"{parsed.scheme}://{parsed.netloc}/{parsed.path.lstrip('/')}"
    digest = hashlib.sha256(full_url.encode("utf-8")).hexdigest()
    return cache_dir / parsed.scheme / parsed.netloc / digest


def cache_size(cache_dir: Path) -> int:
    """Total size in bytes of all regular files under *cache_dir*.

    Skips ``*.tmp`` partial-write artifacts and any non-file entries.
    """
    if not cache_dir.exists():
        return 0
    total = 0
    for entry in cache_dir.rglob("*"):
        if entry.is_file() and not entry.name.endswith(".tmp"):
            total += entry.stat().st_size
    return total


@dataclass
class CacheSizeTracker:
    """Thread-safe accounting of bytes written to a cache directory.

    One tracker per logical cache. ``prefetch`` holds the tracker and consults
    ``would_exceed`` before each download.
    """

    cache_dir: Path
    max_bytes: int
    _current_size: int = field(init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def __post_init__(self) -> None:
        self._current_size = cache_size(self.cache_dir)

    @property
    def current_size(self) -> int:
        with self._lock:
            return self._current_size

    def would_exceed(self, additional_bytes: int) -> bool:
        with self._lock:
            return self._current_size + additional_bytes > self.max_bytes

    def add(self, n: int) -> None:
        with self._lock:
            self._current_size += n


# ---------------------------------------------------------------------------
# Read side: ReadOnlyCacheStore (used by attempt --access external)
# ---------------------------------------------------------------------------


class ReadOnlyCacheStore(ReadableStore):
    """Read bytes from the cache; raise ``FileNotFoundError`` on miss.

    Implements the obspec ``ReadableStore`` protocol so VirtualiZarr parsers
    can use it transparently. Construct one per ``(scheme, host)`` prefix
    (matching the ``ObjectStoreRegistry`` convention) — the prefix is needed
    to round-trip ``store.get(path)`` calls back to the URL the cache layout
    keys on.

    Strictly read-only: there is no fetch path, no fall-through to origin.
    If a path isn't cached, the parser sees ``FileNotFoundError``. ``attempt
    --access external`` translates that into a clear "run prefetch first"
    error.
    """

    def __init__(self, *, prefix: str, cache_dir: Path) -> None:
        parsed = urlparse(prefix.rstrip("/"))
        if not parsed.scheme or not parsed.netloc:
            raise ValueError(f"prefix must be scheme://host, got {prefix!r}")
        self._prefix = f"{parsed.scheme}://{parsed.netloc}"
        self._cache_dir = cache_dir
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._local = LocalStore(prefix=str(self._cache_dir.resolve()))

    def cached_file(self, path: str) -> Path:
        """Where the granule at `path` lives in the cache (it may not exist)."""
        return self._local_path(path)

    def _local_path(self, path: str) -> Path:
        full_url = f"{self._prefix}/{path.lstrip('/')}"
        return cache_layout_path(self._cache_dir, full_url)

    def _local_rel(self, path: str) -> str:
        return str(self._local_path(path).relative_to(self._cache_dir))

    def _require_cached(self, path: str) -> None:
        if not self._local_path(path).exists():
            raise FileNotFoundError(
                f"granule not in cache: {self._prefix}/{path.lstrip('/')} — "
                "run `vzc prefetch` first."
            )

    def is_cached(self, path: str) -> bool:
        return self._local_path(path).exists()

    def head(self, path: str) -> "ObjectMeta":
        self._require_cached(path)
        return self._local.head(self._local_rel(path))

    async def head_async(self, path: str) -> "ObjectMeta":
        self._require_cached(path)
        return await self._local.head_async(self._local_rel(path))

    def get(self, path: str, *, options: "GetOptions | None" = None) -> "GetResult":
        self._require_cached(path)
        return self._local.get(self._local_rel(path), options=options)

    async def get_async(
        self, path: str, *, options: "GetOptions | None" = None
    ) -> "GetResultAsync":
        self._require_cached(path)
        return await self._local.get_async(self._local_rel(path), options=options)

    def get_range(
        self,
        path: str,
        *,
        start: int,
        end: int | None = None,
        length: int | None = None,
    ) -> "Buffer":
        self._require_cached(path)
        return self._local.get_range(
            self._local_rel(path), start=start, end=end, length=length
        )

    async def get_range_async(
        self,
        path: str,
        *,
        start: int,
        end: int | None = None,
        length: int | None = None,
    ) -> "Buffer":
        self._require_cached(path)
        return await self._local.get_range_async(
            self._local_rel(path), start=start, end=end, length=length
        )

    def get_ranges(
        self,
        path: str,
        *,
        starts: Sequence[int],
        ends: Sequence[int] | None = None,
        lengths: Sequence[int] | None = None,
    ) -> "Sequence[Buffer]":
        self._require_cached(path)
        return self._local.get_ranges(
            self._local_rel(path), starts=starts, ends=ends, lengths=lengths
        )

    async def get_ranges_async(
        self,
        path: str,
        *,
        starts: Sequence[int],
        ends: Sequence[int] | None = None,
        lengths: Sequence[int] | None = None,
    ) -> "Sequence[Buffer]":
        self._require_cached(path)
        return await self._local.get_ranges_async(
            self._local_rel(path), starts=starts, ends=ends, lengths=lengths
        )


# ---------------------------------------------------------------------------
# Write side: download_url_to_cache (used by prefetch)
# ---------------------------------------------------------------------------


class _Streamable(Protocol):
    """Subset of obstore's ``GetResult`` that exposes chunked iteration."""

    def stream(self, min_chunk_size: int = ...) -> Iterator[Any]: ...


class _StreamableAsync(Protocol):
    """Async counterpart of :class:`_Streamable`."""

    def stream(self, min_chunk_size: int = ...) -> AsyncIterator[Any]: ...


def download_url_to_cache(
    *,
    store: Any,
    url: str,
    cache_dir: Path,
    tracker: CacheSizeTracker | None = None,
    on_chunk: Callable[[int], object] | None = None,
) -> int | None:
    """Stream *url* through *store* into ``cache_layout_path(cache_dir, url)``.

    Returns the number of bytes written, or ``None`` when the cache write
    was refused (cap blew, or a write error fell through). On success the
    local file is in place atomically and the tracker is updated.

    Pre-flight HEAD is best-effort: some HTTPS endpoints reject HEAD or omit
    Content-Length; we fall through to GET in that case rather than failing
    the whole download.
    """
    parsed = urlparse(url)
    path = parsed.path.lstrip("/")

    if tracker is not None:
        try:
            meta = store.head(path)
            size = int(meta["size"])
            if tracker.would_exceed(size):
                _warn_cap_exceeded(tracker)
                return None
        except Exception as e:
            _LOGGER.debug("HEAD for %s failed (%s); proceeding to GET", url, e)

    result = cast(_Streamable, store.get(path))
    local = cache_layout_path(cache_dir, url)
    local.parent.mkdir(parents=True, exist_ok=True)
    tmp = local.with_suffix(local.suffix + ".tmp")
    total = 0
    try:
        with tmp.open("wb") as f:
            for chunk in result.stream(min_chunk_size=_DEFAULT_STREAM_CHUNK):
                b = bytes(chunk)
                f.write(b)
                total += len(b)
                if on_chunk is not None:
                    on_chunk(len(b))
        os.replace(tmp, local)
    except OSError:
        return None
    finally:
        # After a successful os.replace the tmp path no longer exists, so this
        # is a no-op; on ANY failure — including obstore's non-OSError stream
        # errors, which propagate to the caller — the partial file is removed.
        # Orphaned .tmp files would be invisible to cache_size() and never
        # reclaimed by the cap.
        tmp.unlink(missing_ok=True)
    if tracker is not None:
        tracker.add(total)
    return total


def _warn_cap_exceeded(tracker: CacheSizeTracker) -> None:
    global _CAP_WARNING_EMITTED
    if _CAP_WARNING_EMITTED:
        return
    _CAP_WARNING_EMITTED = True
    cur_gb = tracker.current_size / 1024**3
    max_gb = tracker.max_bytes / 1024**3
    _LOGGER.warning(
        "cache size %.1f GB exceeds cap %.1f GB; further granules will not be cached. "
        "clear the cache with `rm -rf %s` or pass --cache-max-size to raise the cap.",
        cur_gb,
        max_gb,
        tracker.cache_dir,
    )


# ---------------------------------------------------------------------------
# S3 store + DAAC credential cache (direct mode)
# ---------------------------------------------------------------------------


def _edl_login() -> Any:
    """Log in to Earthdata from ``~/.netrc`` and return the ``earthaccess-auth`` Auth."""
    import earthaccess_auth

    return earthaccess_auth.login(strategy="netrc")


def _new_credential_manager() -> Any:
    """A credential manager for this run: one login, credentials cached per
    endpoint and re-fetched shortly before they expire."""
    import earthaccess_auth

    return earthaccess_auth.S3CredentialManager(_edl_login())


def _provider_default_endpoint(provider: str) -> str | None:
    """The ``s3credentials`` endpoint ``earthaccess-auth`` lists for a CMR provider."""
    import earthaccess_auth

    for daac in earthaccess_auth.DAACS:
        if provider in daac.get("cloud-providers", []) and daac.get("s3-credentials"):
            return str(daac["s3-credentials"])
    return None


def _build_s3_store(
    *, bucket: str, endpoint: str, region: str, manager: Any
) -> "S3Store":
    """Construct an obstore ``S3Store`` whose credentials come from *endpoint*.

    The store holds a credential provider, not credentials: obstore calls it
    again when they expire, so a long run needs no refresh logic here.
    """
    from earthaccess_auth.adapters.obstore import EarthdataS3CredentialProvider
    from obstore.store import S3Store

    # obstore types its provider protocol more narrowly than the package's
    # provider declares; the two agree at run time (see the adapter's docs).
    provider: Any = EarthdataS3CredentialProvider(
        endpoint, region=region, manager=manager
    )
    return S3Store(bucket=bucket, credential_provider=provider)


@dataclass
class DAACStoreCache:
    """Builds obstore S3Stores for EDL-protected buckets, one per endpoint and bucket.

    Login and temporary S3 credentials are handled by ``earthaccess-auth``.
    What this class adds is the choice of *which* endpoint issues credentials
    for a bucket. That is a property of the bucket, not of the CMR provider:
    POCLOUD's SWOT buckets, ASF's Sentinel-1 and NISAR buckets and others
    have their own, and credentials from the provider's default endpoint are
    refused there with a 403. The endpoint is taken, in order, from:

    1. the collection's own record in CMR, when the caller passes it;
    2. ``earthaccess-auth``'s registry of known buckets;
    3. the provider's default endpoint.
    """

    _manager: Any = None
    _stores: dict[tuple[str, str], "S3Store"] = field(default_factory=dict)

    def _credential_manager(self) -> Any:
        if self._manager is None:
            self._manager = _new_credential_manager()
        return self._manager

    def resolve_endpoint(
        self,
        *,
        provider: str,
        bucket: str,
        credentials_endpoint: str | None = None,
    ) -> tuple[str, str]:
        """Return ``(endpoint, region)`` for *bucket*; see the class docstring."""
        from earthaccess_auth.daac import resolve_bucket

        if credentials_endpoint:
            return credentials_endpoint, "us-west-2"
        known = resolve_bucket(bucket)
        if known is not None:
            return known.endpoint, known.region
        default = _provider_default_endpoint(provider)
        if default:
            return default, "us-west-2"
        raise AuthUnavailable(
            f"no S3 credentials endpoint is known for bucket {bucket!r} "
            f"(provider {provider!r}); the collection's CMR record names none"
        )

    def credentials(
        self,
        *,
        provider: str,
        bucket: str,
        credentials_endpoint: str | None = None,
    ) -> Any:
        """Current temporary credentials for *bucket* (cached by the manager).

        A refusal (credentials not issued, EULA not accepted, login failed)
        is raised as :class:`AuthUnavailable`.
        """
        endpoint, _ = self.resolve_endpoint(
            provider=provider, bucket=bucket, credentials_endpoint=credentials_endpoint
        )
        try:
            return self._credential_manager().get_credentials(endpoint)
        except AuthUnavailable:
            raise
        except Exception as exc:
            raise AuthUnavailable(
                f"could not get S3 credentials for provider {provider!r} "
                f"from {endpoint}: {exc}"
            ) from exc

    def get_store(
        self,
        *,
        provider: str,
        bucket: str,
        credentials_endpoint: str | None = None,
    ) -> "S3Store":
        """Return an obstore S3Store for *bucket*, building it on demand."""
        endpoint, region = self.resolve_endpoint(
            provider=provider, bucket=bucket, credentials_endpoint=credentials_endpoint
        )
        # Ask once now, so a refusal is reported as an auth failure here and
        # not as an opaque error from inside a parser. The manager caches it.
        self.credentials(
            provider=provider, bucket=bucket, credentials_endpoint=credentials_endpoint
        )
        key = (endpoint, bucket)
        store = self._stores.get(key)
        if store is None:
            store = _build_s3_store(
                bucket=bucket,
                endpoint=endpoint,
                region=region,
                manager=self._credential_manager(),
            )
            self._stores[key] = store
        return store


# ---------------------------------------------------------------------------
# Live HTTPS store (used by prefetch's downloader; not by StoreCache)
# ---------------------------------------------------------------------------


def make_https_store(url: str, *, token: str | None = None) -> "HTTPStore":
    """Build a live obstore ``HTTPStore`` for ``scheme://host`` of *url*.

    If *token* is None, logs in to Earthdata from ``~/.netrc`` to get one.
    Used by prefetch (write side).
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise AuthUnavailable(f"make_https_store expects http(s):// URLs, got {url!r}.")
    if token is None:
        auth = _edl_login()
        token_dict = getattr(auth, "token", None) or {}
        token = token_dict.get("access_token") if isinstance(token_dict, dict) else None
        if not token:
            raise AuthUnavailable(
                "Earthdata Login did not produce a bearer token; check ~/.netrc"
            )

    from obstore.store import HTTPStore

    base = f"{parsed.scheme}://{parsed.netloc}"
    return HTTPStore.from_url(
        base,
        client_options={
            "default_headers": {"Authorization": f"Bearer {token}"},
        },
    )


# ---------------------------------------------------------------------------
# Archive tiers
# ---------------------------------------------------------------------------


def _botocore_head(bucket: str, key: str, options: dict[str, str]) -> dict[str, Any]:
    """``HeadObject`` for an S3 object, with fsspec-style credentials."""
    import botocore.session  # type: ignore[import-untyped]

    client = botocore.session.get_session().create_client(
        "s3",
        region_name="us-west-2",
        aws_access_key_id=options["key"],
        aws_secret_access_key=options["secret"],
        aws_session_token=options.get("token"),
    )
    return dict(client.head_object(Bucket=bucket, Key=key))


def s3_archive_status(
    url: str,
    options: dict[str, str] | None,
    *,
    head: Callable[[str, str, dict[str, str]], dict[str, Any]] = _botocore_head,
) -> str | None:
    """The archive tier an S3 object is in, or ``None`` if it can be read now.

    S3 Intelligent-Tiering has two opt-in archive tiers (``ARCHIVE_ACCESS``
    and ``DEEP_ARCHIVE_ACCESS``). An object in one cannot be read until it
    has been restored, which takes hours. A HEAD request shows the tier. It
    is used here because, unlike a read, it does not count as access: it
    does not move the object to a dearer storage tier.

    HEAD does not say which of the three *instant* tiers (frequent,
    infrequent, archive instant) an object is in; only the bucket owner's
    inventory does.

    Returns ``None`` when `url` is not an S3 URL, when there are no
    credentials, when an archived object has already been restored, and when
    the HEAD request itself fails: the check is best-effort, and the read
    that follows reports real failures.
    """
    parsed = urlparse(url)
    if parsed.scheme != "s3" or not options:
        return None
    try:
        response = head(parsed.netloc, parsed.path.lstrip("/"), options)
    except Exception as exc:
        _LOGGER.debug("HEAD for %s failed (%s); reading it anyway", url, exc)
        return None
    status = response.get("ArchiveStatus")
    if not status:
        return None
    if 'ongoing-request="false"' in str(response.get("Restore", "")):
        return None  # restored: a temporary copy is readable
    return str(status)


# ---------------------------------------------------------------------------
# StoreCache: dispatches between direct (S3) and external (read-only cache)
# ---------------------------------------------------------------------------


@dataclass
class StoreCache:
    """Read-side store dispatcher for the survey.

    ``access="direct"`` returns a live ``S3Store`` (in-region, no cache).
    ``access="external"`` requires ``cache_dir`` and returns a
    :class:`ReadOnlyCacheStore` — fail-fast on miss; no live HTTPS fallback.
    """

    access: Literal["direct", "external"] = "direct"
    cache_dir: Path | None = None
    _s3: DAACStoreCache = field(default_factory=DAACStoreCache)
    _ro: dict[str, ReadOnlyCacheStore] = field(default_factory=dict)

    def fsspec_s3_options(
        self,
        provider: str,
        credentials_endpoint: str | None = None,
        url: str | None = None,
    ) -> dict[str, str] | None:
        """S3 credentials for *provider* in the form fsspec (s3fs) takes.

        Some parsers open the file with fsspec instead of reading through the
        store registry (the HDF4 parser does, via kerchunk). In direct mode
        they need the same temporary credentials the ``S3Store`` holds.
        ``None`` outside direct mode, where such parsers read the cached file.
        """
        if self.access != "direct":
            return None
        creds = self._s3.credentials(
            provider=provider,
            bucket=urlparse(url or "").netloc,
            credentials_endpoint=credentials_endpoint,
        )
        return {
            "key": creds.access_key_id,
            "secret": creds.secret_access_key,
            "token": creds.session_token,
        }

    def get_store(
        self,
        *,
        provider: str,
        url: str,
        credentials_endpoint: str | None = None,
    ) -> "S3Store | ReadableStore":
        """Return a store capable of reading *url* for the given CMR *provider*.

        `credentials_endpoint` is the collection's S3 credentials endpoint,
        used in direct mode in place of the provider's default.
        """
        parsed = urlparse(url)
        if self.access == "direct":
            if parsed.scheme != "s3":
                raise AuthUnavailable(
                    f"--access direct expects s3:// URLs, got {url!r}. "
                    "The granules table likely has stale URLs from a previous "
                    "--access external sample. Re-run sample with --access direct."
                )
            bucket = parsed.netloc
            if not bucket:
                raise AuthUnavailable(f"cannot extract S3 bucket from url {url!r}")
            return self._s3.get_store(
                provider=provider,
                bucket=bucket,
                credentials_endpoint=credentials_endpoint,
            )

        if parsed.scheme not in ("http", "https"):
            raise AuthUnavailable(
                f"--access external expects http(s):// URLs, got {url!r}. "
                "The granules table likely has stale URLs from a previous "
                "--access direct sample. Re-run sample with --access external."
            )
        if self.cache_dir is None:
            raise AuthUnavailable(
                "--access external is cache-only. Run prefetch first and pass "
                "--cache-dir / VZC_CACHE_DIR."
            )
        prefix = f"{parsed.scheme}://{parsed.netloc}"
        ro = self._ro.get(prefix)
        if ro is None:
            ro = ReadOnlyCacheStore(prefix=prefix, cache_dir=self.cache_dir)
            self._ro[prefix] = ro
        return ro

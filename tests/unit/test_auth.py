"""S3 and HTTPS stores for EDL-protected granules.

Earthdata Login and temporary S3 credentials come from ``earthaccess-auth``.
These tests replace its credential manager with a fake, so nothing here logs
in or touches the network.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from vzc.pipeline._stores import AuthUnavailable, DAACStoreCache, StoreCache

SWOT = "https://archive.swot.podaac.earthdata.nasa.gov/s3credentials"
PODAAC = "https://archive.podaac.earthdata.nasa.gov/s3credentials"
GES_DISC = "https://data.gesdisc.earthdata.nasa.gov/s3credentials"


class FakeManager:
    """Stands in for ``earthaccess_auth.S3CredentialManager``."""

    def __init__(self, fail_with: Exception | None = None) -> None:
        self.requested: list[str] = []
        self.fail_with = fail_with

    def get_credentials(self, endpoint: str):
        self.requested.append(endpoint)
        if self.fail_with is not None:
            raise self.fail_with
        return SimpleNamespace(
            access_key_id=f"AK-{endpoint}",
            secret_access_key="SK",
            session_token="TK",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )


@pytest.fixture
def manager(monkeypatch):
    """A fake credential manager, with store construction made inspectable."""
    fake = FakeManager()
    logins = {"n": 0}

    def new_manager():
        logins["n"] += 1
        return fake

    monkeypatch.setattr("vzc.pipeline._stores._new_credential_manager", new_manager)
    monkeypatch.setattr(
        "vzc.pipeline._stores._build_s3_store",
        lambda *, bucket, endpoint, region, manager: (bucket, endpoint, region),
    )
    fake.logins = logins
    return fake


# --- Which endpoint issues the credentials ----------------------------------
#
# The endpoint is a property of the bucket, not of the CMR provider: POCLOUD's
# SWOT buckets, ASF's Sentinel-1 and NISAR buckets and others have their own,
# and credentials from the provider's default endpoint are refused there.


def test_the_collections_own_endpoint_comes_first(manager):
    store = DAACStoreCache().get_store(
        provider="POCLOUD",
        bucket="some-bucket",
        credentials_endpoint="https://example.test/s3credentials",
    )
    assert store == ("some-bucket", "https://example.test/s3credentials", "us-west-2")


def test_a_known_bucket_resolves_its_endpoint_without_the_collections(manager):
    """SWOT's bucket under POCLOUD: the provider default would be refused."""
    store = DAACStoreCache().get_store(
        provider="POCLOUD", bucket="podaac-swot-ops-cumulus-protected"
    )
    assert store[1] == SWOT


def test_an_unknown_bucket_falls_back_to_the_providers_default(manager):
    store = DAACStoreCache().get_store(provider="GES_DISC", bucket="not-in-registry")
    assert store[1] == GES_DISC


def test_no_endpoint_at_all_is_an_auth_failure(manager):
    with pytest.raises(AuthUnavailable, match="NOT_A_PROVIDER"):
        DAACStoreCache().get_store(provider="NOT_A_PROVIDER", bucket="not-in-registry")


def test_two_endpoints_under_one_provider_get_separate_stores(manager):
    cache = DAACStoreCache()
    swot = cache.get_store(
        provider="POCLOUD", bucket="podaac-swot-ops-cumulus-protected"
    )
    other = cache.get_store(provider="POCLOUD", bucket="podaac-ops-cumulus-protected")
    assert swot[1] == SWOT
    assert other[1] == PODAAC


# --- Caching and failure ------------------------------------------------------


def test_one_login_serves_every_store(manager):
    cache = DAACStoreCache()
    cache.get_store(provider="POCLOUD", bucket="podaac-ops-cumulus-protected")
    cache.get_store(provider="GES_DISC", bucket="gesdisc-cumulus-prod-protected")
    assert manager.logins["n"] == 1


def test_a_store_is_built_once_per_endpoint_and_bucket(monkeypatch, manager):
    built: list[str] = []
    monkeypatch.setattr(
        "vzc.pipeline._stores._build_s3_store",
        lambda *, bucket, endpoint, region, manager: built.append(bucket) or object(),
    )
    cache = DAACStoreCache()
    first = cache.get_store(provider="POCLOUD", bucket="podaac-ops-cumulus-protected")
    again = cache.get_store(provider="POCLOUD", bucket="podaac-ops-cumulus-protected")
    assert first is again
    assert built == ["podaac-ops-cumulus-protected"]


def test_credentials_are_checked_when_the_store_is_asked_for(manager):
    """So a refusal is reported as an auth failure, not as a parse error later."""
    DAACStoreCache().get_store(
        provider="GES_DISC", bucket="gesdisc-cumulus-prod-protected"
    )
    assert manager.requested == [GES_DISC]


def test_a_refused_credentials_request_is_an_auth_failure(monkeypatch):
    import earthaccess_auth

    refused = FakeManager(
        fail_with=earthaccess_auth.S3CredentialsRequestFailure(
            "EULA not accepted", status_code=403
        )
    )
    monkeypatch.setattr("vzc.pipeline._stores._new_credential_manager", lambda: refused)
    with pytest.raises(AuthUnavailable, match="EULA not accepted"):
        DAACStoreCache().get_store(
            provider="GES_DISC", bucket="gesdisc-cumulus-prod-protected"
        )


def test_the_store_is_given_a_provider_that_refreshes_from_the_manager(monkeypatch):
    """obstore calls the provider again when credentials expire; no TTL here."""
    from obstore.store import S3Store

    fake = FakeManager()
    monkeypatch.setattr("vzc.pipeline._stores._new_credential_manager", lambda: fake)

    store = DAACStoreCache().get_store(
        provider="GES_DISC", bucket="gesdisc-cumulus-prod-protected"
    )

    assert isinstance(store, S3Store)


# --- StoreCache ----------------------------------------------------------------


def test_store_cache_direct_reads_the_bucket_from_the_url(manager):
    store = StoreCache(access="direct").get_store(
        provider="POCLOUD", url="s3://podaac-swot-ops-cumulus-protected/a/b.nc"
    )
    assert store == ("podaac-swot-ops-cumulus-protected", SWOT, "us-west-2")


def test_store_cache_direct_passes_the_collections_endpoint(manager):
    store = StoreCache(access="direct").get_store(
        provider="POCLOUD",
        url="s3://some-bucket/a.nc",
        credentials_endpoint="https://example.test/s3credentials",
    )
    assert store[1] == "https://example.test/s3credentials"


def test_store_cache_direct_refuses_an_https_url(manager):
    with pytest.raises(AuthUnavailable, match="expects s3://"):
        StoreCache(access="direct").get_store(provider="POCLOUD", url="https://h/x.nc")


def test_store_cache_external_without_cache_dir_raises():
    with pytest.raises(AuthUnavailable, match="cache-only"):
        StoreCache(access="external").get_store(
            provider="POCLOUD", url="https://h.example/x.nc"
        )


def test_store_cache_external_returns_one_read_only_store_per_host(tmp_path):
    from vzc.pipeline._stores import ReadOnlyCacheStore

    cache = StoreCache(access="external", cache_dir=tmp_path)
    first = cache.get_store(provider="POCLOUD", url="https://h.example/x.nc")
    again = cache.get_store(provider="POCLOUD", url="https://h.example/other.nc")
    assert isinstance(first, ReadOnlyCacheStore)
    assert first is again


def test_fsspec_gets_the_same_credentials_as_the_store(manager):
    """For parsers that open files with fsspec instead of the store registry."""
    options = StoreCache(access="direct").fsspec_s3_options(
        "POCLOUD", url="s3://podaac-swot-ops-cumulus-protected/a.hdf"
    )
    assert options == {"key": f"AK-{SWOT}", "secret": "SK", "token": "TK"}


def test_no_fsspec_options_outside_direct_access(tmp_path):
    cache = StoreCache(access="external", cache_dir=tmp_path)
    assert cache.fsspec_s3_options("POCLOUD", url="https://h.example/a.hdf") is None


# --- HTTPS ----------------------------------------------------------------------


def test_make_https_store_sends_the_edl_bearer_token(monkeypatch):
    """make_https_store builds a live HTTPStore (used by prefetch)."""
    from vzc.pipeline._stores import make_https_store

    monkeypatch.setattr(
        "vzc.pipeline._stores._edl_login",
        lambda: SimpleNamespace(token={"access_token": "BEARER_XYZ"}),
    )
    captured: dict = {}

    class FakeHTTPStore:
        @classmethod
        def from_url(cls, url, *, client_options=None, **_):  # type: ignore[no-untyped-def]
            captured["url"] = url
            captured["client_options"] = client_options
            return cls()

    monkeypatch.setattr("obstore.store.HTTPStore", FakeHTTPStore)

    make_https_store("https://host.example/path/file.nc")

    assert captured["url"] == "https://host.example"
    headers = captured["client_options"]["default_headers"]
    assert {k.lower(): v for k, v in headers.items()} == {
        "authorization": "Bearer BEARER_XYZ"
    }


def test_make_https_store_without_a_token_is_an_auth_failure(monkeypatch):
    from vzc.pipeline._stores import make_https_store

    monkeypatch.setattr(
        "vzc.pipeline._stores._edl_login", lambda: SimpleNamespace(token=None)
    )
    with pytest.raises(AuthUnavailable, match="bearer token"):
        make_https_store("https://host.example/path/file.nc")


# --- Archive tiers ------------------------------------------------------------
#
# S3 Intelligent-Tiering has two opt-in archive tiers. An object in one cannot
# be read until it is restored, which takes hours. A HEAD request shows the
# tier and, unlike a read, does not move the object to a dearer tier.

_OPTIONS = {"key": "k", "secret": "s", "token": "t"}


def test_archive_status_is_read_from_a_head_request():
    from vzc.pipeline._stores import s3_archive_status

    asked = {}

    def head(bucket, key, options):
        asked.update(bucket=bucket, key=key, options=options)
        return {
            "StorageClass": "INTELLIGENT_TIERING",
            "ArchiveStatus": "ARCHIVE_ACCESS",
        }

    status = s3_archive_status("s3://bucket/dir/a.nc", _OPTIONS, head=head)

    assert status == "ARCHIVE_ACCESS"
    assert asked == {"bucket": "bucket", "key": "dir/a.nc", "options": _OPTIONS}


def test_an_object_in_an_instant_tier_has_no_archive_status():
    from vzc.pipeline._stores import s3_archive_status

    head = lambda bucket, key, options: {"StorageClass": "INTELLIGENT_TIERING"}  # noqa: E731
    assert s3_archive_status("s3://bucket/a.nc", _OPTIONS, head=head) is None


def test_an_object_being_restored_is_not_reported_as_archived_once_ready():
    from vzc.pipeline._stores import s3_archive_status

    def restored(bucket, key, options):
        return {
            "ArchiveStatus": "DEEP_ARCHIVE_ACCESS",
            "Restore": 'ongoing-request="false", expiry-date="Fri, 21 Dec 2026 00:00:00 GMT"',
        }

    def restoring(bucket, key, options):
        return {
            "ArchiveStatus": "DEEP_ARCHIVE_ACCESS",
            "Restore": 'ongoing-request="true"',
        }

    assert s3_archive_status("s3://b/a.nc", _OPTIONS, head=restored) is None
    assert s3_archive_status("s3://b/a.nc", _OPTIONS, head=restoring) == (
        "DEEP_ARCHIVE_ACCESS"
    )


def test_a_failed_head_request_does_not_stop_the_attempt():
    """The check is a courtesy; the read that follows reports real failures."""
    from vzc.pipeline._stores import s3_archive_status

    def refused(bucket, key, options):
        raise PermissionError("403")

    assert s3_archive_status("s3://bucket/a.nc", _OPTIONS, head=refused) is None


def test_archive_status_is_only_asked_for_s3_urls():
    from vzc.pipeline._stores import s3_archive_status

    def head(bucket, key, options):
        raise AssertionError("no HEAD for a non-S3 URL")

    assert s3_archive_status("https://h/a.nc", _OPTIONS, head=head) is None
    assert s3_archive_status("s3://bucket/a.nc", None, head=head) is None

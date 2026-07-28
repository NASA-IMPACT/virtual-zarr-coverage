"""Unmocked ``attempt_one`` tests: one real-parser run per format family.

Everything else in ``test_attempt.py`` stubs the parser and manifest store,
so an upstream VirtualiZarr signature change could break every real run
while the unit suite stays green — the exact failure mode this survey
exists to detect in others. These tests drive the genuine parser →
``to_virtual_dataset`` / ``to_virtual_datatree`` → fingerprint chain
against the tiny committed fixtures under ``tests/fixtures/inspect/``,
and are the safety net for dependency upgrades.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from obstore.store import LocalStore

from vzc.core.formats import FormatFamily
from vzc.pipeline._attempt import AttemptResult, attempt_one
from vzc.pipeline._cubability import check_cubability, fingerprint_from_json

FIXTURES = Path(__file__).parent.parent / "fixtures" / "inspect"
GENERATOR_HINT = (
    "Run `uv run python tests/fixtures/inspect/make_fixtures.py` "
    "to generate the inspector fixtures."
)


def _attempt(fixture: str, family: FormatFamily) -> AttemptResult:
    path = (FIXTURES / fixture).resolve()
    if not path.exists():
        pytest.skip(GENERATOR_HINT)
    # file:// URL + LocalStore mirrors how the survey's _build_registry keys
    # the ObjectStoreRegistry: scheme://netloc, with netloc empty here.
    return attempt_one(
        url=f"file://{path}",
        family=family,
        store=LocalStore(),
        timeout_s=120,
    )


@pytest.mark.parametrize(
    "fixture,family",
    [
        ("classic.nc", FormatFamily.NETCDF3),
        ("simple.zarr", FormatFamily.ZARR),
        ("tiled.tif", FormatFamily.GEOTIFF),
        ("example.dmrpp", FormatFamily.DMRPP),
        ("two_hdus.fits", FormatFamily.FITS),
    ],
    ids=lambda v: v.value if isinstance(v, FormatFamily) else v,
)
def test_attempt_one_real_parser_full_chain(fixture: str, family: FormatFamily) -> None:
    result = _attempt(fixture, family)

    assert result.parse_success is True, (
        f"parse failed: {result.parse_error_type}: {result.parse_error_message}"
    )
    assert result.dataset_success is True, (
        f"dataset failed: {result.dataset_error_type}: {result.dataset_error_message}"
    )
    assert result.datatree_success is True, (
        f"datatree failed: {result.datatree_error_type}: "
        f"{result.datatree_error_message}"
    )
    assert result.success is True
    assert result.timed_out is False
    assert result.parser is not None
    assert result.format_family == family.value

    fp = fingerprint_from_json(result.fingerprint)
    assert fp is not None, "fingerprint extraction silently failed"
    assert set(fp) >= {"dims", "data_vars", "coords"}


@pytest.mark.parametrize("family", [FormatFamily.HDF5, FormatFamily.NETCDF4])
def test_attempt_one_real_parser_groups_only_file(family: FormatFamily) -> None:
    """A file whose variables all sit in groups opens as an empty dataset.

    That is recorded as a dataset failure, not a success: the datatree is
    what holds the variables, and it carries the attempt.
    """
    result = _attempt("two_groups.h5", family)

    assert result.parse_success is True, (
        f"parse failed: {result.parse_error_type}: {result.parse_error_message}"
    )
    assert result.dataset_success is False
    assert result.dataset_error_type == "EmptyDataset"
    assert result.datatree_success is True, (
        f"datatree failed: {result.datatree_error_type}: "
        f"{result.datatree_error_message}"
    )
    assert result.success is True
    assert result.fingerprint is None


def test_attempt_one_real_zarr_fingerprint_content() -> None:
    """The fingerprint must reflect the fixture's actual array structure."""
    result = _attempt("simple.zarr", FormatFamily.ZARR)
    fp = fingerprint_from_json(result.fingerprint)
    assert fp is not None
    assert fp["dims"] == {"y": 3, "x": 4}
    temp = fp["data_vars"]["temp"]
    assert temp["dtype"] == "float32"
    assert temp["dims"] == ["y", "x"]
    assert temp["chunks"] == [3, 4]


def test_attempt_one_real_netcdf3_fingerprint_content() -> None:
    result = _attempt("classic.nc", FormatFamily.NETCDF3)
    fp = fingerprint_from_json(result.fingerprint)
    assert fp is not None
    assert fp["dims"].get("time") == 5
    assert "temp" in fp["data_vars"]


def test_attempt_one_real_fingerprints_feed_cubability() -> None:
    """Two attempts of the same granule produce identical fingerprints, which
    the cubability check must read as INCONCLUSIVE (nothing varies), not
    crash — the full production path from parser to verdict."""
    fps = [
        fingerprint_from_json(_attempt("classic.nc", FormatFamily.NETCDF3).fingerprint)
        for _ in range(2)
    ]
    assert all(fp is not None for fp in fps)
    verdict = check_cubability(fps)  # type: ignore[arg-type]
    assert verdict.verdict.value == "INCONCLUSIVE"
    assert "identical" in verdict.reason

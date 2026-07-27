"""Unit tests for vzc.pipeline._probe."""

from __future__ import annotations

import ast
import importlib
import py_compile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import click
import pytest

from vzc.core.formats import FormatFamily
from vzc.pipeline._probe import (
    ProbeTarget,
    generate_script,
    resolve_target,
)


def _assert_compiles(source: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(source)
        path = Path(f.name)
    try:
        py_compile.compile(str(path), doraise=True)
    finally:
        path.unlink()


# ---------------------------------------------------------------------------
# Fake earthaccess granule + dataset records for monkeypatching search_*
# ---------------------------------------------------------------------------


class _FakeGranule(dict):
    """Minimal stand-in for earthaccess.results.DataGranule."""

    def __init__(
        self,
        *,
        concept_id: str,
        provider: str,
        direct_url: str,
        external_url: str | None = None,
        declared_format: str | None = None,
    ) -> None:
        super().__init__()
        self["meta"] = {
            "concept-id": concept_id,
            "provider-id": provider,
            "collection-concept-id": "C-from-cmr",
        }
        umm: dict[str, Any] = {}
        if declared_format is not None:
            umm["DataGranule"] = {
                "ArchiveAndDistributionInformation": [{"Format": declared_format}]
            }
        self["umm"] = umm
        self._direct = direct_url
        self._external = external_url

    def data_links(self, *, access: str = "direct") -> list[str]:
        if access == "direct":
            return [self._direct] if self._direct else []
        return [self._external] if self._external else []


class _StrictMock:
    """A callable that fails the test if invoked."""

    def __init__(self, label: str) -> None:
        self.label = label

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"unexpected call to {self.label}({args!r}, {kwargs!r})")


# ---------------------------------------------------------------------------
# resolve_target — granule input
# ---------------------------------------------------------------------------


def test_resolve_target_granule_db_hit(tmp_state_path: Path, monkeypatch) -> None:
    from vzc.state._io import save_state
    from tests.conftest import make_collection, make_granule, make_state

    state = make_state(
        collections=[make_collection("C-DB", short_name="n")],
        granules=[
            make_granule(
                "C-DB",
                "G-DB",
                s3_url="s3://bucket/path/file.nc",
                https_url="https://bucket/path/file.nc",
                sampled_at=datetime.now(timezone.utc),
            )
        ],
    )
    save_state(state, tmp_state_path)

    # Strict: any earthaccess call fails.
    import earthaccess

    monkeypatch.setattr(earthaccess, "search_data", _StrictMock("search_data"))
    monkeypatch.setattr(earthaccess, "search_datasets", _StrictMock("search_datasets"))

    target = resolve_target(tmp_state_path, "G-DB", "direct")
    assert target.kind == "granule"
    assert target.granule_concept_id == "G-DB"
    assert target.collection_concept_id == "C-DB"
    assert target.data_url == "s3://bucket/path/file.nc"
    assert target.provider == "PODAAC"
    assert target.sniffed_family == FormatFamily.NETCDF4
    assert target.source == "db"


def test_resolve_target_granule_db_miss(tmp_state_path: Path, monkeypatch) -> None:
    """Granule absent from state → one search_data call, no search_datasets."""
    from vzc.state._io import save_state
    from tests.conftest import make_state

    save_state(make_state(), tmp_state_path)

    import earthaccess

    g = _FakeGranule(
        concept_id="G-CMR",
        provider="GES_DISC",
        direct_url="s3://gesdisc/x/y.h5",
        external_url="https://gesdisc/x/y.h5",
        declared_format="HDF5",
    )
    calls = {"search_data": 0}

    def fake_search_data(*, concept_id: str, count: int = 1) -> list[_FakeGranule]:
        calls["search_data"] += 1
        return [g]

    monkeypatch.setattr(earthaccess, "search_data", fake_search_data)
    monkeypatch.setattr(earthaccess, "search_datasets", _StrictMock("search_datasets"))

    target = resolve_target(tmp_state_path, "G-CMR", "direct")
    assert target.source == "cmr"
    assert target.data_url == "s3://gesdisc/x/y.h5"
    assert target.provider == "GES_DISC"
    assert target.sniffed_family == FormatFamily.HDF5
    assert calls["search_data"] == 1


def test_resolve_target_granule_cmr_no_links(tmp_state_path: Path, monkeypatch) -> None:
    from vzc.state._io import save_state
    from tests.conftest import make_state

    save_state(make_state(), tmp_state_path)

    import earthaccess

    g = _FakeGranule(
        concept_id="G-CMR",
        provider="P",
        direct_url="",
        external_url="https://archive/x.nc",
        declared_format=None,
    )
    monkeypatch.setattr(
        earthaccess, "search_data", lambda **kw: [g] if kw.get("concept_id") else []
    )
    monkeypatch.setattr(earthaccess, "search_datasets", _StrictMock("search_datasets"))

    with pytest.raises(click.UsageError) as exc:
        resolve_target(tmp_state_path, "G-CMR", "direct")
    assert "no direct data link" in str(exc.value)
    assert "--access external" in str(exc.value)


def test_resolve_target_granule_not_found_anywhere(
    tmp_state_path: Path, monkeypatch
) -> None:
    from vzc.state._io import save_state
    from tests.conftest import make_state

    save_state(make_state(), tmp_state_path)

    import earthaccess

    monkeypatch.setattr(earthaccess, "search_data", lambda **kw: [])
    monkeypatch.setattr(earthaccess, "search_datasets", _StrictMock("search_datasets"))

    with pytest.raises(click.UsageError) as exc:
        resolve_target(tmp_state_path, "G-MISSING", "direct")
    assert "not found in survey state or CMR" in str(exc.value)


# ---------------------------------------------------------------------------
# resolve_target — collection input
# ---------------------------------------------------------------------------


def test_resolve_target_collection_db_with_granules(
    tmp_state_path: Path, monkeypatch
) -> None:
    """State has both collection row and a sampled granule → zero CMR calls."""
    from vzc.state._io import save_state
    from tests.conftest import make_collection, make_granule, make_state

    now = datetime.now(timezone.utc)
    state = make_state(
        collections=[
            make_collection(
                "C-FULL",
                short_name="n",
                daac="NSIDC",
                format_family="HDF5",
                format_declared="HDF5",
                processing_level="L2",
            )
        ],
        granules=[
            make_granule(
                "C-FULL",
                "G-FULL-1",
                s3_url="s3://b/file1.h5",
                https_url="https://b/file1.h5",
                stratification_bin=1,
                sampled_at=now,
            ),
            make_granule(
                "C-FULL",
                "G-FULL-0",
                s3_url="s3://b/file0.h5",
                https_url="https://b/file0.h5",
                stratification_bin=0,
                sampled_at=now,
            ),
        ],
    )
    save_state(state, tmp_state_path)

    import earthaccess

    monkeypatch.setattr(earthaccess, "search_data", _StrictMock("search_data"))
    monkeypatch.setattr(earthaccess, "search_datasets", _StrictMock("search_datasets"))

    target = resolve_target(tmp_state_path, "C-FULL", "direct")
    assert target.source == "db"
    assert target.kind == "collection"
    # Lowest stratification_bin first.
    assert target.granule_concept_id == "G-FULL-0"
    assert target.data_url == "s3://b/file0.h5"
    assert target.sniffed_family == FormatFamily.HDF5


def test_resolve_target_collection_db_no_granules(
    tmp_state_path: Path, monkeypatch
) -> None:
    """State has the collection but no granules → one search_data call only."""
    from vzc.state._io import save_state
    from tests.conftest import make_collection, make_state

    state = make_state(
        collections=[
            make_collection(
                "C-SKIPPED",
                short_name="n",
                daac="ASF",
                format_family=None,
                format_declared="mystery format",
                processing_level="L1",
                skip_reason="format_unknown",
            )
        ]
    )
    save_state(state, tmp_state_path)

    import earthaccess

    g = _FakeGranule(
        concept_id="G-CMR",
        provider="ASF",
        direct_url="s3://asf/foo.nc",
        external_url=None,
        declared_format="NetCDF-4",
    )
    calls = {"search_data": 0}

    def fake_search_data(*, concept_id: str, count: int = 1) -> list[_FakeGranule]:
        calls["search_data"] += 1
        return [g]

    monkeypatch.setattr(earthaccess, "search_data", fake_search_data)
    monkeypatch.setattr(earthaccess, "search_datasets", _StrictMock("search_datasets"))

    target = resolve_target(tmp_state_path, "C-SKIPPED", "direct")
    assert target.source == "cmr"
    assert target.granule_concept_id == "G-CMR"
    assert target.data_url == "s3://asf/foo.nc"
    assert target.daac == "ASF"  # from DB
    assert target.sniffed_family == FormatFamily.NETCDF4
    assert calls["search_data"] == 1


def test_resolve_target_collection_no_db_row(tmp_state_path: Path, monkeypatch) -> None:
    """No state row → search_datasets + search_data (two CMR calls)."""
    from vzc.state._io import save_state
    from tests.conftest import make_state

    save_state(make_state(), tmp_state_path)

    import earthaccess

    g = _FakeGranule(
        concept_id="G-CMR",
        provider="GES_DISC",
        direct_url="s3://gesdisc/x.h5",
        external_url=None,
        declared_format="HDF5",
    )
    calls = {"search_data": 0, "search_datasets": 0}

    def fake_search_data(*, concept_id: str, count: int = 1) -> list[_FakeGranule]:
        calls["search_data"] += 1
        return [g]

    def fake_search_datasets(*, concept_id: str, count: int = 1) -> list[Any]:
        calls["search_datasets"] += 1
        return [SimpleNamespace(concept_id=concept_id)]

    monkeypatch.setattr(earthaccess, "search_data", fake_search_data)
    monkeypatch.setattr(earthaccess, "search_datasets", fake_search_datasets)

    target = resolve_target(tmp_state_path, "C-NEW", "direct")
    assert target.source == "cmr"
    assert calls["search_datasets"] == 1
    assert calls["search_data"] == 1
    assert target.provider == "GES_DISC"


# ---------------------------------------------------------------------------
# generate_script
# ---------------------------------------------------------------------------


def _target_collection(
    *, family: FormatFamily | None = FormatFamily.NETCDF4
) -> ProbeTarget:
    return ProbeTarget(
        kind="collection",
        collection_concept_id="C123-DAAC",
        granule_concept_id="G456-DAAC",
        data_url="s3://bucket/path/file.nc",
        provider="POCLOUD",
        sniffed_family=family,
        daac="POCLOUD",
        source="db",
    )


def _target_granule(*, url: str = "https://archive.example/x.nc") -> ProbeTarget:
    return ProbeTarget(
        kind="granule",
        collection_concept_id="C-X",
        granule_concept_id="G456-DAAC",
        data_url=url,
        provider=None,
        sniffed_family=FormatFamily.NETCDF4,
        daac="DAAC",
        source="cmr",
    )


def test_generate_script_collection_sniffed_compiles() -> None:
    script = generate_script(_target_collection())
    _assert_compiles(script)
    # Section markers in the documented order.
    markers = [
        "# --- imports ---",
        "# --- earthaccess login ---",
        "# --- collection UMM ---",
        "# --- granule UMM ---",
        "# --- store construction ---",
        "# --- inspect ---",
    ]
    positions = [script.index(m) for m in markers]
    assert positions == sorted(positions)


def test_generate_script_unsniffed_format_skips_inspect() -> None:
    script = generate_script(_target_collection(family=None))
    _assert_compiles(script)
    assert "# format unknown" in script
    assert "# inspect_url(" in script
    # The actual call line is commented out.
    inspect_lines = [line for line in script.splitlines() if "inspect_url(" in line]
    assert all(line.lstrip().startswith("#") for line in inspect_lines)


def test_generate_script_granule_input_omits_collection_block() -> None:
    script = generate_script(_target_granule())
    _assert_compiles(script)
    assert "# --- collection UMM ---" not in script
    assert "# --- granule UMM ---" in script


def _assert_imports_resolve(script: str) -> None:
    """Every import statement in a generated script must resolve.

    Walks the AST (so imports nested inside ``main`` count too) and checks
    each module and imported name against the installed environment. Guards
    against the templates referencing names that no longer exist.
    """
    for node in ast.walk(ast.parse(script)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                importlib.import_module(alias.name)
        elif isinstance(node, ast.ImportFrom):
            assert node.module is not None
            mod = importlib.import_module(node.module)
            for alias in node.names:
                if not hasattr(mod, alias.name):
                    importlib.import_module(f"{node.module}.{alias.name}")


def test_generate_script_imports_resolve() -> None:
    _assert_imports_resolve(generate_script(_target_collection()))
    _assert_imports_resolve(generate_script(_target_granule()))


def test_investigate_script_imports_resolve() -> None:
    from vzc.pipeline._investigate import _generate_virtual_script

    _assert_imports_resolve(_generate_virtual_script(_target_granule(), None))


def test_generate_script_s3_imports_s3store() -> None:
    script = generate_script(_target_collection())
    assert "from obstore.store import S3Store" in script
    assert "HTTPStore" not in script


def test_generate_script_https_imports_httpstore() -> None:
    script = generate_script(_target_granule(url="https://archive.example/x.nc"))
    assert "from obstore.store import HTTPStore" in script
    assert "HTTPStore.from_url" in script
    assert "S3Store" not in script

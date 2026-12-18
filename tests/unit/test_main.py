"""Unit tests for vzc.__main__ Click commands."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from click.testing import CliRunner

from vzc.cmr import _opendap as opendap
from vzc.state._io import load_state, save_state
from tests.conftest import make_collection, make_granule, make_state


@pytest.fixture(autouse=True)
def _stub_opendap_service_ids(monkeypatch):
    opendap.cloud_opendap_service_ids.cache_clear()
    monkeypatch.setattr(
        "vzc.cmr._discover.cloud_opendap_service_ids",
        lambda: frozenset(),
    )
    yield
    opendap.cloud_opendap_service_ids.cache_clear()


def _umm(
    cid: str,
    *,
    fmt: str | None = "NetCDF-4",
    plevel: str | None = "L3",
    daac: str = "PODAAC",
    sn: str = "FOO",
    ver: str = "1",
) -> dict[str, Any]:
    archive: dict[str, Any] = {}
    if fmt is not None:
        archive["FileDistributionInformation"] = [{"Format": fmt}]
    inner: dict[str, Any] = {
        "ShortName": sn,
        "Version": ver,
        "DataCenters": [{"ShortName": daac}],
        "ArchiveAndDistributionInformation": archive,
    }
    if plevel is not None:
        inner["ProcessingLevel"] = {"Id": plevel}
    return {"meta": {"concept-id": cid, "provider-id": daac}, "umm": inner}


class _FakeColl:
    def __init__(self, d: dict[str, Any]) -> None:
        self.render_dict = d


def _seed_state(state_path: Path, **kwargs: Any) -> None:
    state = make_state(**kwargs)
    save_state(state, state_path)


def _seed_skipped_collection(state_path: Path) -> None:
    _seed_state(
        state_path,
        collections=[
            make_collection(
                "C-SKIPPED",
                short_name="n",
                daac="ASF",
                format_family=None,
                format_declared="mystery",
                processing_level="L1",
                skip_reason="format_unknown",
            )
        ],
    )


def _seed_unattempted_collection(state_path: Path) -> None:
    _seed_state(
        state_path,
        collections=[make_collection("C-LIVE", short_name="n")],
    )


def _write_attempt_shard_for_collection(
    results_dir: Path, *, collection_concept_id: str, success: bool
) -> None:
    from vzc.pipeline._attempt import _SCHEMA

    shard_dir = results_dir / "DAAC=PODAAC"
    shard_dir.mkdir(parents=True, exist_ok=True)
    cols = {f.name: [] for f in _SCHEMA}
    cols["collection_concept_id"].append(collection_concept_id)
    cols["granule_concept_id"].append("G-OK")
    cols["daac"].append("PODAAC")
    cols["format_family"].append("NetCDF4")
    cols["parser"].append("HDFParser")
    cols["attempted_at"].append(datetime.now(timezone.utc))
    cols["parse_success"].append(success)
    cols["parse_error_type"].append(None if success else "OSError")
    cols["parse_error_message"].append(None if success else "boom")
    cols["parse_error_traceback"].append(None)
    cols["parse_duration_s"].append(0.1)
    cols["dataset_success"].append(success)
    cols["dataset_error_type"].append(None)
    cols["dataset_error_message"].append(None)
    cols["dataset_error_traceback"].append(None)
    cols["dataset_duration_s"].append(0.0)
    cols["datatree_success"].append(None)
    cols["datatree_error_type"].append(None)
    cols["datatree_error_message"].append(None)
    cols["datatree_error_traceback"].append(None)
    cols["datatree_duration_s"].append(0.0)
    cols["success"].append(success)
    cols["override_applied"].append(False)
    cols["timed_out"].append(False)
    cols["timed_out_phase"].append(None)
    cols["duration_s"].append(0.1)
    cols["fingerprint"].append(None)
    for name in cols:
        if name.startswith("read_"):
            cols[name].append(None)
    pq.write_table(pa.table(cols, schema=_SCHEMA), shard_dir / "part-0000.parquet")


# ---------------------------------------------------------------------------
# investigate (replaces probe + repro)
# ---------------------------------------------------------------------------


def _seed_full_collection(state_path: Path) -> None:
    _seed_state(
        state_path,
        collections=[make_collection("C-FULL", short_name="n")],
        granules=[
            make_granule(
                "C-FULL",
                "G-FULL-0",
                s3_url="s3://b/file0.h5",
                https_url="https://b/file0.h5",
                sampled_at=datetime.now(timezone.utc),
            )
        ],
    )


def test_investigate_native_writes_script_to_out_path(
    tmp_path: Path, monkeypatch
) -> None:
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    state_path = tmp_path / "output" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    out_path = tmp_path / "probes" / "investigate.py"
    _seed_full_collection(state_path)

    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["investigate", "C-FULL", "--mode", "native", "--out", str(out_path)],
    )
    assert result.exit_code == 0, result.output
    text = out_path.read_text()
    assert "# --- imports ---" in text
    assert "C-FULL" in text


def test_investigate_native_to_stdout(tmp_path: Path, monkeypatch) -> None:
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    state_path = tmp_path / "output" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    _seed_full_collection(state_path)

    runner = CliRunner()
    result = runner.invoke(cli, ["investigate", "C-FULL", "--mode", "native"])
    assert result.exit_code == 0, result.output
    assert "# --- imports ---" in result.output
    assert "C-FULL" in result.output


def test_investigate_virtual_to_stdout(tmp_path: Path, monkeypatch) -> None:
    """Default mode (virtual) emits a script that imports attempt_one."""
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    state_path = tmp_path / "output" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    _seed_full_collection(state_path)

    runner = CliRunner()
    result = runner.invoke(cli, ["investigate", "C-FULL", "--access", "direct"])
    assert result.exit_code == 0, result.output
    assert "from vzc.pipeline._attempt import attempt_one" in result.output
    assert "C-FULL" in result.output


# ---------------------------------------------------------------------------
# discover --list
# ---------------------------------------------------------------------------


def _patch_search(monkeypatch, dicts: list[dict[str, Any]]) -> None:
    fake = MagicMock(return_value=[_FakeColl(d) for d in dicts])
    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake)


def test_discover_list_none_emits_only_aggregate(tmp_path: Path, monkeypatch) -> None:
    from vzc.__main__ import cli

    _patch_search(monkeypatch, [_umm("C1-PODAAC"), _umm("C2-PODAAC", fmt="PDF")])

    runner = CliRunner()
    result = runner.invoke(
        cli, ["discover", "--limit", "2", "--list", "none", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "discover (dry-run): 2 collections" in result.output
    assert "rank" not in result.output
    assert "concept_id" not in result.output
    assert "C1-PODAAC" not in result.output


def test_discover_list_array_excludes_skipped(tmp_path: Path, monkeypatch) -> None:
    from vzc.__main__ import cli

    _patch_search(
        monkeypatch,
        [
            _umm("C-OK-PODAAC"),
            _umm("C-SKIP-PODAAC", fmt="PDF"),
        ],
    )

    runner = CliRunner()
    result = runner.invoke(
        cli, ["discover", "--limit", "2", "--list", "array", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "C-OK-PODAAC" in result.output
    assert "C-SKIP-PODAAC" not in result.output
    assert "rank" in result.output
    assert "usage_score" in result.output
    assert "non_array_format" not in result.output


def test_discover_list_all_includes_skip_reason_column(
    tmp_path: Path, monkeypatch
) -> None:
    from vzc.__main__ import cli

    _patch_search(
        monkeypatch,
        [
            _umm("C-OK-PODAAC"),
            _umm("C-SKIP-PODAAC", fmt="PDF"),
        ],
    )

    runner = CliRunner()
    result = runner.invoke(
        cli, ["discover", "--limit", "2", "--list", "all", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "C-OK-PODAAC" in result.output
    assert "C-SKIP-PODAAC" in result.output
    assert "non_array_format" in result.output
    assert "https://search.earthdata.nasa.gov/search?q=C-OK-PODAAC" in result.output


def test_discover_list_includes_opendap_column(tmp_path: Path, monkeypatch) -> None:
    from vzc.__main__ import cli

    monkeypatch.setattr(
        "vzc.cmr._discover.cloud_opendap_service_ids",
        lambda: frozenset({"S-OPENDAP"}),
    )
    od_umm = _umm("C-OD-PODAAC", sn="WITHDMRPP")
    od_umm["meta"]["associations"] = {"services": ["S-OPENDAP"]}
    no_umm = _umm("C-NO-PODAAC", sn="NODMRPP")

    _patch_search(monkeypatch, [od_umm, no_umm])

    runner = CliRunner()
    result = runner.invoke(
        cli, ["discover", "--limit", "2", "--list", "array", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "opendap" in result.output
    out = result.output
    od_line = next(line for line in out.splitlines() if "C-OD-PODAAC" in line)
    no_line = next(line for line in out.splitlines() if "C-NO-PODAAC" in line)
    assert " Y " in f" {od_line} "
    assert " Y " not in f" {no_line} "


def test_discover_list_skipped_shows_breakdown_and_table(
    tmp_path: Path, monkeypatch
) -> None:
    from vzc.__main__ import cli

    _patch_search(
        monkeypatch,
        [
            _umm("C-OK-PODAAC"),
            _umm("C-PDF-PODAAC", fmt="PDF"),
            _umm("C-NULL-PODAAC", fmt=None),
        ],
    )

    runner = CliRunner()
    result = runner.invoke(
        cli, ["discover", "--limit", "3", "--list", "skipped", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "Skipped collections by format:" in result.output
    assert "C-OK-PODAAC" not in result.output
    assert "C-PDF-PODAAC" in result.output
    assert "C-NULL-PODAAC" in result.output
    assert "non_array_format" in result.output
    assert "format_unknown" in result.output


def test_discover_list_top_mode_sorts_by_rank(tmp_path: Path, monkeypatch) -> None:
    from vzc.__main__ import cli

    monkeypatch.setattr(
        "vzc.cmr._popularity.all_top_collection_ids",
        lambda providers, num_per_provider=100: [
            ("C-HIGH-POCLOUD", 18000),
            ("C-MID-POCLOUD", 9000),
            ("C-LOW-POCLOUD", 100),
        ],
    )
    _patch_search(
        monkeypatch,
        [
            _umm("C-HIGH-POCLOUD", sn="HIGH"),
            _umm("C-MID-POCLOUD", sn="MID"),
            _umm("C-LOW-POCLOUD", sn="LOW"),
        ],
    )

    runner = CliRunner()
    result = runner.invoke(
        cli, ["discover", "--top-per-provider", "3", "--list", "array", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "18000" in result.output
    assert "9000" in result.output
    assert "100" in result.output
    out = result.output
    assert out.index("C-HIGH-POCLOUD") < out.index("C-MID-POCLOUD")
    assert out.index("C-MID-POCLOUD") < out.index("C-LOW-POCLOUD")


def test_discover_list_persists_state_when_not_dry_run(
    tmp_path: Path, monkeypatch
) -> None:
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    state_path = tmp_path / "output" / "state.json"
    _patch_search(monkeypatch, [_umm("C1-PODAAC")])

    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "discover",
            "--limit",
            "1",
            "--list",
            "array",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "C1-PODAAC" in result.output

    state = load_state(state_path)
    assert len(state.collections) == 1
    assert state.run_meta.get("sampling_mode") == "limit=1"


# ---------------------------------------------------------------------------
# discover --short-names
# ---------------------------------------------------------------------------


def _patch_short_name_search(
    monkeypatch, catalog: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Patch ``search_datasets`` to filter ``catalog`` by short_name/version."""
    calls: list[dict[str, Any]] = []

    def fake(**kwargs: Any) -> list[_FakeColl]:
        calls.append(kwargs)
        return [
            _FakeColl(d)
            for d in catalog
            if d["umm"]["ShortName"] == kwargs["short_name"]
            and kwargs.get("version") in (None, d["umm"]["Version"])
        ]

    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake)
    return calls


def test_discover_short_names_dry_run_reports_unresolved_rows(
    tmp_path: Path, monkeypatch
) -> None:
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    calls = _patch_short_name_search(
        monkeypatch,
        [
            _umm("C-ATL03-NSIDC_CPRD", sn="ATL03", ver="007"),
            _umm("C-MULTI1-POCLOUD", sn="MULTI", ver="1"),
            _umm("C-MULTI2-POCLOUD", sn="MULTI", ver="2", fmt="PDF"),
        ],
    )
    csv_path = tmp_path / "inventory.csv"
    csv_path.write_text(
        "sensor,short_name,version,level\n"
        "ICESat-2/ATLAS,ATL03,007,L2A\n"
        "x,GONE,3,L2\n"
        "x,MULTI,,L3\n"
    )

    runner = CliRunner()
    result = runner.invoke(
        cli,
        ["discover", "--short-names", str(csv_path), "--list", "all", "--dry-run"],
    )
    assert result.exit_code == 0, result.output
    assert len(calls) == 3
    assert "discover (dry-run): 3 collections (2 array-like, 1 skipped" in result.output
    assert "short-names: 3 rows (1 resolved, 1 ambiguous, 1 unmatched)" in result.output
    assert "  unmatched: GONE v3" in result.output
    assert (
        "  ambiguous: MULTI matched 2 collections, all kept "
        "(C-MULTI1-POCLOUD v1, C-MULTI2-POCLOUD v2)" in result.output
    )
    # --list renders the matched collections like any other mode.
    assert "https://search.earthdata.nasa.gov/search?q=C-ATL03-NSIDC_CPRD" in (
        result.output
    )
    assert not (tmp_path / "output").exists()


def test_discover_short_names_persists_state_when_not_dry_run(
    tmp_path: Path, monkeypatch
) -> None:
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    _patch_short_name_search(
        monkeypatch, [_umm("C-ATL03-NSIDC_CPRD", sn="ATL03", ver="007")]
    )
    csv_path = tmp_path / "inventory.csv"
    csv_path.write_text("short_name,version\nATL03,007\nGONE,3\n")

    runner = CliRunner()
    result = runner.invoke(
        cli, ["discover", "--short-names", str(csv_path), "--list", "array"]
    )
    assert result.exit_code == 0, result.output
    assert "discover: 1 collections" in result.output
    assert "short-names: 2 rows (1 resolved, 0 ambiguous, 1 unmatched)" in result.output
    assert "  unmatched: GONE v3" in result.output
    assert "C-ATL03-NSIDC_CPRD" in result.output

    state = load_state(tmp_path / "output" / "state.json")
    assert [c.concept_id for c in state.collections] == ["C-ATL03-NSIDC_CPRD"]
    assert state.run_meta.get("sampling_mode") == "short-names=inventory.csv"


@pytest.mark.parametrize(
    "other", [["--limit", "5"], ["--top", "5"], ["--top-per-provider", "5"]]
)
def test_discover_short_names_is_mutually_exclusive_with_scope_flags(
    tmp_path: Path, monkeypatch, other: list[str]
) -> None:
    from vzc.__main__ import cli

    calls = _patch_short_name_search(monkeypatch, [])
    csv_path = tmp_path / "names.csv"
    csv_path.write_text("short_name\nFOO\n")

    runner = CliRunner()
    result = runner.invoke(
        cli, ["discover", "--short-names", str(csv_path), *other, "--dry-run"]
    )
    assert result.exit_code == 2
    assert f"{other[0]}, --short-names are mutually exclusive" in result.output
    assert calls == []


def test_discover_short_names_csv_without_short_name_column_is_usage_error(
    tmp_path: Path, monkeypatch
) -> None:
    from vzc.__main__ import cli

    calls = _patch_short_name_search(monkeypatch, [])
    csv_path = tmp_path / "names.csv"
    csv_path.write_text("name,version\nFOO,1\n")

    runner = CliRunner()
    result = runner.invoke(cli, ["discover", "--short-names", str(csv_path)])
    assert result.exit_code == 2
    assert "--short-names" in result.output
    assert "no 'short_name' column" in result.output
    assert calls == []


def test_discover_skipped_flag_no_longer_accepted(tmp_path: Path, monkeypatch) -> None:
    from vzc.__main__ import cli

    _patch_search(monkeypatch, [_umm("C1-PODAAC")])

    runner = CliRunner()
    result = runner.invoke(cli, ["discover", "--limit", "1", "--skipped", "--dry-run"])
    assert result.exit_code != 0
    assert "no such option" in result.output.lower() or "--skipped" in result.output


def test_attempt_no_cache_only_flag_anymore() -> None:
    """``--cache-only`` was removed; --access external is cache-only by definition."""
    from vzc.__main__ import cli

    runner = CliRunner()
    result = runner.invoke(cli, ["attempt", "--cache-only"])
    assert result.exit_code != 0


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------


def _write_scores_csv(path: Path, *rows: dict[str, str]) -> Path:
    import csv

    fields = [
        "grade",
        "short_name",
        "blocker",
        "parses",
        "xarray_opens",
        "chunk_shape_stable",
        "concat_ok",
        "dtype_stable",
        "codec_stable",
        "vars_shared",
        "cf_stable",
    ]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({**dict.fromkeys(fields, "yes"), **row})
    return path


def test_compare_labels_a_surveyed_collection(tmp_path: Path, monkeypatch) -> None:
    """The survey fails to parse a collection the scores parsed: DISAGREE."""
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "output").mkdir()
    _seed_state(
        tmp_path / "output" / "state.json",
        collections=[make_collection("C-LIVE", short_name="PRODUCT")],
    )
    _write_attempt_shard_for_collection(
        tmp_path / "output" / "results", collection_concept_id="C-LIVE", success=False
    )
    scores = _write_scores_csv(
        tmp_path / "virtualizability.csv",
        {"grade": "A", "short_name": "PRODUCT", "blocker": "no blocker"},
        {"grade": "B", "short_name": "ELSEWHERE", "blocker": "T: no time dimension"},
    )

    result = CliRunner().invoke(cli, ["compare", "--scores", str(scores)])

    assert result.exit_code == 0, result.output
    assert "| DISAGREE | 1 |" in result.output
    assert "| NOT_COMPARABLE | 1 |" in result.output
    assert "| PRODUCT | C-LIVE | A |" in result.output


def test_compare_writes_to_out_path(tmp_path: Path, monkeypatch) -> None:
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "output").mkdir()
    _seed_state(
        tmp_path / "output" / "state.json",
        collections=[make_collection("C-LIVE", short_name="PRODUCT")],
    )
    _write_attempt_shard_for_collection(
        tmp_path / "output" / "results", collection_concept_id="C-LIVE", success=True
    )
    scores = _write_scores_csv(
        tmp_path / "virtualizability.csv",
        {"grade": "A", "short_name": "PRODUCT", "blocker": "no blocker"},
    )
    out = tmp_path / "comparison.md"

    result = CliRunner().invoke(
        cli, ["compare", "--scores", str(scores), "--out", str(out)]
    )

    assert result.exit_code == 0, result.output
    # One granule: parse and open agree, the cross-granule columns go unchecked.
    assert "| BLIND_SPOT | 1 |" in out.read_text()


def test_compare_rejects_a_csv_without_the_scores_columns(
    tmp_path: Path, monkeypatch
) -> None:
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "output").mkdir()
    _seed_state(tmp_path / "output" / "state.json")
    bad = tmp_path / "inventory.csv"
    bad.write_text("sensor,short_name,version\nx,PRODUCT,1\n")

    result = CliRunner().invoke(cli, ["compare", "--scores", str(bad)])

    assert result.exit_code != 0
    assert "virtualizability.csv" in result.output


def test_attempt_read_check_needs_the_local_cache(tmp_path: Path, monkeypatch) -> None:
    """Only --access external has the granule on disk to compare against."""
    from vzc.__main__ import cli

    monkeypatch.chdir(tmp_path)
    (tmp_path / "output").mkdir()
    _seed_state(tmp_path / "output" / "state.json")

    result = CliRunner().invoke(cli, ["attempt", "--access", "direct", "--read-check"])

    assert result.exit_code != 0
    assert "--access external" in result.output

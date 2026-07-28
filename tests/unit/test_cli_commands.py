"""CliRunner tests for CLI command bodies plus the `_attempt_summary` branches.

The `attempt` happy path already has CLI coverage in ``test_attempt.py``
(``test_attempt_cli_locked_sample_runs``); here we cover the remaining
command bodies (``sample``, ``prefetch``, ``render``, ``run``) and the
`attempt` error path, all with the underlying pipeline functions stubbed —
these are wiring tests, not pipeline tests.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from click.testing import CliRunner

from tests.conftest import make_collection, make_granule, make_state
from vzc.__main__ import cli
from vzc.cli._summaries import _attempt_summary
from vzc.pipeline._attempt import AttemptResult, ResultWriter
from vzc.state._io import save_state


def _all_output(result) -> str:
    """stdout plus stderr, tolerant of click versions that separate them."""
    out = result.output
    try:
        out += result.stderr
    except (ValueError, AttributeError):
        pass
    return out


# ---------------------------------------------------------------------------
# sample
# ---------------------------------------------------------------------------


def test_sample_cli_wires_n_bins_and_prints_summary(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import vzc.cmr._sample as sample_mod

    calls: dict = {}

    def fake_sample(*, n_bins: int) -> int:
        calls["n_bins"] = n_bins
        return 1

    monkeypatch.setattr(sample_mod, "sample", fake_sample)
    state = make_state(
        collections=[make_collection("C1")],
        granules=[make_granule("C1", "G1")],
    )
    (tmp_path / "output").mkdir()
    save_state(state, tmp_path / "output" / "state.json")

    result = CliRunner().invoke(cli, ["sample", "--n-bins", "3"])
    assert result.exit_code == 0, result.output
    assert calls == {"n_bins": 3}
    assert "sample: 1 granules across 1 collections" in result.output


# ---------------------------------------------------------------------------
# prefetch
# ---------------------------------------------------------------------------


def test_prefetch_cli_wires_sizes_and_prints_summary(monkeypatch):
    import vzc.pipeline._prefetch as prefetch_mod

    captured: dict = {}

    def fake_prefetch(*, collection, max_granule_bytes, cache_max_bytes, verbose):
        captured.update(
            collection=collection,
            max_granule_bytes=max_granule_bytes,
            cache_max_bytes=cache_max_bytes,
            verbose=verbose,
        )
        return {
            "collections_considered": 3,
            "granules_fetched": 2,
            "bytes_added": 2 * 1024**3,
            "granules_failed": 1,
            "stopped_at_rank": None,
        }

    monkeypatch.setattr(prefetch_mod, "prefetch", fake_prefetch)
    result = CliRunner().invoke(
        cli, ["prefetch", "--cache-max-size", "10GB", "--max-granule-size", "5GB"]
    )
    assert result.exit_code == 0, result.output
    assert captured["cache_max_bytes"] == 10 * 1024**3
    assert captured["max_granule_bytes"] == 5 * 1024**3
    assert captured["collection"] is None
    assert "considered 3 collection(s)" in result.output
    assert "fetched 2 granule(s) (2.0 GB added)" in result.output
    assert "1 failure(s)" in result.output
    assert "cap not reached" in result.output


def test_prefetch_cli_reports_cap_stop_and_oversize_skips(monkeypatch):
    import vzc.pipeline._prefetch as prefetch_mod

    def fake_prefetch(**kw):
        return {
            "collections_considered": 5,
            "granules_fetched": 4,
            "bytes_added": 0,
            "granules_failed": 0,
            "stopped_at_rank": 7,
            "collections_skipped_oversize": 2,
        }

    monkeypatch.setattr(prefetch_mod, "prefetch", fake_prefetch)
    result = CliRunner().invoke(cli, ["prefetch"])
    assert result.exit_code == 0, result.output
    assert "2 skipped (oversize)" in result.output
    assert "stopped at popularity rank 7" in result.output


# ---------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------


def test_render_cli_default_reports_report_path_only(monkeypatch):
    from vzc.render import _orchestrate as orch_mod

    calls: dict = {}

    def fake_render(*, from_data, history):
        calls.update(from_data=from_data, history=history)
        return None

    monkeypatch.setattr(orch_mod, "render", fake_render)
    result = CliRunner().invoke(cli, ["render"])
    assert result.exit_code == 0, result.output
    assert calls == {"from_data": None, "history": False}
    assert "Wrote docs/results/index.md" in result.output
    assert "history.md" not in result.output


def test_render_cli_history_surfaces_drift_warning(monkeypatch):
    """The locked-sample-drift warning from run_history must reach the
    operator, not be silently discarded."""
    from vzc.render import _orchestrate as orch_mod

    warning = (
        "WARNING: locked_sample_sha256 drift across summaries: "
        "['aaa', 'bbb']. Snapshots are not directly comparable."
    )
    monkeypatch.setattr(orch_mod, "render", lambda *, from_data, history: warning)
    result = CliRunner().invoke(cli, ["render", "--history"])
    assert result.exit_code == 0, result.output
    assert "Wrote docs/results/index.md" in result.output
    assert "Wrote docs/results/history.md" in result.output
    assert "locked_sample_sha256 drift" in _all_output(result)


def test_render_cli_passes_from_data(monkeypatch, tmp_path: Path):
    from vzc.render import _orchestrate as orch_mod

    calls: dict = {}
    monkeypatch.setattr(
        orch_mod,
        "render",
        lambda *, from_data, history: calls.update(from_data=from_data) or None,
    )
    digest = tmp_path / "x.summary.json"
    digest.write_text("{}")
    result = CliRunner().invoke(cli, ["render", "--from-data", str(digest)])
    assert result.exit_code == 0, result.output
    assert calls["from_data"] == digest


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def test_run_cli_wires_options_and_reports_digest(monkeypatch):
    import vzc.snapshot as snapshot_mod

    captured: dict = {}

    def fake_run(*, snapshot_date, label, description, access):
        captured.update(
            snapshot_date=snapshot_date,
            label=label,
            description=description,
            access=access,
        )
        return Path("docs/results/history/2026-05-01.summary.json")

    monkeypatch.setattr(snapshot_mod, "run", fake_run)
    result = CliRunner().invoke(
        cli,
        ["run", "--snapshot-date", "2026-05-01", "--access", "direct"],
    )
    assert result.exit_code == 0, result.output
    assert captured == {
        "snapshot_date": "2026-05-01",
        "label": None,
        "description": None,
        "access": "direct",
    }
    assert "wrote docs/results/history/2026-05-01.summary.json" in result.output


def test_run_cli_snapshot_error_is_clean_failure(monkeypatch):
    import vzc.snapshot as snapshot_mod

    def fake_run(**kw):
        raise snapshot_mod.SnapshotError("--description requires --label")

    monkeypatch.setattr(snapshot_mod, "run", fake_run)
    result = CliRunner().invoke(cli, ["run", "--description", "oops"])
    assert result.exit_code != 0
    assert "--description requires --label" in _all_output(result)
    # ClickException renders a message, not a traceback.
    assert "Traceback" not in _all_output(result)


# ---------------------------------------------------------------------------
# attempt (error path; happy path is covered in test_attempt.py)
# ---------------------------------------------------------------------------


def test_attempt_cli_consecutive_forbidden_exits_nonzero(monkeypatch):
    import vzc.pipeline._attempt as attempt_mod

    def fake_attempt(*, access, timeout_s, read_check=False):
        raise attempt_mod.ConsecutiveForbiddenError(
            "5 consecutive direct-S3 requests returned 403/Forbidden."
        )

    monkeypatch.setattr(attempt_mod, "attempt", fake_attempt)
    result = CliRunner().invoke(cli, ["attempt", "--access", "direct"])
    assert result.exit_code != 0
    assert "403" in _all_output(result)


# ---------------------------------------------------------------------------
# _attempt_summary branches
# ---------------------------------------------------------------------------


def _result_row(granule: str, *, success: bool) -> AttemptResult:
    return AttemptResult(
        collection_concept_id="C1",
        granule_concept_id=granule,
        daac="PODAAC",
        format_family="NetCDF4",
        attempted_at=datetime.now(timezone.utc),
        parse_success=success,
        dataset_success=success if success else None,
        success=success,
    )


def _write_results(results_dir: Path, rows: list[AttemptResult]) -> None:
    writer = ResultWriter(results_dir, shard_size=100)
    for row in rows:
        writer.append(row)
    writer.close()


def _two_granule_state_path(tmp_path: Path) -> Path:
    state = make_state(
        collections=[make_collection("C1", num_granules=2)],
        granules=[
            make_granule("C1", "G1"),
            make_granule("C1", "G2", stratification_bin=1),
        ],
    )
    path = tmp_path / "state.json"
    save_state(state, path)
    return path


def test_attempt_summary_empty_granules_table(tmp_path: Path):
    path = tmp_path / "state.json"
    save_state(make_state(), path)
    line = _attempt_summary(path, tmp_path / "results", 0)
    assert "granules table is empty" in line


def test_attempt_summary_no_results_and_no_new_attempts(tmp_path: Path):
    path = _two_granule_state_path(tmp_path)
    line = _attempt_summary(path, tmp_path / "results", 0)
    assert "0 new attempts" in line
    assert "2 granules pending, 0 results written" in line


def test_attempt_summary_no_results_after_nonzero_run(tmp_path: Path):
    path = _two_granule_state_path(tmp_path)
    line = _attempt_summary(path, tmp_path / "results", 2)
    assert "2 new attempts" in line
    assert "no results written yet" in line


def test_attempt_summary_all_granules_already_complete(tmp_path: Path):
    path = _two_granule_state_path(tmp_path)
    results = tmp_path / "results"
    _write_results(
        results, [_result_row("G1", success=True), _result_row("G2", success=False)]
    )
    line = _attempt_summary(path, results, 0)
    assert "all 2 sampled granules already have results" in line


def test_attempt_summary_pending_granules_zero_run(tmp_path: Path):
    path = _two_granule_state_path(tmp_path)
    results = tmp_path / "results"
    _write_results(results, [_result_row("G1", success=True)])
    line = _attempt_summary(path, results, 0)
    assert "1 granules still pending" in line
    assert "1 already have results" in line


def test_attempt_summary_progress_counts(tmp_path: Path):
    path = _two_granule_state_path(tmp_path)
    results = tmp_path / "results"
    _write_results(
        results, [_result_row("G1", success=True), _result_row("G2", success=False)]
    )
    line = _attempt_summary(path, results, 2)
    assert "attempt: 2 new attempts" in line
    assert "2 of 2 total granules complete" in line
    assert "1 parsed, 1 datasetable, 1 fully succeeded" in line

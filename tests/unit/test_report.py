from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from vzc.core.taxonomy import SKIPPED_BY_OVERRIDE
from vzc.pipeline._cubability import fingerprint_to_json
from vzc.render._aggregate import _top_buckets
from vzc.render import collection_verdicts
from vzc.render._orchestrate import _run_render
from vzc.state._io import SCHEMA_VERSION, load_state, save_state
from tests.conftest import make_collection, make_state


_RESULT_SCHEMA = pa.schema(
    [
        ("collection_concept_id", pa.string()),
        ("granule_concept_id", pa.string()),
        ("daac", pa.string()),
        ("format_family", pa.string()),
        ("parser", pa.string()),
        ("attempted_at", pa.timestamp("us", tz="UTC")),
        ("parse_success", pa.bool_()),
        ("parse_error_type", pa.string()),
        ("parse_error_message", pa.string()),
        ("parse_error_traceback", pa.string()),
        ("parse_duration_s", pa.float64()),
        ("dataset_success", pa.bool_()),
        ("dataset_error_type", pa.string()),
        ("dataset_error_message", pa.string()),
        ("dataset_error_traceback", pa.string()),
        ("dataset_duration_s", pa.float64()),
        ("datatree_success", pa.bool_()),
        ("datatree_error_type", pa.string()),
        ("datatree_error_message", pa.string()),
        ("datatree_error_traceback", pa.string()),
        ("datatree_duration_s", pa.float64()),
        ("success", pa.bool_()),
        ("override_applied", pa.bool_()),
        ("timed_out", pa.bool_()),
        ("timed_out_phase", pa.string()),
        ("duration_s", pa.float64()),
        ("fingerprint", pa.string()),
        ("read_checked", pa.bool_()),
        ("read_equal", pa.int64()),
        ("read_different", pa.int64()),
        ("read_skipped", pa.int64()),
        ("read_different_variables", pa.string()),
        ("read_error", pa.string()),
    ]
)


def _write_results(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = {f.name: [r.get(f.name) for r in rows] for f in _RESULT_SCHEMA}
    pq.write_table(pa.table(cols, schema=_RESULT_SCHEMA), path)


def _row(
    cid: str,
    gid: str,
    *,
    parse_success: bool = True,
    dataset_success: bool | None = True,
    datatree_success: bool | None = None,
    parse_error_type: str | None = None,
    parse_error_message: str | None = None,
    dataset_error_type: str | None = None,
    dataset_error_message: str | None = None,
    datatree_error_type: str | None = None,
    datatree_error_message: str | None = None,
    fingerprint: str | None = None,
    now: datetime | None = None,
) -> dict:
    if now is None:
        now = datetime.now(timezone.utc)
    return {
        "collection_concept_id": cid,
        "granule_concept_id": gid,
        "daac": "PODAAC",
        "format_family": "NetCDF4",
        "parser": "HDFParser",
        "attempted_at": now,
        "parse_success": parse_success,
        "parse_error_type": parse_error_type,
        "parse_error_message": parse_error_message,
        "parse_error_traceback": None,
        "parse_duration_s": 0.1,
        "dataset_success": dataset_success,
        "dataset_error_type": dataset_error_type,
        "dataset_error_message": dataset_error_message,
        "dataset_error_traceback": None,
        "dataset_duration_s": 0.1 if dataset_success is not None else 0.0,
        "datatree_success": datatree_success,
        "datatree_error_type": datatree_error_type,
        "datatree_error_message": datatree_error_message,
        "datatree_error_traceback": None,
        "datatree_duration_s": 0.1 if datatree_success is not None else 0.0,
        "success": bool(
            parse_success and (dataset_success is True or datatree_success is True)
        ),
        "override_applied": False,
        "timed_out": False,
        "timed_out_phase": None,
        "duration_s": 0.2,
        "fingerprint": fingerprint,
    }


def _seed(
    state_path: Path, *collections, run_meta: dict[str, str] | None = None
) -> None:
    save_state(make_state(collections=list(collections), run_meta=run_meta), state_path)


def test_datatree_verdict_independent_of_dataset_verdict(
    tmp_state_path, tmp_results_dir
):
    _seed(tmp_state_path, make_collection("CTREE", num_granules=2))

    now = datetime.now(timezone.utc)
    rows = [
        _row(
            "CTREE",
            "G0",
            parse_success=True,
            dataset_success=False,
            datatree_success=True,
            dataset_error_type="ValueError",
            dataset_error_message="conflicting sizes for dimension",
            now=now,
        ),
        _row(
            "CTREE",
            "G1",
            parse_success=True,
            dataset_success=False,
            datatree_success=True,
            dataset_error_type="ValueError",
            dataset_error_message="conflicting sizes for dimension",
            now=now,
        ),
    ]
    _write_results(tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet", rows)

    verdicts = collection_verdicts(load_state(tmp_state_path), tmp_results_dir)
    by_id = {v["concept_id"]: v for v in verdicts}
    assert by_id["CTREE"]["parse_verdict"] == "all_pass"
    assert by_id["CTREE"]["dataset_verdict"] == "all_fail"
    assert by_id["CTREE"]["datatree_verdict"] == "all_pass"


def test_collection_verdicts_classifies_all_three(tmp_state_path, tmp_results_dir):
    _seed(
        tmp_state_path,
        make_collection("C_ALL", num_granules=5),
        make_collection("C_PART", num_granules=5),
        make_collection("C_NONE", num_granules=5),
        make_collection(
            "C_SKIP",
            format_family=None,
            format_declared="PDF",
            num_granules=5,
            skip_reason="non_array_format",
        ),
    )

    now = datetime.now(timezone.utc)
    rows = []
    for i in range(3):
        rows.append(
            _row("C_ALL", f"G{i}", parse_success=True, dataset_success=True, now=now)
        )
    rows.append(_row("C_PART", "G0", parse_success=True, dataset_success=True, now=now))
    rows.append(
        _row(
            "C_PART",
            "G1",
            parse_success=True,
            dataset_success=False,
            dataset_error_type="ValueError",
            dataset_error_message="codec not found",
            now=now,
        )
    )
    rows.append(
        _row(
            "C_PART",
            "G2",
            parse_success=True,
            dataset_success=False,
            dataset_error_type="ValueError",
            dataset_error_message="codec not found",
            now=now,
        )
    )
    for i in range(3):
        rows.append(
            _row(
                "C_NONE",
                f"G{i}",
                parse_success=False,
                dataset_success=None,
                parse_error_type="PermissionError",
                parse_error_message="403 Forbidden",
                now=now,
            )
        )
    _write_results(tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet", rows)

    verdicts = collection_verdicts(load_state(tmp_state_path), tmp_results_dir)
    by_id = {v["concept_id"]: v for v in verdicts}

    assert by_id["C_ALL"]["parse_verdict"] == "all_pass"
    assert by_id["C_ALL"]["dataset_verdict"] == "all_pass"
    assert by_id["C_PART"]["parse_verdict"] == "all_pass"
    assert by_id["C_PART"]["dataset_verdict"] == "partial_pass"
    assert by_id["C_NONE"]["parse_verdict"] == "all_fail"
    assert by_id["C_NONE"]["dataset_verdict"] == "not_attempted"
    assert by_id["C_SKIP"]["parse_verdict"] == "skipped"
    assert by_id["C_SKIP"]["dataset_verdict"] == "skipped"


def test_parse_fail_means_dataset_not_attempted(tmp_state_path, tmp_results_dir):
    _seed(
        tmp_state_path,
        make_collection(
            "C_FAIL", format_family="HDF4", format_declared="HDF", num_granules=2
        ),
    )

    now = datetime.now(timezone.utc)
    rows = [
        _row(
            "C_FAIL",
            "G0",
            parse_success=False,
            dataset_success=None,
            parse_error_type="NoParserAvailable",
            parse_error_message="no parser for HDF4",
            now=now,
        ),
        _row(
            "C_FAIL",
            "G1",
            parse_success=False,
            dataset_success=None,
            parse_error_type="NoParserAvailable",
            parse_error_message="no parser for HDF4",
            now=now,
        ),
    ]
    _write_results(tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet", rows)

    verdicts = collection_verdicts(load_state(tmp_state_path), tmp_results_dir)
    by_id = {v["concept_id"]: v for v in verdicts}
    assert by_id["C_FAIL"]["parse_verdict"] == "all_fail"
    assert by_id["C_FAIL"]["dataset_verdict"] == "not_attempted"


def _make_fp(time_hash: str, time_min: int, time_max: int) -> str:
    fp = {
        "dims": {"time": 10, "lat": 5, "lon": 10},
        "data_vars": {
            "temp": {
                "dtype": "float32",
                "dims": ["time", "lat", "lon"],
                "chunks": [1, 5, 10],
                "fill_value": None,
                "codecs": ["Blosc"],
            }
        },
        "coords": {
            "time": {
                "dtype": "int64",
                "dims": ["time"],
                "shape": [10],
                "values_hash": time_hash,
                "min": time_min,
                "max": time_max,
            },
            "lat": {
                "dtype": "float32",
                "dims": ["lat"],
                "shape": [5],
                "values_hash": "lathash",
                "min": -45.0,
                "max": 45.0,
            },
            "lon": {
                "dtype": "float32",
                "dims": ["lon"],
                "shape": [10],
                "values_hash": "lonhash",
                "min": -90.0,
                "max": 90.0,
            },
        },
    }
    return fingerprint_to_json(fp)


def test_render_report_includes_skipped_by_format_section(
    tmp_state_path, tmp_results_dir, tmp_path
):
    _seed(
        tmp_state_path,
        make_collection("CARR"),
        make_collection(
            "CPDF1",
            format_family=None,
            format_declared="PDF",
            skip_reason="non_array_format",
        ),
        make_collection(
            "CPDF2",
            format_family=None,
            format_declared="PDF",
            skip_reason="non_array_format",
        ),
        make_collection(
            "CGRIB",
            format_family=None,
            format_declared="GRIB",
            skip_reason="non_array_format",
        ),
    )

    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [_row("CARR", "G0")],
    )

    out = tmp_path / "report.md"
    _run_render(
        state=load_state(tmp_state_path), results_dir=tmp_results_dir, out_path=out
    )
    text = out.read_text()
    assert "## Skipped collections by declared format" in text
    assert "| Declared format | Reason | Collections |" in text
    pdf_idx = text.index("| PDF | non_array_format | 2 |")
    grib_idx = text.index("| GRIB | non_array_format | 1 |")
    assert pdf_idx < grib_idx
    assert "| NetCDF-4 |" not in text.split("## Phase 3")[0]


def test_render_report_reports_rescued_by_datatree_count(
    tmp_state_path, tmp_results_dir, tmp_path
):
    _seed(
        tmp_state_path,
        make_collection("CRESCUE", num_granules=2),
        make_collection("CCLEAN"),
    )

    now = datetime.now(timezone.utc)
    rows = [
        _row(
            "CRESCUE",
            "G0",
            parse_success=True,
            dataset_success=False,
            datatree_success=True,
            dataset_error_type="ValueError",
            dataset_error_message="conflicting sizes for dimension 'x'",
            now=now,
        ),
        _row(
            "CRESCUE",
            "G1",
            parse_success=True,
            dataset_success=False,
            datatree_success=True,
            dataset_error_type="ValueError",
            dataset_error_message="conflicting sizes for dimension 'x'",
            now=now,
        ),
        _row("CCLEAN", "G0", parse_success=True, dataset_success=True, now=now),
    ]
    _write_results(tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet", rows)

    out = tmp_path / "report.md"
    _run_render(
        state=load_state(tmp_state_path), results_dir=tmp_results_dir, out_path=out
    )
    text = out.read_text()
    assert (
        "**Rescued by Phase 4b:** 1 collection(s) that failed Phase 4a "
        "(`CONFLICTING_DIM_SIZES`) succeeded under Phase 4b." in text
    )


def test_render_report_includes_metadata_block(
    tmp_state_path, tmp_results_dir, tmp_path
):
    _seed(
        tmp_state_path,
        make_collection("C1"),
        run_meta={"sampling_mode": "top=200"},
    )

    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [_row("C1", "G1")],
    )

    out = tmp_path / "report.md"
    _run_render(
        state=load_state(tmp_state_path), results_dir=tmp_results_dir, out_path=out
    )
    text = out.read_text()

    header, _, rest = text.partition("## Overview")
    assert "**Generated:**" in header
    assert "**Survey tool:**" in header
    assert "**VirtualiZarr:**" in header
    assert "**Sampling mode:** top=200" in header
    assert "## Phase" not in header
    assert rest


def test_render_report_contains_counts(tmp_state_path, tmp_results_dir, tmp_path):
    _seed(
        tmp_state_path,
        make_collection("C1"),
        make_collection("C2", num_granules=2),
    )

    now = datetime.now(timezone.utc)
    fp1 = _make_fp("hash_a", 0, 9)
    fp2 = _make_fp("hash_b", 10, 19)
    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [
            _row("C1", "G1", fingerprint=fp1, now=now),
            _row("C2", "G2a", fingerprint=fp1, now=now),
            _row("C2", "G2b", fingerprint=fp2, now=now),
        ],
    )

    out = tmp_path / "report.md"
    _run_render(
        state=load_state(tmp_state_path), results_dir=tmp_results_dir, out_path=out
    )
    text = out.read_text()
    assert "Phase 3: Parsability" in text
    assert "Phase 4a: Datasetability" in text
    assert "Phase 4b: Datatreeability" in text
    assert "Phase 5: Cubability" in text
    assert "all_pass" in text
    assert "PODAAC" in text
    assert "NetCDF4" in text
    assert "FEASIBLE" in text
    assert "## Collections" in text
    assert (
        "| concept_id | daac | format | parse | dataset | datatree | cube | "
        "remedy tier | top_bucket |" in text
    )
    assert "| C1 |" in text
    assert "| C2 |" in text
    assert "Datatree Failure Taxonomy" in text
    assert 'src="figures/funnel.html"' in text
    assert (tmp_path / "figures").is_dir()
    assert (tmp_path / "figures" / "funnel.html").exists()
    assert (tmp_path / "figures" / "funnel.png").exists()


def test_render_report_incompatible_detection(
    tmp_state_path, tmp_results_dir, tmp_path
):
    _seed(tmp_state_path, make_collection("CINC", num_granules=2))

    now = datetime.now(timezone.utc)

    def _fp_incompatible(
        dtype: str, time_hash: str, time_min: str, time_max: str
    ) -> str:
        fp = {
            "dims": {"time": 10, "lat": 5},
            "data_vars": {
                "sst": {
                    "dtype": dtype,
                    "dims": ["time", "lat"],
                    "chunks": [1, 5],
                    "fill_value": None,
                    "codecs": [],
                }
            },
            "coords": {
                "time": {
                    "dtype": "int64",
                    "dims": ["time"],
                    "shape": [10],
                    "values_hash": time_hash,
                    "min": time_min,
                    "max": time_max,
                },
            },
        }
        return fingerprint_to_json(fp)

    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [
            _row(
                "CINC",
                "GA",
                fingerprint=_fp_incompatible("float32", "h1", "0", "9"),
                now=now,
            ),
            _row(
                "CINC",
                "GB",
                fingerprint=_fp_incompatible("float64", "h2", "10", "19"),
                now=now,
            ),
        ],
    )

    out = tmp_path / "report.md"
    _run_render(
        state=load_state(tmp_state_path), results_dir=tmp_results_dir, out_path=out
    )
    text = out.read_text()
    assert "INCOMPATIBLE" in text
    assert "dtype" in text


def test_taxonomy_counts_reports_granule_and_collection_counts(
    tmp_state_path, tmp_results_dir, tmp_path
):
    _seed(
        tmp_state_path,
        make_collection("C1", format_family="HDF4", format_declared="HDF"),
        make_collection("C2", format_family="HDF4", format_declared="HDF"),
    )

    now = datetime.now(timezone.utc)
    rows = []
    for cid in ["C1", "C2"]:
        for i in range(3):
            rows.append(
                _row(
                    cid,
                    f"{cid}-G{i}",
                    parse_success=False,
                    dataset_success=None,
                    parse_error_type="NoParserAvailable",
                    parse_error_message="No VirtualiZarr parser registered for HDF4",
                    now=now,
                )
            )
    _write_results(tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet", rows)

    out = tmp_path / "report.md"
    _run_render(
        state=load_state(tmp_state_path), results_dir=tmp_results_dir, out_path=out
    )
    text = out.read_text()
    assert "| NO_PARSER | 6 | 2 |" in text
    assert "| Bucket | Granules | Collections |" in text


def test_three_phase_daac_table_format(tmp_state_path, tmp_results_dir, tmp_path):
    _seed(tmp_state_path, make_collection("C1"))

    now = datetime.now(timezone.utc)
    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [_row("C1", "G1", now=now)],
    )

    out = tmp_path / "report.md"
    _run_render(
        state=load_state(tmp_state_path), results_dir=tmp_results_dir, out_path=out
    )
    text = out.read_text()
    assert "By DAAC" in text
    assert "Parsable" in text
    assert "Datasetable" in text
    assert "Datatreeable" in text
    assert "Cubable" in text
    assert "PODAAC" in text


def test_three_phase_table_handles_missing_concept_id_in_cube_results():
    from vzc.render._markdown import _render_three_phase_table
    from vzc.core.types import VerdictRow

    row: VerdictRow = {
        "concept_id": "C_MISSING",
        "daac": "PODAAC",
        "format_family": "NETCDF4",
        "skip_reason": None,
        "processing_level": "L3",
        "parse_verdict": "all_pass",
        "dataset_verdict": "all_pass",
        "datatree_verdict": "all_pass",
        "top_bucket": "",
    }

    lines = _render_three_phase_table([row], {}, "By DAAC", "daac")
    text = "\n".join(lines)
    assert "| PODAAC | 1/1 (100%) | 1/1 (100%) | 1/1 (100%) | 0/1 (0%) |" in text


def test_l2_collection_gets_excluded_by_policy_cubability(
    tmp_state_path, tmp_results_dir
):
    from vzc.pipeline._cubability import CubabilityVerdict
    from vzc.render._aggregate import (
        cubability_results as _cubability_results,
    )

    _seed(
        tmp_state_path,
        make_collection("C_L2", num_granules=2, processing_level="L2"),
        make_collection("C_L3", num_granules=2),
    )

    now = datetime.now(timezone.utc)
    fp = _make_fp("h", 0, 9)
    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [
            _row("C_L2", "G1", fingerprint=fp, now=now),
            _row("C_L2", "G2", fingerprint=fp, now=now),
            _row("C_L3", "G1", fingerprint=fp, now=now),
            _row("C_L3", "G2", fingerprint=fp, now=now),
        ],
    )

    state = load_state(tmp_state_path)
    verdicts = collection_verdicts(state, tmp_results_dir)
    cube_results = _cubability_results(tmp_results_dir, verdicts)

    assert cube_results["C_L2"].verdict == CubabilityVerdict.EXCLUDED_BY_POLICY
    assert "L2" in cube_results["C_L2"].reason
    assert cube_results["C_L3"].verdict != CubabilityVerdict.EXCLUDED_BY_POLICY


def test_export_then_from_data_produces_identical_report(
    tmp_state_path, tmp_results_dir, tmp_path
):
    """Export a JSON digest, then regenerate from it; the two reports must be identical."""
    _seed(
        tmp_state_path,
        make_collection("C1"),
        make_collection("C2", num_granules=2),
    )

    now = datetime.now(timezone.utc)
    fp1 = _make_fp("hash_a", 0, 9)
    fp2 = _make_fp("hash_b", 10, 19)
    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [
            _row("C1", "G1", fingerprint=fp1, now=now),
            _row("C2", "G2a", fingerprint=fp1, now=now),
            _row("C2", "G2b", fingerprint=fp2, now=now),
        ],
    )

    out1 = tmp_path / "index.md"
    digest = tmp_path / "summary.json"
    _run_render(
        state=load_state(tmp_state_path),
        results_dir=tmp_results_dir,
        out_path=out1,
        export_to=digest,
    )
    assert digest.exists(), "export_to did not create the digest file"

    out2 = tmp_path / "index2.md"
    _run_render(
        state=load_state(tmp_state_path),
        results_dir=tmp_results_dir,
        out_path=out2,
        from_data=digest,
    )

    text1 = out1.read_text()
    text2 = out2.read_text()
    assert text1 == text2, (
        "Report regenerated from digest differs from original.\n"
        f"First diff line: {next((left for left, right in zip(text1.splitlines(), text2.splitlines()) if left != right), 'length differs')}"
    )


# === Snapshot / preview / provenance tests ===


def _sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _locked_sample_payload() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "run_meta": {"sampling_mode": "top=1"},
        "collections": [
            {
                "concept_id": "C1-T",
                "daac": "X.DAAC",
                "provider": "PODAAC",
                "format_family": "NetCDF4",
                "processing_level": "L4",
                "short_name": "FOO",
                "version": "1.0",
            }
        ],
        "granules": [
            {
                "collection_concept_id": "C1-T",
                "granule_concept_id": "G1-T",
                "s3_url": "s3://b/k1",
                "https_url": "https://h/k1",
                "stratification_bin": 0,
                "n_total_at_sample": 100,
                "size_bytes": 100,
            }
        ],
    }


def test_top_buckets_ignores_operator_skip_marker():
    """A skip_dataset override is not a failure; it must not enter a bucket."""
    rows = [
        {
            "collection_concept_id": "C1",
            "parse_error_type": None,
            "dataset_error_type": SKIPPED_BY_OVERRIDE,
            "dataset_error_message": "phase skipped by collection override",
        }
    ]
    assert _top_buckets(rows) == {}


# Snapshot/provenance functionality (--locked-sample, --export, --snapshot-date,
# --label, --description, --no-render) moved from `report` to `run` in the CLI
# simplification. See tests/unit/test_snapshot.py for coverage of those flows.


def _diff_result(verdict, *kinds):
    from vzc.pipeline._cubability import (
        CubabilityResult,
        Difference,
        hardest_tier,
    )

    differences = [Difference(k, "temp", f"temp: {k.value}") for k in kinds]
    return CubabilityResult(
        verdict,
        concat_dim="time",
        differences=differences,
        remedy_tier=hardest_tier(differences),
    )


def _difference_report() -> str:
    from vzc.pipeline._cubability import (
        CubabilityResult,
        CubabilityVerdict,
        DifferenceKind,
    )
    from vzc.render._markdown import render_report

    cube_results = {
        "C_SAME": _diff_result(CubabilityVerdict.FEASIBLE),
        "C_TIME": _diff_result(
            CubabilityVerdict.FEASIBLE, DifferenceKind.TIME_ENCODING_DIFFERS
        ),
        "C_CODEC": _diff_result(
            CubabilityVerdict.INCOMPATIBLE,
            DifferenceKind.CODECS_DIFFER,
            DifferenceKind.FILL_VALUE_DIFFERS,
        ),
        "C_SKIPPED": CubabilityResult(CubabilityVerdict.NOT_ATTEMPTED),
    }
    verdicts = [
        {
            "concept_id": cid,
            "daac": "PODAAC",
            "format_family": "NETCDF4",
            "skip_reason": None,
            "processing_level": "3",
            "parse_verdict": "all_pass",
            "dataset_verdict": "all_pass",
            "datatree_verdict": "all_pass",
            "top_bucket": "",
        }
        for cid in cube_results
    ]
    return render_report(verdicts, {}, {}, cube_results, [], [])


def _table_row(text: str, first_cell: str) -> str:
    """The Markdown table row whose first cell is ``first_cell``."""
    rows = [line for line in text.splitlines() if line.startswith(f"| {first_cell} |")]
    assert len(rows) == 1, rows
    return rows[0]


def test_report_lists_each_difference_kind_with_its_collections():
    text = _difference_report()
    row = _table_row(text, "TIME_ENCODING_DIFFERS")
    assert "BUILD_OPTION" in row
    assert "C_TIME" in row
    row = _table_row(text, "CODECS_DIFFER")
    assert "PROTOTYPE" in row
    assert "C_CODEC" in row


def test_report_marks_which_differences_are_silent():
    text = _difference_report()
    assert _table_row(text, "FILL_VALUE_DIFFERS").split("|")[3].strip() == "yes"
    assert _table_row(text, "CODECS_DIFFER").split("|")[3].strip() == "no"


def test_collections_table_shows_the_remedy_tier():
    text = _difference_report()
    assert "BUILD_OPTION" in _table_row(text, "C_TIME")
    assert "PROTOTYPE" in _table_row(text, "C_CODEC")


def _two_era_results(tmp_state_path, tmp_results_dir, level: str):
    """One collection whose third granule uses another codec."""
    import json

    from vzc.render._aggregate import cubability_results

    _seed(
        tmp_state_path,
        make_collection("C_ERAS", num_granules=3, processing_level=level),
    )
    now = datetime.now(timezone.utc)
    later = json.loads(_make_fp("c", 20, 29))
    later["data_vars"]["temp"]["codecs"] = ["Zstd"]
    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [
            _row("C_ERAS", "G-2019", fingerprint=_make_fp("a", 0, 9), now=now),
            _row("C_ERAS", "G-2020", fingerprint=_make_fp("b", 10, 19), now=now),
            _row("C_ERAS", "G-2021", fingerprint=json.dumps(later), now=now),
        ],
    )
    verdicts = collection_verdicts(load_state(tmp_state_path), tmp_results_dir)
    return cubability_results(tmp_results_dir, verdicts)["C_ERAS"]


def test_differences_name_the_granules_on_each_side(tmp_state_path, tmp_results_dir):
    result = _two_era_results(tmp_state_path, tmp_results_dir, "L3")
    assert "G-2019, G-2020 | G-2021" in result.differences[0].detail


def test_granules_below_the_cube_level_are_still_compared(
    tmp_state_path, tmp_results_dir
):
    """The verdict stays EXCLUDED_BY_POLICY; what the granules do is recorded."""
    from vzc.pipeline._cubability import (
        CubabilityVerdict,
        DifferenceKind,
        RemedyTier,
    )

    result = _two_era_results(tmp_state_path, tmp_results_dir, "L2")

    assert result.verdict is CubabilityVerdict.EXCLUDED_BY_POLICY
    assert "L2" in result.reason
    assert [d.kind for d in result.differences] == [DifferenceKind.CODECS_DIFFER]
    assert result.remedy_tier is RemedyTier.PROTOTYPE
    assert DifferenceKind.CODECS_DIFFER in result.kinds_checked
    assert result.concat_dim == "time"


# --- Read validation ---------------------------------------------------------


def _read_rows(now):
    def row(cid, gid, **read):
        return {**_row(cid, gid, now=now), **read}

    return [
        row("C_OK", "G1", read_checked=True, read_equal=5, read_different=0),
        row("C_OK", "G2", read_checked=True, read_equal=5, read_different=0),
        row(
            "C_BAD",
            "G1",
            read_checked=True,
            read_equal=4,
            read_different=1,
            read_different_variables="temp",
        ),
        row("C_BAD", "G2", read_checked=True, read_equal=5, read_different=0),
        row("C_ERR", "G1", read_checked=False, read_error="OSError: boom"),
        row("C_NONE", "G1"),
    ]


def test_read_checks_are_summarised_per_collection(tmp_results_dir):
    from vzc.render._aggregate import read_check_results

    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        _read_rows(datetime.now(timezone.utc)),
    )

    summary = read_check_results(tmp_results_dir)

    assert set(summary) == {"C_OK", "C_BAD", "C_ERR"}
    assert summary["C_OK"].granules_checked == 2
    assert summary["C_OK"].granules_equal == 2
    assert summary["C_BAD"].granules_equal == 1
    assert summary["C_BAD"].different_variables == ["temp"]
    assert summary["C_ERR"].granules_checked == 0
    assert summary["C_ERR"].errors == ["OSError: boom"]


def test_report_has_a_read_validation_section_when_checks_were_run(tmp_results_dir):
    from vzc.render._aggregate import read_check_results
    from vzc.render._markdown import render_report

    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        _read_rows(datetime.now(timezone.utc)),
    )

    text = render_report(
        [], {}, {}, {}, [], [], read_checks=read_check_results(tmp_results_dir)
    )

    assert "## Read validation" in text
    assert _table_row(text, "Every checked granule equal").split("|")[2].strip() == "1"
    assert _table_row(text, "A variable differed").split("|")[2].strip() == "1"
    assert _table_row(text, "Check could not run").split("|")[2].strip() == "1"
    assert "temp" in _table_row(text, "C_BAD")


def test_report_has_no_read_validation_section_when_none_were_run():
    from vzc.render._markdown import render_report

    assert "## Read validation" not in render_report([], {}, {}, {}, [], [])


# --- Units differences for review -------------------------------------------


def _units_report() -> str:
    from vzc.pipeline._cubability import (
        CubabilityResult,
        CubabilityVerdict,
        Difference,
        DifferenceKind,
        RemedyTier,
    )
    from vzc.render._markdown import render_report

    evidence = {
        "variable": "sea_ice_fraction",
        "role": "data variable",
        "spelling_only": False,
        "sides": [
            {
                "units": "fraction (between 0 and 1)",
                "granules": ["G-2002", "G-2010"],
                "long_name": ["sea ice area fraction"],
                "standard_name": ["sea_ice_area_fraction"],
                "scale_factor": ["0.01"],
                "valid_max": ["100"],
                "dtype": ["int8"],
            },
            {
                "units": "1",
                "granules": ["G-2024"],
                "long_name": ["sea ice area fraction"],
                "standard_name": ["sea_ice_area_fraction"],
                "scale_factor": ["0.01"],
                "valid_max": ["100"],
                "dtype": ["int8"],
            },
        ],
    }
    cube_results = {
        "C_UNITS": CubabilityResult(
            CubabilityVerdict.FEASIBLE,
            concat_dim="time",
            differences=[
                Difference(
                    DifferenceKind.UNITS_DIFFER,
                    "sea_ice_fraction",
                    "sea_ice_fraction has different units",
                    evidence,
                )
            ],
            remedy_tier=RemedyTier.NEEDS_REVIEW,
        )
    }
    return render_report([], {}, {}, cube_results, [], [])


def test_report_lists_units_differences_for_review():
    text = _units_report()
    assert "### Units differences for review" in text
    row = _table_row(text, "C_UNITS")
    assert "sea_ice_fraction" in row
    assert "`fraction (between 0 and 1)` (G-2002, G-2010)" in row
    assert "`1` (G-2024)" in row


def test_units_review_row_shows_names_and_whether_packing_moved():
    row = _table_row(_units_report(), "C_UNITS")
    assert "sea ice area fraction" in row
    assert "sea_ice_area_fraction" in row
    assert "same scale_factor" in row


def test_report_has_no_units_section_without_units_differences():
    assert "### Units differences for review" not in _difference_report()


# --- What each collection needs ---------------------------------------------


def _feature_state(tmp_state_path, tmp_results_dir):
    """Five collections: ready, time units, codec change, no parser, skipped."""
    import json

    from vzc.render._aggregate import collection_features, cubability_results

    _seed(
        tmp_state_path,
        make_collection("C_READY", short_name="READY_L3", num_granules=100),
        make_collection("C_TIME", short_name="TIME_L4", num_granules=1000),
        make_collection("C_CODEC", short_name="CODEC_L3", num_granules=50),
        make_collection(
            "C_HDF4", short_name="OLD_HDF", num_granules=7, format_family="HDF4"
        ),
        make_collection("C_TEXT", skip_reason="non_array_format"),
    )
    now = datetime.now(timezone.utc)

    def fp(time_hash, lo, hi, **changes):
        d = json.loads(_make_fp(time_hash, lo, hi))
        for entry in [*d["data_vars"].values(), *d["coords"].values()]:
            entry["decode_attrs"] = {}
        d["coords"]["time"]["decode_attrs"] = {
            "units": changes.get("units", "days since 2000-01-01")
        }
        if "codecs" in changes:
            d["data_vars"]["temp"]["codecs"] = changes["codecs"]
        return json.dumps(d)

    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [
            _row("C_READY", "G1", fingerprint=fp("a", 0, 9), now=now),
            _row("C_READY", "G2", fingerprint=fp("b", 10, 19), now=now),
            _row("C_TIME", "G1", fingerprint=fp("a", 0, 9), now=now),
            _row(
                "C_TIME",
                "G2",
                fingerprint=fp("b", 10, 19, units="days since 2001-01-01"),
                now=now,
            ),
            _row("C_CODEC", "G1", fingerprint=fp("a", 0, 9), now=now),
            _row(
                "C_CODEC", "G2", fingerprint=fp("b", 10, 19, codecs=["Zstd"]), now=now
            ),
            _row(
                "C_HDF4",
                "G1",
                parse_success=False,
                dataset_success=None,
                parse_error_type="NoParserAvailable",
                parse_error_message="No VirtualiZarr parser registered for HDF4",
                now=now,
            ),
        ],
    )
    state = load_state(tmp_state_path)
    verdicts = collection_verdicts(state, tmp_results_dir)
    cube = cubability_results(tmp_results_dir, verdicts)
    return verdicts, cube, collection_features(verdicts, tmp_results_dir, cube)


def test_features_are_worked_out_for_every_array_collection(
    tmp_state_path, tmp_results_dir
):
    _, _, features = _feature_state(tmp_state_path, tmp_results_dir)

    assert set(features) == {"C_READY", "C_TIME", "C_CODEC", "C_HDF4"}
    assert features["C_READY"] == []
    assert [f.key for f in features["C_TIME"]] == ["difference:TIME_ENCODING_DIFFERS"]
    assert [f.key for f in features["C_CODEC"]] == ["difference:CODECS_DIFFER"]
    assert [f.key for f in features["C_HDF4"]] == ["parse:NO_PARSER:HDF4"]


def test_an_applied_override_shows_up_as_a_feature(tmp_state_path, tmp_results_dir):
    from vzc.render._aggregate import collection_features, cubability_results

    _seed(tmp_state_path, make_collection("C1", num_granules=1))
    row = _row("C1", "G1", now=datetime.now(timezone.utc))
    row["override_applied"] = True
    _write_results(tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet", [row])
    verdicts = collection_verdicts(load_state(tmp_state_path), tmp_results_dir)
    features = collection_features(
        verdicts, tmp_results_dir, cubability_results(tmp_results_dir, verdicts)
    )
    assert "build:override" in [f.key for f in features["C1"]]


def _feature_report(tmp_state_path, tmp_results_dir) -> str:
    from vzc.render._markdown import render_report

    verdicts, cube, features = _feature_state(tmp_state_path, tmp_results_dir)
    return render_report(verdicts, {}, {}, cube, [], [], features=features)


def test_report_leads_with_what_each_collection_needs(tmp_state_path, tmp_results_dir):
    text = _feature_report(tmp_state_path, tmp_results_dir)
    assert text.index("## What each collection needs") < text.index("## Overview")


def test_report_counts_collections_by_readiness(tmp_state_path, tmp_results_dir):
    text = _feature_report(tmp_state_path, tmp_results_dir)
    assert _table_row(text, "Ready as is").split("|")[2].strip() == "1"
    assert _table_row(text, "Ready with released settings").split("|")[2].strip() == "1"
    assert _table_row(text, "Blocked on a feature").split("|")[2].strip() == "2"
    assert _table_row(text, "Needs a review").split("|")[2].strip() == "0"
    assert "4 array-like collections" in text


def test_report_lists_each_feature_with_who_needs_it_and_whom_it_unlocks(
    tmp_state_path, tmp_results_dir
):
    text = _feature_report(tmp_state_path, tmp_results_dir)
    row = [
        c.strip()
        for c in _table_row(text, "Joining granules into one array").split("|")
    ]
    assert row[2] == "A codec chain that changes between granules"
    assert row[3] == "prototype"
    assert row[4] == "1"  # collections needing it
    assert row[5] == "50"  # granules in them
    assert row[6] == "1"  # only this missing
    assert row[7] == "50"  # granules that would unlock
    assert "CODEC_L3" in row[8]
    released = [c.strip() for c in _table_row(text, "Keeping values right").split("|")]
    assert released[3] == "released"
    assert released[5] == "1,000"
    assert released[6] == "-"
    assert released[7] == "-"


def test_report_says_what_each_collection_needs(tmp_state_path, tmp_results_dir):
    text = _feature_report(tmp_state_path, tmp_results_dir)
    section = text[text.index("### By collection") : text.index("## Overview")]
    assert "A parser for HDF4 files" in _table_row(section, "OLD_HDF")
    assert "C_HDF4" in _table_row(section, "OLD_HDF")
    assert "nothing" in _table_row(section, "READY_L3")
    assert _table_row(section, "TIME_L4").split("|")[3].strip() == "1,000"
    assert "C_TEXT" not in section


def test_report_without_features_has_no_such_section():
    from vzc.render._markdown import render_report

    assert "## What each collection needs" not in render_report([], {}, {}, {}, [], [])


def test_readiness_counts_are_also_given_in_granules(tmp_state_path, tmp_results_dir):
    text = _feature_report(tmp_state_path, tmp_results_dir)
    assert _table_row(text, "Ready as is").split("|")[3].strip() == "100 (9%)"
    assert (
        _table_row(text, "Ready with released settings").split("|")[3].strip()
        == "1,000 (86%)"
    )
    assert _table_row(text, "Blocked on a feature").split("|")[3].strip() == "57 (5%)"


def test_verdict_rows_carry_the_name_and_size_of_the_collection(
    tmp_state_path, tmp_results_dir
):
    verdicts, _, _ = _feature_state(tmp_state_path, tmp_results_dir)
    by_id = {v["concept_id"]: v for v in verdicts}
    assert by_id["C_TIME"]["short_name"] == "TIME_L4"
    assert by_id["C_TIME"]["num_granules"] == 1000


def test_a_granule_that_opens_without_a_fingerprint_is_flagged(
    tmp_state_path, tmp_results_dir
):
    from vzc.render._aggregate import collection_features, cubability_results

    _seed(tmp_state_path, make_collection("C1", num_granules=2))
    now = datetime.now(timezone.utc)
    _write_results(
        tmp_results_dir / "DAAC=PODAAC" / "part-0000.parquet",
        [
            _row("C1", "G1", fingerprint=_make_fp("a", 0, 9), now=now),
            _row("C1", "G2", fingerprint=None, now=now),
        ],
    )
    verdicts = collection_verdicts(load_state(tmp_state_path), tmp_results_dir)
    features = collection_features(
        verdicts, tmp_results_dir, cubability_results(tmp_results_dir, verdicts)
    )
    assert [f.key for f in features["C1"]] == ["assess:join-no-fingerprint"]


def test_headline_counts_do_not_call_a_silently_wrong_join_cubable():
    from vzc.pipeline._cubability import CubabilityVerdict, DifferenceKind
    from vzc.render._aggregate import three_phase_rows
    from vzc.render._figures import _funnel_tiers, _sankey_edges

    cube_results = {
        "C_CLEAN": _diff_result(CubabilityVerdict.FEASIBLE),
        "C_TIME": _diff_result(
            CubabilityVerdict.FEASIBLE, DifferenceKind.TIME_ENCODING_DIFFERS
        ),
        "C_PACKED": _diff_result(
            CubabilityVerdict.FEASIBLE, DifferenceKind.PACKING_DIFFERS
        ),
    }
    verdicts = [
        {
            "concept_id": cid,
            "daac": "PODAAC",
            "format_family": "NETCDF4",
            "skip_reason": None,
            "processing_level": "3",
            "parse_verdict": "all_pass",
            "dataset_verdict": "all_pass",
            "datatree_verdict": "all_pass",
            "top_bucket": "",
        }
        for cid in cube_results
    ]
    assert dict(_funnel_tiers(verdicts, cube_results))["Cubable"] == 2
    edges = {(a, b): n for a, b, n in _sankey_edges(verdicts, cube_results)}
    assert edges[("Datasetable", "Cubable")] == 2
    assert edges[("Datasetable", "Not cubable")] == 1
    (row,) = three_phase_rows(verdicts, cube_results, "daac")
    assert row.cubable == (2, 3)


def test_a_small_share_of_granules_is_not_rounded_to_zero():
    from vzc.render._markdown import _render_features

    verdicts = [
        {"concept_id": "C_SMALL", "short_name": "SMALL", "num_granules": 6},
        {"concept_id": "C_HUGE", "short_name": "HUGE", "num_granules": 20_000_000},
    ]
    text = "\n".join(_render_features({"C_SMALL": [], "C_HUGE": []}, verdicts))
    assert "(<1%)" not in _table_row(text, "Ready as is")
    features = {
        "C_SMALL": [],
        "C_HUGE": _blocked_features(),
    }
    text = "\n".join(_render_features(features, verdicts))
    assert _table_row(text, "Ready as is").split("|")[3].strip() == "6 (<1%)"
    assert _table_row(text, "Blocked on a feature").split("|")[3].strip() == (
        "20,000,000 (>99%)"
    )


def _blocked_features():
    from vzc.features import Feature, FeatureGroup, FeatureStatus

    return [
        Feature(
            "difference:CODECS_DIFFER",
            FeatureGroup.JOIN,
            "A codec chain that changes between granules",
            FeatureStatus.PROTOTYPE,
        )
    ]


def test_the_status_legend_explains_a_reader_that_needs_work(
    tmp_state_path, tmp_results_dir
):
    text = _feature_report(tmp_state_path, tmp_results_dir)
    assert "*reader needs work*" in text

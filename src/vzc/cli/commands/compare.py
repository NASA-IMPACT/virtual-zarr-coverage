"""``compare`` subcommand: line a survey run up against published scores."""

from __future__ import annotations

from pathlib import Path

import click

# Columns of EarthDataVirtualizabilityScore's results/virtualizability.csv
# that the comparison reads.
_REQUIRED_COLUMNS = (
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
)


def register(group: click.Group) -> None:
    @group.command("compare")
    @click.option(
        "--scores",
        type=click.Path(exists=True, dir_okay=False, path_type=Path),
        required=True,
        help=(
            "EarthDataVirtualizabilityScore's results/virtualizability.csv "
            "(one graded collection per row)."
        ),
    )
    @click.option(
        "--out",
        type=click.Path(dir_okay=False, path_type=Path),
        default=None,
        help="Write the Markdown comparison here instead of stdout.",
    )
    def compare_cmd(scores: Path, out: Path | None) -> None:
        """Compare this survey run with EarthDataVirtualizabilityScore.

        Reads ``output/state.json`` and ``output/results/``, as ``render``
        does. Survey the graded collections first with
        ``discover --short-names <their results/inventory.csv>``.
        """
        import csv

        from vzc._config import DEFAULT_RESULTS, DEFAULT_STATE_PATH
        from vzc.compare import compare_with_scores, render_comparison
        from vzc.render._aggregate import (
            _package_version,
            collection_verdicts,
            cubability_results,
        )
        from vzc.state._io import load_state

        with scores.open(newline="") as f:
            reader = csv.DictReader(f)
            missing = [
                c for c in _REQUIRED_COLUMNS if c not in (reader.fieldnames or [])
            ]
            if missing:
                raise click.BadParameter(
                    f"{scores} lacks column(s) {', '.join(missing)}; expected "
                    "EarthDataVirtualizabilityScore's results/virtualizability.csv",
                    param_hint="--scores",
                )
            score_rows = list(reader)

        state = load_state(DEFAULT_STATE_PATH)
        verdicts = collection_verdicts(state, DEFAULT_RESULTS)
        rows = compare_with_scores(
            collections=state.collections,
            verdicts=verdicts,
            cube_results=cubability_results(DEFAULT_RESULTS, verdicts),
            scores=score_rows,
        )
        text = render_comparison(
            rows, virtualizarr_version=_package_version("virtualizarr")
        )
        if out is None:
            click.echo(text)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text)
            click.echo(f"Wrote {out}")

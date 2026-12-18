"""``discover`` subcommand: enumerate CMR collections and write to ``state.json``."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

import click

from vzc.cli import configure_logging
from vzc.cli._listings import (
    _render_collection_listing,
    _skipped_format_breakdown,
)

if TYPE_CHECKING:
    from vzc.cmr._discover import ShortNameMatch


def _short_names_summary(matches: list[ShortNameMatch]) -> str:
    """Per-row outcome of a ``--short-names`` lookup, unresolved rows listed."""
    unmatched = [m for m in matches if m.status == "unmatched"]
    ambiguous = [m for m in matches if m.status == "ambiguous"]
    resolved = len(matches) - len(unmatched) - len(ambiguous)
    lines = [
        f"short-names: {len(matches)} rows "
        f"({resolved} resolved, {len(ambiguous)} ambiguous, "
        f"{len(unmatched)} unmatched)"
    ]
    for m in unmatched:
        lines.append(f"  unmatched: {m.label}")
    for m in ambiguous:
        found = ", ".join(f"{cid} v{ver}" for cid, ver in m.found)
        lines.append(
            f"  ambiguous: {m.label} matched {len(m.found)} collections, "
            f"all kept ({found})"
        )
    return "\n".join(lines)


def register(group: click.Group) -> None:
    @group.command()
    @click.option(
        "--limit",
        type=int,
        default=None,
        help="Cap on total collections (cloud-hosted mode).",
    )
    @click.option(
        "--top",
        type=int,
        default=None,
        help="Fetch the global top-N most-used collections by CMR usage_score.",
    )
    @click.option(
        "--top-per-provider",
        "top_per_provider",
        type=int,
        default=None,
        help="Fetch the top-N most-used collections PER provider.",
    )
    @click.option(
        "--short-names",
        "short_names",
        type=click.Path(exists=True, dir_okay=False, path_type=Path),
        default=None,
        help=(
            "Discover exactly the collections listed in a CSV with a "
            "'short_name' column and an optional 'version' column "
            "(other columns are ignored)."
        ),
    )
    @click.option(
        "--list",
        "list_mode",
        type=click.Choice(["none", "skipped", "array", "all"]),
        default="none",
        help="Listing emitted alongside the aggregate counts.",
    )
    @click.option(
        "--dry-run",
        "dry_run",
        is_flag=True,
        default=False,
        help="Fetch and classify collections without writing to state.json.",
    )
    @click.option(
        "-v",
        "--verbose",
        is_flag=True,
        default=False,
        help="Print per-batch progress to stderr.",
    )
    def discover(
        limit: int | None,
        top: int | None,
        top_per_provider: int | None,
        short_names: Path | None,
        list_mode: str,
        dry_run: bool,
        verbose: bool,
    ) -> None:
        """Phase 1 (discover): enumerate CMR collections and write to ``output/state.json``."""
        configure_logging(verbose)
        from vzc.cmr._discover import (
            ShortNamesCSVError,
            build_collection_rows,
            discover_short_names,
            fetch_collection_dicts,
        )
        from vzc.cmr._discover import discover as _discover

        flags = [
            n
            for n, v in (
                ("limit", limit),
                ("top", top),
                ("top-per-provider", top_per_provider),
                ("short-names", short_names),
            )
            if v is not None
        ]
        if len(flags) > 1:
            raise click.UsageError(
                f"--{', --'.join(flags)} are mutually exclusive; pass only one"
            )

        matches: list[ShortNameMatch] | None = None
        score_map: dict[str, tuple[int, int | None]] | None
        if short_names is not None:
            try:
                rows, matches = discover_short_names(short_names, dry_run=dry_run)
            except ShortNamesCSVError as e:
                raise click.BadParameter(str(e), param_hint="--short-names") from e

        if dry_run:
            if matches is None:
                dicts, score_map = fetch_collection_dicts(
                    limit=limit,
                    top_per_provider=top_per_provider,
                    top_total=top,
                )
                rows = build_collection_rows(dicts, score_map=score_map)
            else:
                score_map = None
            total = len(rows)
            skipped = sum(1 for r in rows if r.skip_reason)
            array_like = total - skipped
            click.echo(
                f"discover (dry-run): {total} collections "
                f"({array_like} array-like, {skipped} skipped as non-array format)"
            )
            if matches is not None:
                click.echo(_short_names_summary(matches))
        else:
            if matches is None:
                _discover(
                    limit=limit,
                    top=top,
                    top_per_provider=top_per_provider,
                )
            # Re-load to render the summary and (if requested) the listing.
            # The summary reports whole-state counts only — mixing the
            # this-run row count with whole-state breakdowns produced
            # incoherent lines like "discover: 5 collections (120 array-like,
            # 30 skipped ...)".
            from vzc.cli._summaries import _discover_summary
            from vzc.state._io import load_state
            from vzc._config import DEFAULT_STATE_PATH

            state = load_state(DEFAULT_STATE_PATH)
            click.echo(_discover_summary(DEFAULT_STATE_PATH))
            if matches is not None:
                click.echo(_short_names_summary(matches))
            if list_mode == "none":
                return
            list_choice = cast(Literal["skipped", "array", "all"], list_mode)
            row_dicts = [asdict(r) for r in state.collections]
            score_map = None
            if any(r.popularity_rank is not None for r in state.collections):
                score_map = {
                    r.concept_id: (r.popularity_rank, r.usage_score)
                    for r in state.collections
                    if r.popularity_rank is not None
                }
            if list_choice == "skipped":
                click.echo("")
                click.echo(_skipped_format_breakdown(row_dicts))
            click.echo("")
            click.echo(
                _render_collection_listing(
                    row_dicts, list_mode=list_choice, score_map=score_map
                )
            )
            return

        if list_mode == "none":
            return
        list_choice = cast(Literal["skipped", "array", "all"], list_mode)
        row_dicts = [asdict(r) for r in rows]
        if list_choice == "skipped":
            click.echo("")
            click.echo(_skipped_format_breakdown(row_dicts))
        click.echo("")
        click.echo(
            _render_collection_listing(
                row_dicts, list_mode=list_choice, score_map=score_map
            )
        )

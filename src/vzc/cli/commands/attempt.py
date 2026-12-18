"""``attempt`` subcommand: phases 3 and 4 (parse, dataset, datatree)."""

from __future__ import annotations

from typing import cast

import click

from vzc._config import DEFAULT_TIMEOUT_S
from vzc.cli import AccessMode, DEFAULT_RESULTS, DEFAULT_STATE_PATH, configure_logging
from vzc.cli._summaries import _attempt_summary


def register(group: click.Group) -> None:
    @group.command()
    @click.option("--timeout", "timeout_s", type=int, default=DEFAULT_TIMEOUT_S)
    @click.option(
        "--access",
        type=click.Choice(["direct", "external"]),
        default="direct",
        help="CMR granule access mode. 'direct' uses S3 URLs (requires us-west-2 "
        "compute) and never touches the cache. 'external' uses HTTPS URLs and "
        "is cache-only — run prefetch first; missing granules fail fast.",
    )
    @click.option(
        "--read-check",
        "read_check",
        is_flag=True,
        default=False,
        help="Also read each granule back through the virtual store and "
        "compare every variable with the cached file (HDF5/netCDF-4). "
        "Needs --access external.",
    )
    @click.option(
        "-v",
        "--verbose",
        is_flag=True,
        default=False,
        help="Print per-collection progress and per-granule pass/fail to stderr.",
    )
    def attempt(
        timeout_s: int,
        access: str,
        read_check: bool,
        verbose: bool,
    ) -> None:
        """Phases 3 and 4 (attempt): parsability + datasetability per granule; write Parquet rows.

        Reads ``output/state.json``. Writes Parquet shards under
        ``output/results/``. With ``--access external``, also reads from the
        on-disk cache at ``VZC_CACHE_DIR``.
        """
        configure_logging(verbose)
        from vzc.pipeline._attempt import (
            ConsecutiveForbiddenError,
            attempt as _attempt,
        )

        if read_check and access != "external":
            raise click.UsageError(
                "--read-check compares against the cached granule, so it needs "
                "--access external (run prefetch first)."
            )
        try:
            n = _attempt(
                access=cast(AccessMode, access),
                timeout_s=timeout_s,
                read_check=read_check,
            )
        except ConsecutiveForbiddenError as e:
            raise SystemExit(f"\nERROR: {e}") from e
        click.echo(_attempt_summary(DEFAULT_STATE_PATH, DEFAULT_RESULTS, n))

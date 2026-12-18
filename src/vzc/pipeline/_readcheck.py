"""Read validation: do values read through a virtual store equal the file's?

Phases 3 and 4 show that a virtual reference can be *built*. They never fetch
a chunk, so a manifest with a wrong byte offset, codec or data type passes
them. This module closes that gap for one granule: it reads every variable
through the ``ManifestStore`` and compares it with the same variable read
straight from the source file.

Both sides are read undecoded (no mask, scale or time decoding), so what is
compared is the stored numbers. The source is read with h5py, which the HDF
parser already depends on; only HDF5 and netCDF-4 files are supported.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

# A variable larger than this, decoded, is skipped: the check is about whether
# references resolve to the right bytes, not about re-reading an archive.
DEFAULT_MAX_VARIABLE_BYTES = 512 * 1024**2


@dataclass
class ReadCheck:
    """Outcome of comparing one granule's variables with its source file."""

    equal: int = 0
    different: int = 0
    skipped: int = 0
    different_variables: list[str] = field(default_factory=list)


@dataclass
class ReadCheckSummary:
    """Read validation for one collection, over its checked granules."""

    granules_checked: int = 0
    granules_equal: int = 0
    different_variables: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def compare_with_source(
    manifest_store: Any,
    source_path: Path | str,
    *,
    group: str | None = None,
    max_variable_bytes: int = DEFAULT_MAX_VARIABLE_BYTES,
) -> ReadCheck:
    """Compare every variable of `manifest_store` with the file at `source_path`.

    `group` is the HDF5 group the store was parsed from, when not the root.
    A variable is skipped, not failed, when it holds text or objects, is over
    `max_variable_bytes`, or has no dataset of the same name in the file.
    Raises if the store or the file cannot be opened at all.
    """
    import h5py
    import xarray as xr

    virtual = xr.open_zarr(
        manifest_store,
        consolidated=False,
        zarr_format=3,
        decode_cf=False,
        chunks=None,
    )
    check = ReadCheck()
    with h5py.File(source_path, "r") as f:
        root = f[group] if group else f
        for name in virtual.variables:
            variable = virtual[name]
            dataset = root.get(str(name))
            if (
                not isinstance(dataset, h5py.Dataset)
                or variable.dtype.kind in "OSUV"
                or dataset.dtype.kind in "OSUV"
                or variable.size * variable.dtype.itemsize > max_variable_bytes
            ):
                check.skipped += 1
                continue
            through_store = np.asarray(variable.values)
            from_file = np.asarray(dataset[()])
            same = through_store.shape == from_file.shape and np.array_equal(
                through_store, from_file, equal_nan=through_store.dtype.kind in "fc"
            )
            if same:
                check.equal += 1
            else:
                check.different += 1
                check.different_variables.append(str(name))
    return check

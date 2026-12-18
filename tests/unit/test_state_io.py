"""Unit tests for vzc.state._io."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from vzc.state._io import load_state, save_state
from tests.conftest import make_collection, make_granule, make_state


def test_save_state_roundtrip_leaves_no_tmp(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = make_state(
        collections=[make_collection("C1")],
        granules=[make_granule("C1", "G1")],
    )
    save_state(state, path)
    loaded = load_state(path)
    assert [c.concept_id for c in loaded.collections] == ["C1"]
    assert [g.granule_concept_id for g in loaded.granules] == ["G1"]
    assert not list(tmp_path.glob("*.tmp"))


def test_save_state_failed_write_preserves_original(
    tmp_path: Path, monkeypatch
) -> None:
    """A save that dies mid-write must not destroy the existing state file.

    The state file is the only copy of hours of discover/sample work, so
    `save_state` writes to a temp file and atomically renames it into place.
    Simulate a crash at the rename step (the write phase's last operation)
    and check the original survives untouched and no `.tmp` litter remains.
    """
    path = tmp_path / "state.json"
    save_state(make_state(collections=[make_collection("C1")]), path)
    original = path.read_text()

    def boom(src: object, dst: object) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        save_state(make_state(collections=[make_collection("C2")]), path)

    assert path.read_text() == original
    assert not list(tmp_path.glob("*.tmp"))

"""Live integration tests. Require EDL credentials in ~/.netrc and network.

They are not part of a plain ``pytest`` run. Run them with:

    uv run pytest -m integration -v

``test_pilot_three_collections`` reads granules directly from S3, so it also
needs compute in AWS us-west-2.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def edl_available() -> bool:
    netrc = Path(os.path.expanduser("~/.netrc"))
    if not netrc.exists():
        pytest.skip("No ~/.netrc; integration tests need EDL credentials")
    return True


def test_pilot_three_collections(edl_available, tmp_path, monkeypatch):
    """Run the full pipeline on 3 collections. Smoke-level assertion."""
    from vzc.cmr._discover import discover
    from vzc.cmr._sample import sample
    from vzc.pipeline._attempt import attempt
    from vzc.render import render

    # Every phase reads and writes paths relative to the working directory.
    monkeypatch.chdir(tmp_path)

    discover(top=3)
    sample(n_bins=2)
    attempted = attempt(access="direct", timeout_s=180)
    render()

    assert attempted > 0
    report = tmp_path / "docs" / "results" / "index.md"
    assert report.exists()
    text = report.read_text()
    assert "## Overview" in text
    assert "## What each collection needs" in text

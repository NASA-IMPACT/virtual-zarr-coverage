"""Unit tests for vzc.pipeline._scripts."""

from __future__ import annotations

import py_compile
import tempfile
from pathlib import Path

import pytest

from vzc.core.formats import FormatFamily
from vzc.pipeline._scripts import (
    render_inspect_block,
    render_login_and_store,
)


def _wrap_main(snippet: str, *, extra_imports: str = "") -> str:
    """Wrap a body snippet in enough scaffolding to feed py_compile.

    The snippet is expected to live inside ``def main()`` (4-space indent),
    so we just prepend ``from __future__ ...`` and a ``def main():`` header.
    The wrapper isn't actually run; only ``py_compile`` reads it.
    """
    return (
        "from __future__ import annotations\n"
        f"{extra_imports}"
        "\n"
        "def main() -> None:\n"
        f"{snippet}"
        "    pass\n"
    )


def _assert_compiles(source: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(source)
        path = Path(f.name)
    try:
        py_compile.compile(str(path), doraise=True)
    finally:
        path.unlink()


def test_render_login_and_store_s3() -> None:
    snippet = render_login_and_store(
        url="s3://my-bucket/path/file.nc",
        provider="POCLOUD",
        registry_key="s3://my-bucket",
    )
    assert "DAACStoreCache().get_store(" in snippet
    assert "provider='POCLOUD'" in snippet
    assert "bucket='my-bucket'" in snippet
    _assert_compiles(_wrap_main(snippet, extra_imports="import earthaccess\n"))


def test_render_login_and_store_https() -> None:
    snippet = render_login_and_store(
        url="https://archive.example/path/file.nc",
        provider=None,
        registry_key="https://archive.example",
    )
    assert "from obstore.store import HTTPStore" in snippet
    assert "HTTPStore.from_url" in snippet
    assert "'https://archive.example'" in snippet
    assert 'token_dict = getattr(earthaccess.__auth__, "token", None)' in snippet
    _assert_compiles(_wrap_main(snippet, extra_imports="import earthaccess\n"))


def test_render_login_and_store_rejects_unknown_scheme() -> None:
    with pytest.raises(ValueError):
        render_login_and_store(
            url="ftp://nope/file.nc", provider=None, registry_key="ftp://nope"
        )


def test_render_inspect_block_bakes_literals() -> None:
    snippet = render_inspect_block(
        url="https://archive.example/file.nc", family=FormatFamily.NETCDF4
    )
    assert "url = 'https://archive.example/file.nc'" in snippet
    assert 'family = FormatFamily("NetCDF4")' in snippet
    assert "inspect_url(url=url, family=family, store=store)" in snippet

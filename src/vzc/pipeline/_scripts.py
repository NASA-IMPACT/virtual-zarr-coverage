"""Shared snippet emitters for ``repro``- and ``probe``-generated scripts.

Pure string-rendering functions. No I/O, no state. Both
``repro.generate_script`` and ``probe.generate_script`` consume these so the
two CLI surfaces emit identical login / store / inspect blocks.

Each renderer returns a multi-line snippet whose lines start at column 4
(inside ``def main()``), so callers can splice the output directly into the
body of a generated ``main`` function without further indentation.
"""

from __future__ import annotations

from urllib.parse import urlparse

from vzc.core.formats import FormatFamily


def _registry_key(url: str) -> str:
    """Return the ``scheme://netloc`` prefix used as the ObjectStoreRegistry key."""
    parsed = urlparse(url)
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc
    return f"{scheme}://{netloc}"


def _s3_bucket(url: str) -> str:
    parsed = urlparse(url)
    return parsed.netloc


def render_earthaccess_login() -> str:
    """Render the bare ``earthaccess.login(strategy="netrc")`` line."""
    return '    earthaccess.login(strategy="netrc")\n'


def render_login_and_store(*, url: str, provider: str | None, registry_key: str) -> str:
    """Render earthaccess login + obstore store construction.

    Dispatches on URL scheme:

    - ``s3://...`` → the survey's own ``DAACStoreCache`` (credentials via earthaccess-auth)
    - ``https://...`` → ``HTTPStore.from_url`` with the EDL bearer token

    Other schemes raise ``ValueError`` — the survey only supports S3/HTTPS
    granules, and a generated script that silently produced a TODO would mask
    the real problem (a malformed URL bound at gen time).
    """
    return render_earthaccess_login() + render_store(
        url=url, provider=provider, registry_key=registry_key
    )


def render_store(*, url: str, provider: str | None, registry_key: str) -> str:
    """Render only the obstore store construction (no login).

    Useful when the login call is emitted earlier (e.g. so a UMM dump can
    happen between login and store construction).
    """
    if url.startswith("s3://"):
        bucket = _s3_bucket(url)
        # The survey's own store builder, so the script asks the same
        # credentials endpoint the survey did: the bucket's own when
        # earthaccess-auth knows it, else the provider's default.
        return (
            "    from vzc.pipeline._stores import DAACStoreCache\n"
            f"    store = DAACStoreCache().get_store(provider={provider!r}, "
            f"bucket={bucket!r})\n"
        )
    if url.startswith("https://") or url.startswith("http://"):
        return (
            '    token_dict = getattr(earthaccess.__auth__, "token", None) or {}\n'
            '    token = token_dict.get("access_token")\n'
            "    from obstore.store import HTTPStore\n"
            "    store = HTTPStore.from_url(\n"
            f"        {registry_key!r},\n"
            '        client_options={"default_headers": '
            '{"Authorization": f"Bearer {token}"}},\n'
            "    )\n"
        )
    raise ValueError(
        f"unsupported URL scheme for store construction: {url!r} "
        "(expected s3:// or https://)"
    )


def render_inspect_block(*, url: str, family: FormatFamily) -> str:
    """Render ``family = ...`` plus the ``inspect_url(...)`` call.

    The format literal is baked at gen time so the operator can edit it.
    Caller is responsible for emitting the surrounding section comment.
    """
    return (
        f"    url = {url!r}\n"
        f'    family = FormatFamily("{family.value}")\n'
        "    inspect_url(url=url, family=family, store=store)\n"
    )

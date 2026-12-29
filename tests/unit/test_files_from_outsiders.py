"""A file from outside (the strict road). Not yet run."""

from __future__ import annotations

from dotmac_files.outsiders import download_headers, outsider_use


def test_an_outsider_use_starts_small_and_tenant_only() -> None:
    use = outsider_use("test.outsider_photo", "Photos").use
    assert use.tenant_only and use.check_content
    assert use.max_bytes == 5 * 1024 * 1024
    assert ".html" not in use.permitted and ".svg" not in use.permitted


def test_such_a_file_is_downloaded_never_shown() -> None:
    headers = download_headers("image/png")
    assert headers["Content-Disposition"].startswith("attachment")
    assert headers["X-Content-Type-Options"] == "nosniff"

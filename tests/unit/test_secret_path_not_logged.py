"""What follows a secret prefix is never written."""

from __future__ import annotations

import logging

from dotmac_kernel.middleware import observability


def test_the_key_and_the_query_are_masked_in_an_access_line() -> None:
    observability.hide_path_below("/api/probe/hooks")
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("192.0.2.1:1", "GET", "/api/probe/hooks/abc123?verify=tok", "1.1", 200),
        None,
    )
    for keep in logging.getLogger("uvicorn.access").filters:
        keep(record)  # type: ignore[operator]
    line = record.getMessage()
    assert "abc123" not in line and "tok" not in line
    assert "/api/probe/hooks/[hidden]" in line
    assert observability._shown_path("/api/other/abc") == "/api/other/abc"

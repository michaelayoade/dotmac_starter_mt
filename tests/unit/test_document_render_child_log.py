"""The render child's engine log: the dropped asset is reported, nothing else."""

from __future__ import annotations

import logging

import pytest
from dotmac_document_rendering import render_child


def test_a_dropped_asset_is_reported_and_no_line_reaches_a_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[object, bytes]] = []
    monkeypatch.setattr(
        render_child, "send", lambda out, head, body=b"": sent.append((head, body))
    )
    seen: list[logging.LogRecord] = []

    class _Seen(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record)

    # The logger outlives the test and the kernel refuses a handler it does not
    # know, so everything put on it comes off again.
    log = logging.getLogger("test.render_child")
    monkeypatch.setattr(log, "handlers", [_Seen()])
    monkeypatch.setattr(log, "filters", [render_child._Unsent(None)])  # type: ignore[arg-type]
    monkeypatch.setattr(log, "propagate", False)

    log.error("Failed to load image at %r: %s", "https://u:p@host.test/a.png", "x")
    log.error("something else about %s", "https://u:p@host.test/b")

    assert sent == [({"op": "unusable"}, b"https://u:p@host.test/a.png")]
    assert seen == []

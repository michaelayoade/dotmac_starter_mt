"""An address that holds a key is not written into an error report."""

from __future__ import annotations

from dotmac_kernel.middleware.observability import hide_path_below
from dotmac_kernel.monitoring.scrub import scrub_event


def test_the_part_that_holds_the_key_is_hidden() -> None:
    hide_path_below("/api/example/callbacks")

    event = scrub_event(
        {
            "transaction": "/api/example/callbacks/lowercaseonlykey",
            "request": {"url": "/api/example/callbacks/lowercaseonlykey?t=x"},
        }
    )

    assert "lowercaseonlykey" not in str(event)
    assert event["transaction"] == "/api/example/callbacks/[hidden]"

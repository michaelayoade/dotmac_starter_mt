"""Where a message's text goes on the connection that would send it: the
question the way to stop is asked with. New tests, unrun."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_integration import channel_road, messages
from dotmac_kernel.testing.stand_ins import stand_in

_ONE = SimpleNamespace(installation_id=uuid4())


@pytest.mark.parametrize(
    ("sender", "template", "place"),
    [
        ((_ONE,), {"params": 1}, "line"),
        ((_ONE,), {"params": 2}, ""),
        ((_ONE,), None, "whole"),
        (None, None, ""),
    ],
)
def test_where_the_text_goes(
    monkeypatch: pytest.MonkeyPatch, sender: Any, template: Any, place: str
) -> None:
    monkeypatch.setattr(
        messages, "_sender", stand_in(messages._sender, lambda *a: sender)
    )
    monkeypatch.setattr(
        messages, "_template", stand_in(messages._template, lambda *a: template)
    )
    said = channel_road.text_place(None, uuid4(), "whatsapp", "marketing", None)
    assert said == place

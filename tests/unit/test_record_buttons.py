"""A module's button on another's record: declared shapes. Made-up names."""

from __future__ import annotations

import pytest
from dotmac_kernel.records import RecordButton, RecordSpecError
from dotmac_kernel.web_surfaces import LocalizedText

WORD = LocalizedText("made.open", "Open")


def test_a_button_is_a_page_or_a_list_action() -> None:
    RecordButton("open", WORD, "thing", route="ask", permission="made.use")
    RecordButton("open", WORD, "thing", list_code="a.b", action="make", filter="x")
    for wrong in (
        {},
        {"route": "ask"},
        {"route": "ask", "permission": "made.use", "action": "make"},
        {"list_code": "a.b", "action": "make"},
        {"list_code": "a.b", "action": "make", "filter": "x", "permission": "p.q"},
    ):
        with pytest.raises(RecordSpecError):
            RecordButton("open", WORD, "thing", **wrong)


def test_a_button_on_every_record_opens_a_page() -> None:
    with pytest.raises(RecordSpecError):
        RecordButton("open", WORD, "*", list_code="a.b", action="make", filter="x")


def test_every_record_is_for_named_modules_only() -> None:
    from dotmac_kernel.records import EVERY_RECORD_MODULES

    assert EVERY_RECORD_MODULES == {"ai_operations"}

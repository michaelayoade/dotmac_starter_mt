"""A field's sentence and the role field are kept on the column."""

from __future__ import annotations

from dotmac_kernel.doctype import HELP, helped, role, text


def test_the_sentence_stays_with_the_column() -> None:
    made = helped(text("Note", 200), "The customer reads this")
    assert made.column.info[HELP] == "The customer reads this"


def test_a_role_field_holds_a_slug() -> None:
    assert role("Approver").column.type.length == 80

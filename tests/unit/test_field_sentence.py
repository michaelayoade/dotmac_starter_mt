"""A field with one sentence under it (``helped``) is a form's question like any
other; it once stopped every app from starting."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from dotmac_kernel.doctype import HELP
from dotmac_kernel.record_kind import _form_field


def test_the_sentence_goes_to_the_question() -> None:
    stored = sa.Column("note", sa.String(200), info={HELP: "The customer reads it"})
    column: Any = SimpleNamespace(
        name="note", label_id=None, label="Note", record=None, choices=None
    )
    expression: Any = SimpleNamespace(property=SimpleNamespace(columns=[stored]))
    asked, wanted = _form_field("here", "a.thing", column, expression)
    assert wanted is str
    assert asked.help is not None
    assert asked.help.message_id == "a.thing.note.help"
    assert asked.help.default == "The customer reads it"

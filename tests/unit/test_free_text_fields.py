"""The kernel knows free text from the type and from messages and notes."""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.dataset_query import field
from dotmac_kernel.datasets import SourceColumn

TABLE = sa.Table(
    "made_up",
    sa.MetaData(),
    sa.Column("code", sa.String(40)),
    sa.Column("details", sa.Text()),
    sa.Column("summary", sa.String(2000)),
)


def test_text_of_several_lines_is_free_text() -> None:
    assert field("details", TABLE.c.details).column.free_text
    assert field("summary", TABLE.c.summary).column.free_text
    assert not field("code", TABLE.c.code).column.free_text


def test_messages_and_notes_are_free_text_whatever_their_length() -> None:
    for name in ("body", "note", "last_message", "comments"):
        assert SourceColumn(name).free_text
    assert not SourceColumn("status").free_text

"""D-1793: a change form demands only what the record can't be without."""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.doctype import text
from dotmac_kernel.needs import blank_texts
from dotmac_kernel.record_kind import _may_be_emptied


def _table() -> sa.Table:
    kept = text("Account", 36, kept_filled=True).column
    return sa.Table(
        "empty_boxes",
        sa.MetaData(),
        sa.Column("group_name", sa.String(40), nullable=False, default=""),
        sa.Column("mode", sa.String(20), nullable=False, default="never"),
        sa.Column("name", sa.String(40), nullable=False),
        sa.Column("account", kept.type, nullable=False, default="", info=kept.info),
    )


class _Attribute:
    def __init__(self, column: sa.Column) -> None:
        self.property = type("P", (), {"columns": [column]})()


class _Row:
    group_name = "A"
    account = "1000"


def test_only_a_text_that_starts_empty_may_be_emptied() -> None:
    columns = _table().columns
    assert _may_be_emptied(_Attribute(columns["group_name"]))
    assert not _may_be_emptied(_Attribute(columns["mode"]))
    assert not _may_be_emptied(_Attribute(columns["name"]))
    assert not _may_be_emptied(_Attribute(columns["account"]))


def test_a_kept_box_is_left_to_new_and_not_emptied_by_a_change() -> None:
    table = _table()
    assert blank_texts(table, {"account": "", "group_name": ""}) == ()
    emptied = blank_texts(table, {"account": "", "group_name": ""}, _Row())
    assert emptied == ("account",)


def test_a_kept_box_already_empty_is_not_judged() -> None:
    row = _Row()
    row.account = ""
    assert blank_texts(_table(), {"account": ""}, row) == ()

"""A file as one record, a saved layout's columns, and each row's own place."""

from __future__ import annotations

import pytest
from dotmac_imports.contracts import FieldSet, FieldSpec
from dotmac_imports.documents import (
    DocumentForm,
    LineForm,
    blocks,
    flatten,
)
from dotmac_imports.layouts import Layout, LayoutRefused, mapping_of
from dotmac_imports.records import group

FIELDS = FieldSet(
    (
        FieldSpec("date", label="Date"),
        FieldSpec("money_in", label="Money in"),
        FieldSpec("money_out", label="Money out"),
    )
)
ROWS = ({"date": "2026-01-02"}, {"date": "2026-01-03"}, {"date": "2026-01-04"})


def _layout(*columns: tuple[str, str]) -> Layout:
    return Layout("k", "Made up", columns, "iso", "point", 0)


def test_the_whole_file_is_one_record() -> None:
    (record,) = group((), ROWS, one_record=True)
    assert record.row_numbers == (1, 2, 3)
    assert record.first == ROWS[0]


def test_an_empty_file_is_no_record() -> None:
    assert group((), (), one_record=True) == ()


def test_a_layout_names_fields_by_name_or_heading() -> None:
    mapping = mapping_of(
        _layout(("date", "Value date"), ("Money in", "Credit")),
        ("Value date", "Credit", "Other"),
        FIELDS,
    )
    assert dict(mapping.pairs) == {"date": "Value date", "money_in": "Credit"}


@pytest.mark.parametrize(
    "columns",
    [
        (("date", "Not there"),),
        (("colour", "Value date"),),
        (("date", "Value date"), ("Date", "Credit")),
    ],
)
def test_a_layout_that_does_not_fit_refuses_the_file(columns) -> None:
    with pytest.raises(LayoutRefused):
        mapping_of(_layout(*columns), ("Value date", "Credit"), FIELDS)


def test_each_joined_row_keeps_its_own_sheet_and_row() -> None:
    records: list = []
    lines: list = []
    head = blocks(b"Id,Name\n1,a\n2,b\n", ",", sheet="Records", places=records)
    part = blocks(b"Record,Qty\n2,5\n2,6\n", ",", sheet="Lines", places=lines)
    places: list = []
    flatten(
        [head[0], part[0]],
        DocumentForm((LineForm("Lines", "Record"),), needs_document=False),
        stood=[records[0], lines[0]],
        places=places,
    )
    # record 1 has no line: its own row; record 2's rows are its lines'
    assert places == [("Records", 2), ("Lines", 2), ("Lines", 3)]

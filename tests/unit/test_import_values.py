"""What a file cell becomes, and why a row is refused."""

from __future__ import annotations

import pytest
from dotmac_imports.contracts import FieldSet, FieldSpec
from dotmac_imports.values import (
    DAMAGED_CELL,
    FORMULA_CELL,
    NUMBER_CELL,
    Formats,
    formats_of,
    read_row,
)

FIELDS = FieldSet(
    (
        FieldSpec("reference", required=True),
        FieldSpec("amount", value_type="decimal", decimals=2, required=True),
        FieldSpec("due", value_type="date"),
        FieldSpec("payment_status"),
    )
)


def codes(row: dict[str, str]) -> list[tuple[str, str | None, int | None]]:
    _, issues = read_row(FIELDS, row, Formats("dmy"), number=7)
    return [(issue.code, issue.field, issue.row) for issue in issues]


def test_a_row_comes_in_one_written_form() -> None:
    read, issues = read_row(
        FIELDS,
        {"reference": "007", "amount": "1,200.5", "due": "1/3/2026", "x": "y"},
        Formats("dmy"),
        number=2,
    )
    assert not issues
    assert read == {
        "reference": "007",
        "amount": "1200.5",
        "due": "2026-03-01",
        "x": "y",
    }


@pytest.mark.parametrize(
    ("cell", "code"),
    [
        (FORMULA_CELL, "formula_cell"),
        (NUMBER_CELL, "number_cell"),
        (DAMAGED_CELL, "number_damaged"),
        ("#ref!", "error_cell"),
    ],
)
def test_a_cell_nobody_can_vouch_for_is_refused(cell: str, code: str) -> None:
    assert codes({"reference": cell}) == [(code, "reference", 7)]


@pytest.mark.parametrize("word", ["Approved", "POSTED", "paid", "cleared"])
def test_a_file_never_marks_money_as_moved(word: str) -> None:
    assert codes({"payment_status": word}) == [
        ("status_not_from_a_file", "payment_status", 7)
    ]


def test_a_missing_amount_is_not_zero_and_a_missing_date_is_not_today() -> None:
    read, issues = read_row(FIELDS, {"amount": "", "due": ""}, Formats(), number=2)
    assert [issue.code for issue in issues] == ["value_required"]
    assert read["due"] == ""


def test_a_refused_cell_keeps_its_text_and_no_message_holds_it() -> None:
    read, issues = read_row(FIELDS, {"amount": "12,3x"}, Formats(), number=2)
    assert read["amount"] == "12,3x"
    assert all("12,3x" not in issue.message for issue in issues)


def test_stored_formats() -> None:
    assert formats_of(None) == Formats("iso", "point")
    assert formats_of({"date": "mdy", "decimal": "comma"}) == Formats("mdy", "comma")

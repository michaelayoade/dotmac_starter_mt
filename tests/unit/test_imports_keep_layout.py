"""A matching made by hand is kept as a layout, and never over another one.
Written new, not run.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from dotmac_imports.layouts import LayoutRefused, keep_layout


class _Db:
    def __init__(self, taken: Any = None) -> None:
        self.taken = taken
        self.added: list[Any] = []

    def scalar(self, statement: Any) -> Any:
        return self.taken

    def add(self, row: Any) -> None:
        self.added.append(row)

    def flush(self) -> None:
        return None


def _keep(db: _Db, name: str = "Bank of made-up") -> None:
    keep_layout(
        db,  # type: ignore[arg-type]
        uuid4(),
        "payee",
        name,
        mapping=(("name", "Who"), ("reference", "Ref no")),
        date_order="dmy",
        decimal_sign="comma",
        heading_row=3,
    )


def test_the_layout_holds_the_columns_and_how_the_file_is_written() -> None:
    db = _Db()
    _keep(db)
    layout, *columns = db.added
    assert (layout.skip_rows, str(layout.date_order)) == (2, "dmy")
    assert [(c.line, c.field, c.heading) for c in columns] == [
        (1, "name", "Who"),
        (2, "reference", "Ref no"),
    ]
    assert {c.layout for c in columns} == {layout.id}


def test_a_taken_name_is_refused() -> None:
    db = _Db(taken=uuid4())
    with pytest.raises(LayoutRefused):
        _keep(db)
    assert db.added == []

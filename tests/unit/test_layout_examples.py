"""A module's example of a file layout is data: it becomes a draft when copied."""

from __future__ import annotations

import pytest
from dotmac_kernel.report_declarations import LayoutExample

COLUMNS = ({"heading": "Account", "sources": [{"field": "account"}]},)


def test_the_draft_has_the_examples_columns_under_the_given_name() -> None:
    example = LayoutExample("pay.salary", "Salary file", "pay.lines", COLUMNS)
    spec = example.spec("Our bank")
    assert spec["name"] == "Our bank" and spec["data"] == "pay.lines"
    assert spec["columns"] == [dict(COLUMNS[0])]
    assert spec["file_type"] == "csv"


@pytest.mark.parametrize(
    "said",
    [
        {"code": "salary"},
        {"label": " "},
        {"columns": ()},
        {"file_type": "py"},
    ],
)
def test_an_incomplete_example_is_refused(said: dict[str, object]) -> None:
    given = {"code": "pay.salary", "label": "S", "data": "d", "columns": COLUMNS}
    with pytest.raises(ValueError):
        LayoutExample(**{**given, **said})  # type: ignore[arg-type]

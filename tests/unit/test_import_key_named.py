"""A row without its key column is refused with the column's name as the file
shows it (D-2396). Written new, not run."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_imports import service
from dotmac_imports.contracts import FieldSet, FieldSpec, RowStatus
from dotmac_imports.kinds import ImportRecord
from dotmac_imports.records import judge

_KIND = SimpleNamespace(
    record_key=("account", "reference"),
    fields=FieldSet(
        (FieldSpec("account"), FieldSpec("reference", label="Reference")),
    ),
)
_ROW = ImportRecord(({"account": "1", "reference": ""},), (1,))


@pytest.mark.parametrize(
    ("headings", "shown"),
    [({"reference": "Teller no."}, "Teller no."), ({}, "Reference")],
)
def test_the_blank_key_column_is_named(headings: dict[str, str], shown: str) -> None:
    verdict = judge(_KIND, SimpleNamespace(headings=headings), _ROW, {})  # type: ignore[arg-type]
    assert verdict.status is RowStatus.ERROR
    (issue,) = verdict.issues
    assert issue.field == "reference"
    assert issue.message == f'"{shown}" is blank: every row needs it'


def test_a_run_tells_its_kind_the_headings_of_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "starter_of", lambda run: uuid.uuid4())
    run = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        destination="",
        sheet="",
        choices=None,
        column_mapping=[["reference", "Teller no."]],
    )
    context = service._context(None, run)  # type: ignore[arg-type]
    assert context.headings == {"reference": "Teller no."}

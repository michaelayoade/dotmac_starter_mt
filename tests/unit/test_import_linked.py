"""A field of a data object as an import field: only roads that are marked, and
a linked record found with the person's own rights."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_imports import linked
from dotmac_imports.contracts import FieldDeclarationError, FieldSet, FieldSpec
from dotmac_imports.values import Formats, ValueRefused, read_row
from dotmac_kernel.datasets import LIST, LOAD, STAFF, SourceColumn


def test_only_a_field_marked_for_loading_is_imported() -> None:
    assert FieldSpec.of(SourceColumn("code", uses=LIST | LOAD)).name == "code"
    with pytest.raises(FieldDeclarationError, match="not marked LOAD"):
        FieldSpec.of(SourceColumn("code", uses=LIST))


def test_the_data_objects_range_is_kept() -> None:
    spec = FieldSpec.of(
        SourceColumn("size", type="integer", least=1, most=5, uses=LOAD)
    )
    fields = FieldSet((spec,))
    for text, codes in (("1", []), ("0", ["out_of_range"]), ("6", ["out_of_range"])):
        _, issues = read_row(fields, {"size": text}, Formats(), number=1)
        assert [issue.code for issue in issues] == codes


def records(
    monkeypatch: pytest.MonkeyPatch,
    held: set[str],
    rows: list[dict[str, str]],
    audience: str = STAFF,
) -> linked.Records:
    def page(db: Any, scope: Any, query: Any) -> Any:
        assert query.offered and query.viewer.audience == audience
        return SimpleNamespace(rows=rows, next=None)

    data = SimpleNamespace(
        code="widgets.accounts",
        key="id",
        named_by=("name",),
        permission="widgets.accounts.read",
        sees_all=None,
        columns=(
            SimpleNamespace(name="id", permission=None),
            SimpleNamespace(name="name", permission=None),
            SimpleNamespace(name="code", permission="widgets.accounts.codes"),
        ),
        reader=SimpleNamespace(page=page),
        name_of=lambda row: row["name"],
    )
    monkeypatch.setattr(linked, "installed_datasets", lambda: (data,))
    monkeypatch.setattr(
        linked,
        "held_rights",
        lambda db, caller, codes: frozenset(codes) & frozenset(held),
    )
    caller = SimpleNamespace(tenant_id=uuid.uuid4(), person_id=uuid.uuid4())
    return linked.Records(None, caller, audience)  # type: ignore[arg-type]


ROWS = [
    {"id": "k1", "name": "Main"},
    {"id": "k2", "name": "Twin"},
    {"id": "k3", "name": "twin"},
]


def refused(found: linked.Records, text: str) -> str:
    with pytest.raises(ValueRefused) as caught:
        found.key("widgets.accounts", text)
    return caught.value.code


def test_a_record_is_found_by_its_one_name(monkeypatch: pytest.MonkeyPatch) -> None:
    found = records(monkeypatch, {"widgets.accounts.read"}, ROWS)
    assert found.key("widgets.accounts", " main ") == "k1"
    assert refused(found, "Twin") == "record_not_clear"
    assert refused(found, "Other") == "record_not_found"


def test_the_code_names_a_record_only_for_who_may_read_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [{"id": "k1", "name": "Main", "code": "M-1"}]
    reader = records(monkeypatch, {"widgets.accounts.read"}, rows)
    assert refused(reader, "M-1") == "record_not_found"
    held = {"widgets.accounts.read", "widgets.accounts.codes"}
    assert records(monkeypatch, held, rows).key("widgets.accounts", "m-1") == "k1"


def test_without_the_right_nothing_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    found = records(monkeypatch, set(), ROWS)
    assert refused(found, "Main") == "record_not_found"


def test_too_much_data_refuses_and_never_guesses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(linked, "MOST_RECORDS", 2)
    found = records(monkeypatch, {"widgets.accounts.read"}, ROWS)
    assert refused(found, "Main") == "too_many_records"


def test_records_are_asked_as_the_runs_audience(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = records(monkeypatch, {"widgets.accounts.read"}, ROWS, "customer")
    assert found.key("widgets.accounts", "main") == "k1"

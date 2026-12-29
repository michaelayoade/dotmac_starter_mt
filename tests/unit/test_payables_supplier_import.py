"""Suppliers from a file: the company is made once, never twice. Written new,
not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_imports.contracts import RowRejected
from dotmac_imports.kinds import ImportRecord
from dotmac_kernel.models import PartyType
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import supplier_import as loads

_ROW = {"name": "Made-up Supplies", "payment_days": "30", "currency_code": "ngn"}


class _Db:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)

    def flush(self) -> None:
        return None


def _context() -> Any:
    return SimpleNamespace(db=_Db(), tenant_id=uuid4(), actor_id=uuid4())


def _record() -> ImportRecord:
    return ImportRecord((dict(_ROW),), (1,))


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    companies: list[Any] = []

    def make(db: Any, **said: Any) -> Any:
        companies.append(said["company"])
        return uuid4()

    monkeypatch.setattr(loads.new_supplier, "make_company", make)
    monkeypatch.setattr(loads.new_supplier, "find_doubles", lambda db, **said: ())
    monkeypatch.setattr(loads, "find_doubles", lambda db, **said: ())
    monkeypatch.setattr(loads, "_can", lambda context: lambda code: True)
    return companies


def test_a_company_that_is_not_there_is_made_with_its_terms(
    made: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loads, "_named", lambda context, name: [])
    context = _context()
    said = loads.write(context, _record())
    assert [c.name for c in made] == ["Made-up Supplies"]
    assert said["made_company"] == [said["company"]]
    [terms] = context.db.added
    assert (terms.payment_days, terms.currency_code) == (30, "NGN")


def test_a_company_that_is_there_takes_the_terms(
    made: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    there = uuid4()
    monkeypatch.setattr(loads, "_named", lambda context, name: [there])
    context = _context()
    said = loads.write(context, _record())
    assert (said["company"], said["made_company"]) == (str(there), [])
    assert made == []
    assert context.db.added[0].supplier == there


def test_a_shared_name_is_for_a_person(
    made: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loads, "_named", lambda context, name: [uuid4(), uuid4()])
    context = _context()
    with pytest.raises(RowRejected):
        loads.write(context, _record())
    assert made == [] and context.db.added == []


def test_a_person_is_made_as_a_person(
    made: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    persons: list[Any] = []

    def make(db: Any, **said: Any) -> Any:
        persons.append(said["person"])
        return uuid4()

    monkeypatch.setattr(loads.new_supplier, "make_person", make)
    row = {**_ROW, "name": "Ada", "last_name": "Made-up", "made_as": "Person"}
    context = _context()
    loads.write(context, ImportRecord((row,), (1,)))
    assert [(p.first_name, p.last_name) for p in persons] == [("Ada", "Made-up")]
    assert made == [] and len(context.db.added) == 1


def test_a_last_name_with_a_company_is_refused(
    made: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    row = {**_ROW, "last_name": "Made-up"}
    context = _context()
    with pytest.raises(RowRejected):
        loads.write(context, ImportRecord((row,), (1,)))
    assert made == [] and context.db.added == []


_PERSON = {**_ROW, "name": "Ada", "last_name": "Made-up", "made_as": "person"}


@pytest.mark.parametrize("supplier_already", [True, False])
def test_a_person_of_that_name_counts_only_where_they_are_a_supplier(
    made: list[Any], monkeypatch: pytest.MonkeyPatch, supplier_already: bool
) -> None:
    there = uuid4()

    def find(db: Any, **said: Any) -> Any:
        return ((there, "Ada Made-up"),) if said["kind"] == PartyType.person else ()

    monkeypatch.setattr(loads, "find_doubles", find)
    monkeypatch.setattr(
        loads, "_has_terms", stand_in(loads._has_terms, lambda *a: supplier_already)
    )
    record = ImportRecord((_PERSON,), (1,))
    context = _context()
    assert loads.exists(context, record) is supplier_already
    issues = [issue.code for issue in loads.check(context, record)]
    assert issues == ([] if supplier_already else ["likely_double"])


@pytest.mark.parametrize("same_phone", [True, False])
def test_the_name_alone_does_not_skip_a_row_that_says_how_to_reach(
    made: list[Any], monkeypatch: pytest.MonkeyPatch, same_phone: bool
) -> None:
    # D-1610
    there = uuid4()

    def find(db: Any, **said: Any) -> Any:
        by_name = said["kind"] == PartyType.person and said["name"]
        by_phone = said["kind"] == PartyType.person and not said["name"] and same_phone
        return ((there, "Ada Made-up"),) if by_name or by_phone else ()

    monkeypatch.setattr(loads, "find_doubles", find)
    monkeypatch.setattr(
        loads, "_has_terms", stand_in(loads._has_terms, lambda *a: True)
    )
    record = ImportRecord(({**_PERSON, "phone": "+2340000000000"},), (1,))
    context = _context()
    assert loads.exists(context, record) is same_phone
    issues = [issue.code for issue in loads.check(context, record)]
    assert issues == ([] if same_phone else ["likely_double"])


def test_a_new_person_passes_the_check_and_is_not_there(
    made: list[Any],
) -> None:
    record = ImportRecord((_PERSON,), (1,))
    context = _context()
    assert loads.check(context, record) == []
    assert loads.exists(context, record) is False


def test_it_stands_in_the_place_of_the_load_from_the_definition() -> None:
    assert loads.SUPPLIER_KIND.code == "payables.supplier"
    assert loads.SUPPLIER_KIND.also == ("payables.supplier.change",)


@pytest.mark.parametrize("said", ["NAIRA", "N1", "N G"])
def test_a_currency_that_is_no_three_letters_is_said_at_its_row(said: str) -> None:
    # D-1200
    record = ImportRecord(({**_ROW, "currency_code": said},), (1,))
    (issue,) = loads.check(_context(), record)
    assert (issue.code, issue.field) == ("bad_currency", "currency_code")


def test_with_a_needed_field_of_the_companys_own_the_file_is_refused(
    made: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # D-1201
    needed = SimpleNamespace(required=True)
    monkeypatch.setattr(loads, "own_fields", lambda ctx, resource: (needed,))
    context = _context()
    (issue,) = loads.check(context, _record())
    assert issue.code == "own_field_needed"
    with pytest.raises(RowRejected):
        loads.write(context, _record())
    assert made == [] and context.db.added == []

"""Reads that named what is not there (D-1819, D-1825, D-1830, D-1835). No
database: the session is stood in, the code and its types are real. Written, not
run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_expenses import choices
from dotmac_inbox_operations.screens.manifest import AVAILABILITY
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.lists import STAFF
from dotmac_kernel.models import Party
from dotmac_people import department_heads
from dotmac_people.contracts import ResolutionResult
from dotmac_services import addresses_link


def test_the_people_to_choose_are_persons() -> None:
    asked = []
    db = SimpleNamespace(execute=lambda statement: asked.append(statement) or [])
    tenant = uuid4()
    assert choices.people(SimpleNamespace(db=db, tenant_id=tenant), uuid4()) == []
    employed = choices.employed_people(db, tenant).order_by(Party.display_name)
    assert str(asked[0]) == str(employed)
    assert asked[0]._limit_clause is None


def test_own_availability_is_the_askers_person() -> None:
    person = uuid4()
    said = AVAILABILITY.data.reader.own(Viewer(person, lambda code: False, STAFF))
    assert str(person) in said.compile().params.values()


def test_the_head_is_the_first_the_resolution_names(monkeypatch) -> None:
    monkeypatch.setattr(
        department_heads,
        "resolve_department_head",
        lambda *a, **k: ResolutionResult(employee_ids=(uuid4(),)),
    )
    party = uuid4()
    answers = iter([uuid4(), party])
    db = SimpleNamespace(scalar=lambda *a: next(answers))
    assert department_heads.HEADS.head(db, uuid4(), uuid4()) == party


def test_a_delegated_range_is_said_and_found_by_its_parts(monkeypatch) -> None:
    said = []

    def execute(statement):
        said.append(statement.compile().params)
        return SimpleNamespace(all=lambda: [])

    monkeypatch.setattr(
        addresses_link, "delegated_prefix_for", lambda *a, **k: "2001:db8:1::/56"
    )
    link = addresses_link.Addresses()
    db = SimpleNamespace(scalar=lambda *a: None, execute=execute)
    assert link.of_service(db, uuid4(), uuid4()) == (None, "2001:db8:1::/56")
    link._held(db, uuid4(), uuid4())
    assert {"2001:db8:1::", 56} <= set(said[-1].values())

"""A visit's time in words, its starting values, and material by code."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import DomainError
from dotmac_work_orders import field


def test_time_worked_reads_in_hours_and_minutes() -> None:
    assert field.hours(7500) == "2 h 05 min"


def test_a_visit_starts_with_what_its_sort_says(monkeypatch) -> None:
    held = "priority=high; minutes=90; photos=x; skills=fibre, splicing; odd"
    monkeypatch.setattr(field, "resolve_value", lambda *a, **k: held)
    assert field.starting(None, uuid4(), "repair") == {
        "priority": "high",
        "estimated_duration_minutes": 90,
        "skills": "fibre, splicing",
    }
    assert field.starting(None, uuid4(), "no such sort") == {}


def test_material_needs_a_place_it_is_taken_from(monkeypatch) -> None:
    monkeypatch.setattr(field, "object_session", lambda row: object())
    row = SimpleNamespace(warehouse_id=None, installer_id=None)
    with pytest.raises(DomainError):
        field.record_material(row, SimpleNamespace(values={}))


def test_material_comes_from_the_installers_own_place_unless_said(
    monkeypatch,
) -> None:
    place = uuid4()
    held = SimpleNamespace(place_of=lambda db, tenant, installer: place)
    monkeypatch.setattr(field, "object_session", lambda row: object())
    monkeypatch.setattr(field, "_CARRIED", [held])
    row = SimpleNamespace(warehouse_id=None, installer_id=uuid4(), tenant_id=uuid4())
    field.from_own_place(row)
    assert row.warehouse_id == str(place)
    row.warehouse_id = "said by staff"
    field.from_own_place(row)
    assert row.warehouse_id == "said by staff"


def test_a_visit_takes_over_only_what_is_empty(monkeypatch) -> None:
    found = field.Place(address="1 Test Road", notes="Blue gate", customer=uuid4())
    monkeypatch.setattr(field, "_PLACE", [lambda db, row: found])
    row = SimpleNamespace(address="Typed", access_notes=None, customer_id=None)
    field.fill_place(None, row)
    assert (row.address, row.access_notes) == ("Typed", "Blue gate")
    assert row.customer_id == found.customer


def test_a_visit_naming_somebody_else_than_the_service_is_refused(
    monkeypatch,
) -> None:
    named, held = uuid4(), uuid4()
    monkeypatch.setattr(field, "_PLACE", [lambda db, row: field.Place(customer=held)])
    # nobody's name is looked up, so none can be said
    db = SimpleNamespace()
    row = SimpleNamespace(customer_id=named, tenant_id=uuid4())
    with pytest.raises(DomainError) as refused:
        field.same_party(db, row)
    assert str(refused.value) == (
        "The visit and its service are for two different customers. "
        "Correct the customer or the service."
    )
    row.customer_id = held
    field.same_party(db, row)

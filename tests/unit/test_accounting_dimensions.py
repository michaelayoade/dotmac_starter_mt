"""Departments as links: a booking names the record, the ledger finds the value."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from types import SimpleNamespace

from dotmac_accounting import dimensions
from dotmac_accounting.manifest import module
from dotmac_accounting.models import AccountingDimension, AccountingDimensionValue
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_service import TENANT, db  # noqa: F401


def _people(monkeypatch, record_id) -> None:
    monkeypatch.setattr(
        dimensions, "_followable", lambda kind: SimpleNamespace(code=kind)
    )
    monkeypatch.setattr(
        dimensions,
        "_records",
        stand_in(dimensions._records, lambda *_: {record_id: ("ops", "Operations")}),
    )


def _dimension(db):
    row = AccountingDimension(
        tenant_id=TENANT,
        code="DEPT",
        name="Department",
        record_kind="people.staff_department",
    )
    db.add(row)
    db.flush()
    return row


def test_a_named_record_becomes_one_value(db, monkeypatch) -> None:
    record = uuid.uuid4()
    dimension = _dimension(db)
    _people(monkeypatch, record)
    named = (("people.staff_department", record),)
    first = dimensions.values_for(db, TENANT, named)
    assert first == dimensions.values_for(db, TENANT, named)
    (value,) = db.scalars(select(AccountingDimensionValue)).all()
    assert first == ((dimension.id, value.id),) and value.record_id == record


def test_a_kind_nothing_follows_adds_nothing(db) -> None:
    named = (("people.staff_department", uuid.uuid4()),)
    assert dimensions.values_for(db, TENANT, named) == ()


def test_people_is_optional() -> None:
    assert "people" in module.works_with
    assert "people" not in module.dependencies

"""Asking to pay by a provider's reference: what keeps the money from going to
the wrong agency, or twice."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payments import service_types
from dotmac_payments.manifest import module as payments
from dotmac_payroll import references
from dotmac_payroll.manifest import module as payroll


class _Db:
    def __init__(self, row) -> None:
        self.row = row

    def get(self, model, key):
        return self.row


def _asking(monkeypatch, row, live=True, connection=None):
    monkeypatch.setattr(
        service_types,
        "_connection",
        lambda ctx: (connection or row.connection_id, live),
    )
    return SimpleNamespace(db=_Db(row), tenant_id=row.tenant_id, now=datetime.now(UTC))


def _row(confirmed: bool = True):
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        connection_id=uuid4(),
        biller="Pension",
        number="4430731",
        status="active",
        confirmed_for=None,
    )
    if confirmed:
        row.confirmed_for = service_types._as_sent(row, (row.connection_id, True))
    return row


def test_a_confirmed_number_is_used(monkeypatch) -> None:
    row = _row()
    ctx = _asking(monkeypatch, row)
    assert service_types.number_of(ctx, str(row.id)) == "4430731"


@pytest.mark.parametrize("what", ["never", "number", "biller", "demo"])
def test_what_was_not_confirmed_is_refused(monkeypatch, what: str) -> None:
    row = _row(confirmed=what != "never")
    if what == "number":
        row.number = "999"
    if what == "biller":
        row.biller = "Another agency"
    ctx = _asking(monkeypatch, row, live=what != "demo")
    with pytest.raises(ConflictError):
        service_types.number_of(ctx, str(row.id))


def test_another_connections_number_is_refused(monkeypatch) -> None:
    row = _row()
    ctx = _asking(monkeypatch, row, connection=uuid4())
    with pytest.raises(ConflictError):
        service_types.number_of(ctx, str(row.id))


@pytest.mark.parametrize(
    ("status", "differs", "open_"),
    [("waiting", False, True), ("paid", False, True), ("paid", True, False)],
)
def test_what_holds_back_a_second_payment(monkeypatch, status, differs, open_) -> None:
    held = SimpleNamespace(
        status=status, amount_differs=differs, number="1234", order_id="o"
    )
    keeper = SimpleNamespace(waiting=lambda *a: [held])
    monkeypatch.setattr(references, "asked", lambda: keeper)
    number = references.open_reference(None, uuid4(), "2100", "PFA", "NGN")
    assert number == ("1234" if open_ else None)


def test_nobody_manages_the_list_until_given_the_right() -> None:
    (right,) = (
        p for p in payments.permissions if p.code == "payments.service_type.change"
    )
    assert right.sensitive and tuple(right.default_roles) == (right.code,)


def test_the_job_books_with_the_right_to_pay_deductions() -> None:
    (job,) = (j for j in payroll.jobs if j.code == "payroll.ask_references")
    (task,) = (t for t in payroll.tasks if t.code == "book_reference")
    assert tuple(job.permissions) == ("payroll.statutory.pay",)
    assert tuple(task.permissions) == ("payroll.statutory.pay",)


def test_a_connection_that_says_neither_live_nor_demo_is_refused(monkeypatch) -> None:
    from dotmac_integration import payments as integrator
    from dotmac_payments import references_provider
    from dotmac_payments.integration_link import _Integrator

    monkeypatch.setattr(
        integrator,
        "reference_connection",
        stand_in(integrator.reference_connection, lambda db, **kw: (uuid4(), None)),
    )
    monkeypatch.setattr(references_provider, "partner", lambda code: _Integrator())
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(ConflictError):
        service_types.number_of(ctx, str(uuid4()))
    assert service_types.choices(ctx) == []


def test_a_module_that_is_away_shows_none_of_its_rows(monkeypatch) -> None:
    from dotmac_payments import references as kept

    monkeypatch.setattr(kept, "_subjects", list)
    viewer = SimpleNamespace(holds=lambda code: True)
    assert str(kept.hidden_from(viewer)) == "false"


def test_without_the_integrator_nothing_waiting_is_ended(monkeypatch) -> None:
    from dotmac_payments import references, references_provider

    # its own "nobody gives references", not whatever another case installed
    monkeypatch.setattr(references_provider, "partner", lambda code: None)

    held = SimpleNamespace(status="waiting", number="4430", detail={})
    monkeypatch.setattr(references, "_locked", lambda ctx, one: held)
    ctx = SimpleNamespace(db=MagicMock(), tenant_id=uuid4(), now=datetime.now(UTC))
    with pytest.raises(ConflictError):
        references.expire(ctx, str(uuid4()), {})
    assert held.status == "waiting"

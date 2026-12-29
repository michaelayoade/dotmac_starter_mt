"""Unused leave paid while employed: the company's numbers, and once only."""

from __future__ import annotations

import importlib
from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.doctype import kind_of
from dotmac_payroll import payroll_days
from dotmac_payroll.service import PayrollRuleViolation
from dotmac_people import WorkRefused
from dotmac_people.encash import over_limit
from dotmac_people.records import EncashStatus, LeaveEncashment
from dotmac_people.settings import ENCASH_DAYS_A_YEAR


def test_nothing_is_paid_this_way_until_the_company_says_how_much() -> None:
    assert ENCASH_DAYS_A_YEAR.default == 0
    assert over_limit(Decimal(1), Decimal(20), Decimal(0), 0, 0)


@pytest.mark.parametrize(
    ("days", "left", "already", "allowed"),
    [(5, 20, 0, True), (5, 20, 6, False), (5, 8, 0, False), (10, 15, 0, True)],
)
def test_the_year_limit_and_the_days_that_remain(days, left, already, allowed) -> None:
    why = over_limit(Decimal(days), Decimal(left), Decimal(already), 10, 5)
    assert (why == "") is allowed


def test_posting_refuses_when_what_is_approved_changed(monkeypatch) -> None:
    facts = importlib.import_module("dotmac_people.payroll_fact_calls")
    rows = [SimpleNamespace(days=Decimal(3), status=EncashStatus.APPROVED)]
    monkeypatch.setattr(facts, "_staff", lambda *a: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(facts, "_approved", lambda *a: rows)
    db = SimpleNamespace(refresh=lambda *a, **k: None, flush=lambda: None)
    moved: list[str] = []
    monkeypatch.setattr(
        facts, "_moving", lambda _db, step: moved.append(step) or nullcontext()
    )
    slip = uuid4()
    with pytest.raises(WorkRefused):
        facts.encash_paid(db, uuid4(), uuid4(), "p", slip, Decimal(5))
    # payroll's road says the same words as payroll's own refusal
    with pytest.raises(PayrollRuleViolation, match="Leave changed"):
        payroll_days.encash_paid(db, uuid4(), uuid4(), "p", slip, Decimal(5))
    assert rows[0].status == EncashStatus.APPROVED
    facts.encash_paid(db, uuid4(), uuid4(), "p", slip, Decimal(3))
    assert (rows[0].status, rows[0].payslip_id) == (EncashStatus.PAID, slip)
    # the status moves by the declared step, not past the guard
    assert moved == ["mark_paid"]


def test_payroll_pays_and_takes_back_by_declared_steps() -> None:
    steps = {a.code: a for a in kind_of(LeaveEncashment.__table__).lifecycle.actions}
    for code, was, becomes in (
        ("mark_paid", "approved", "paid"),
        ("take_back_paid", "paid", "approved"),
    ):
        action = steps[code]
        assert (list(action.from_states), action.to) == ([was], becomes)
        assert action.job_only  # nobody presses it

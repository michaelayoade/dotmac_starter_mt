"""For the architect's money reading: a foreign claim or bill is booked at a
kept rate, never silently 1. Figures: 100 in another currency at 1500 is
150000 in the company's; before, the claim was refused and the bill without a
rate module went in at 1 (100)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_expenses import booking_claims
from dotmac_payables import actions
from dotmac_payables.contracts import InvalidTransition


def test_a_claim_keeps_its_first_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(booking_claims, "company_currency", lambda db, t: "NGN")
    monkeypatch.setattr(
        booking_claims,
        "document_rate",
        lambda *a, **k: asked.append("x") or Decimal("1500"),
    )
    claim = SimpleNamespace(id=uuid4(), currency_code="USD", rate=None)
    db = SimpleNamespace(flush=lambda: None)

    first = booking_claims.kept_rate(db, uuid4(), claim, date(2026, 1, 5), "a")
    again = booking_claims.kept_rate(db, uuid4(), claim, date(2026, 2, 5), "a")

    assert first == again == Decimal("1500.000000")
    assert Decimal("100") * first == Decimal("150000")
    assert asked == ["x"]


def test_a_foreign_bill_without_a_rate_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(actions, "company_currency", lambda db, t: "NGN")
    monkeypatch.setattr(actions, "document_rate", lambda *a, **k: None)
    bill = SimpleNamespace(id=uuid4(), currency_code="USD", rate=None, rate_reason=None)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id="a")

    with pytest.raises(InvalidTransition):
        actions._keep_rate(ctx, bill, "supplier_bill", date(2026, 1, 5))

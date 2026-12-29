"""What is left of one's own advance."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_expenses import forms, money
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.mark.parametrize(
    "status,shown", [("draft", ()), ("paid_out", (("Left", "1,200.00 NGN"),))]
)
def test_left_shows_once_paid_out(
    monkeypatch: pytest.MonkeyPatch, status: str, shown: tuple
) -> None:
    tenant = uuid4()
    advance = SimpleNamespace(tenant_id=tenant, status=status, currency_code="NGN")
    ctx = SimpleNamespace(tenant_id=tenant, db=SimpleNamespace(get=lambda *a: advance))
    monkeypatch.setattr(
        money, "advance_left", stand_in(money.advance_left, lambda *a: Decimal(1200))
    )
    assert forms.own_advance(ctx, uuid4()).figures == shown  # type: ignore[arg-type]

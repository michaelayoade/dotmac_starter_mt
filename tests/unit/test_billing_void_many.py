"""What may be cancelled together with others.

Written, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import money_buttons
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in

NOW = datetime(2026, 4, 20, tzinfo=UTC)


def _asked(monkeypatch, *, paid=(), periods=(), on=True, paying=False, **changed):
    invoice = SimpleNamespace(
        **{
            "id": uuid4(),
            "issued_at": datetime(2026, 4, 2, tzinfo=UTC),
            "authoring_mode": "explicit_multiline",
            "grand_total": Decimal("100"),
            "open": Decimal("100"),
            **changed,
        }
    )
    monkeypatch.setattr(
        money_buttons.money_back,
        "cancels_together",
        stand_in(money_buttons.money_back.cancels_together, lambda *a: on),
    )
    monkeypatch.setattr(
        money_buttons.money_back,
        "being_paid",
        stand_in(money_buttons.money_back.being_paid, lambda *a: paying),
    )
    monkeypatch.setattr(
        money_buttons.money_back,
        "_paying",
        stand_in(money_buttons.money_back._paying, lambda *a, **k: paid),
    )
    monkeypatch.setattr(
        money_buttons.service,
        "period_lines",
        stand_in(money_buttons.service.period_lines, lambda *a, **k: list(periods)),
    )
    monkeypatch.setattr(money_buttons, "company_zone", lambda *a: UTC)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), now=NOW)
    money_buttons._many_allowed(ctx, invoice, invoice.open)


def test_an_untouched_invoice_of_this_month_may_go(monkeypatch) -> None:
    _asked(monkeypatch)


@pytest.mark.parametrize(
    "changed",
    [
        {"issued_at": None},
        {"issued_at": datetime(2026, 3, 30, tzinfo=UTC)},
        {"authoring_mode": "imported_open_item"},
        {"open": Decimal("60")},
        {"paid": [object()]},
        {"periods": [object()]},
        {"on": False},
        {"paying": True},
    ],
)
def test_anything_else_goes_one_by_one(monkeypatch, changed) -> None:
    with pytest.raises(ActionRefused):
        _asked(monkeypatch, **changed)

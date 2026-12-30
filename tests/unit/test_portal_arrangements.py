"""A customer asks for a payment arrangement: only their own account, only
within the settings, only while switched on."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_collections.agreeing import ArrangementRefused
from dotmac_collections.billing_portal_link import _Overdue as Overdue
from dotmac_collections.billing_portal_link import _said as said
from dotmac_collections.billing_portal_link import _split as split
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import arrangement_portal as portal

NOW = datetime(2026, 12, 1, tzinfo=UTC)
MINE, OTHER = uuid.uuid4(), uuid.uuid4()
ACCOUNT = uuid.uuid4()
OWED = Overdue((uuid.uuid4(),), Decimal("100.00"), Decimal("0.01"), "NGN")


def test_the_parts_add_up_to_what_is_owed() -> None:
    parts = split(OWED, 3, date(2026, 12, 10), 30)
    assert [part.amount for part in parts] == [
        Decimal("33.33"),
        Decimal("33.33"),
        Decimal("33.34"),
    ]
    assert [part.due for part in parts] == [
        date(2026, 12, 10),
        date(2027, 1, 9),
        date(2027, 2, 8),
    ]
    assert said(parts, "NGN").startswith("NGN 33.33 on 10 December 2026; ")


def test_a_part_of_nothing_is_refused() -> None:
    owed = Overdue((uuid.uuid4(),), Decimal("0.02"), Decimal("0.01"), "NGN")
    with pytest.raises(ArrangementRefused):
        split(owed, 3, date(2026, 12, 10), 30)


def _ctx(audience: str = "customer") -> SimpleNamespace:
    return SimpleNamespace(audience=audience, db=None, tenant_id=uuid.uuid4(), now=NOW)


def _values(customer: uuid.UUID) -> dict[str, object]:
    return {
        "customer_id": customer,
        "billing_account_id": ACCOUNT,
        "number_of_parts": 2,
        "first_day": date(2026, 12, 5),
    }


def test_nothing_is_asked_while_switched_off(monkeypatch) -> None:
    monkeypatch.setattr(
        portal, "portal_open", stand_in(portal.portal_open, lambda *a: False)
    )
    with pytest.raises(ActionRefused):
        portal.ask(_ctx(), uuid.uuid4(), _values(MINE))


def test_another_customers_account_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(
        portal, "portal_open", stand_in(portal.portal_open, lambda *a: True)
    )
    held = SimpleNamespace(customer_id=OTHER)
    monkeypatch.setattr(
        portal, "account_brief", stand_in(portal.account_brief, lambda db, **kw: held)
    )
    with pytest.raises(ActionRefused):
        portal.ask(_ctx(), uuid.uuid4(), _values(MINE))

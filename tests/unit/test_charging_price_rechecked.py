"""A protected price does not move by a change planned before it was protected.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import price_changes

TENANT = uuid.uuid4()


@pytest.mark.parametrize(
    ("source", "carried_is_agreed", "why"),
    [
        ("agreed", False, "keeps their agreed price"),
        ("carried_over", True, "keeps their carried-over price"),
        ("carried_over", False, ""),
        ("plan_version", True, ""),
    ],
)
def test_which_prices_never_move(monkeypatch, source, carried_is_agreed, why) -> None:
    monkeypatch.setattr(
        price_changes,
        "_setting",
        stand_in(price_changes._setting, lambda *a: carried_is_agreed),
    )
    line = SimpleNamespace(price_source=source)
    assert price_changes.protected(None, TENANT, line) == why


@pytest.mark.parametrize("source", ["agreed", "carried_over"])
def test_a_change_planned_earlier_is_withdrawn_when_applied(
    monkeypatch, source
) -> None:
    """100.00 carried over, 120.00 planned while the setting was off; on again:
    the price stays 100.00 (107.50 at 7.5%, 110.00 at 10%)."""
    now = datetime(2027, 4, 1, tzinfo=UTC)
    contract = SimpleNamespace(
        id=uuid.uuid4(), tenant_id=TENANT, status="active", planned_step=None
    )
    old = uuid.uuid4()
    row = SimpleNamespace(
        line_key=uuid.uuid4(),
        old_version_id=old,
        old_price=Decimal(100),
        quantity=Decimal(1),
        discount_amount=Decimal(0),
        state="planned",
        why=None,
        said_day=None,
    )
    line = SimpleNamespace(
        price_source=source,
        offer_version_id=old,
        unit_price=Decimal(100),
        quantity=Decimal(1),
        discount_amount=Decimal(0),
    )
    found = iter([contract, SimpleNamespace(id=uuid.uuid4()), line])
    db = SimpleNamespace(
        scalar=lambda _query: next(found),
        scalars=lambda _query: SimpleNamespace(all=lambda: [row]),
        flush=lambda: None,
    )
    monkeypatch.setattr(price_changes, "company_day", lambda *a: now.date())
    monkeypatch.setattr(
        price_changes, "_setting", stand_in(price_changes._setting, lambda *a: True)
    )
    monkeypatch.setattr(
        price_changes,
        "_write",
        stand_in(price_changes._write, lambda *a: pytest.fail("the price moved")),
    )
    assert price_changes.apply_contract(db, TENANT, contract.id, now) == 0
    assert row.state == "withdrawn"
    assert row.why.startswith("keeps their")

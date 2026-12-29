"""A count takes what is missing, even when somebody holds it. Not run."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inventory.contracts import COUNTED_MISSING
from dotmac_inventory.posting import _give_up, _Rows


def test_the_newest_hold_goes_short_first() -> None:
    item, store = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    balance = SimpleNamespace(
        item_id=item.id, warehouse_id=store.id, quantity_reserved=Decimal(5)
    )
    holds = [
        SimpleNamespace(
            id=uuid4(),
            item_id=item.id,
            warehouse_id=store.id,
            lot_id=None,
            status="reserved",
            created_at=datetime(2026, 12, day, tzinfo=UTC),
            quantity_remaining=Decimal(amount),
            quantity_released=Decimal(0),
            cancellation_reason=None,
        )
        for day, amount in ((1, 3), (2, 2))
    ]
    locked = SimpleNamespace(tenant_id=uuid4(), actor_id="staff", all=lambda _m: [])
    rows = _Rows(locked, datetime.now(UTC))  # type: ignore[arg-type]
    rows.balances[(item.id, store.id)] = balance
    rows.reservations = {str(x.id): x for x in holds}

    left = _give_up(rows, item, store, None, Decimal(3))  # type: ignore[arg-type]

    assert left == 0 and balance.quantity_reserved == 2
    assert [x.status for x in holds] == ["short", "short"]
    assert [x.quantity_released for x in holds] == [Decimal(1), Decimal(2)]
    assert holds[0].cancellation_reason == COUNTED_MISSING

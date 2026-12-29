"""Booking is shown before it is done, so two runs make the same rows. Not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inventory.contracts import MovementKind
from dotmac_inventory.posting import _Rows


def test_two_runs_of_one_booking_make_the_same_movement() -> None:
    document, item_id, warehouse_id = uuid4(), uuid4(), uuid4()
    locked = SimpleNamespace(tenant_id=uuid4(), actor_id="staff", all=lambda _model: [])
    item = SimpleNamespace(id=item_id, currency_code="NGN")
    warehouse = SimpleNamespace(id=warehouse_id, allow_negative=False)

    def once() -> tuple[object, object, object]:
        rows = _Rows(locked, datetime.now(UTC))  # type: ignore[arg-type]
        rows.document = document
        balance = rows.balance(item, warehouse)  # type: ignore[arg-type]
        movement = rows.movement(
            kind=MovementKind.RECEIPT,
            item=item,  # type: ignore[arg-type]
            warehouse=warehouse,  # type: ignore[arg-type]
            balance=balance,
            lot_id=None,
            quantity=Decimal(1),
            value=Decimal(5),
            unit_cost=Decimal(5),
            difference=Decimal(0),
            source="s",
            day=date(2026, 12, 26),
        )
        return balance.id, movement.id, movement.movement_group_id

    assert once() == once()
    assert once()[2] == document

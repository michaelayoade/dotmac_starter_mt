"""Buying for a low stock level."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_inventory import purchase_link
from dotmac_kernel.exceptions import ConflictError
from dotmac_procurement import sources
from dotmac_procurement.ports import ShortLine


@pytest.mark.parametrize(("free", "wanted"), [("4", "16"), ("10", "10")])
def test_a_low_level_is_filled_up(monkeypatch, free: str, wanted: str) -> None:
    tenant, item = uuid.uuid4(), uuid.uuid4()
    level = SimpleNamespace(
        tenant_id=tenant, item=item, warehouse=None, reorder_at=Decimal(10)
    )
    goods = SimpleNamespace(id=item, name="Cable", base_uom="m")
    db = SimpleNamespace(get=lambda model, found: goods if found == item else level)
    monkeypatch.setattr(purchase_link, "free_stock", lambda *given: Decimal(free))

    line = purchase_link._level_short(db, tenant, uuid.uuid4(), 200)

    assert line.quantity == Decimal(wanted)


def test_what_is_not_low_is_not_asked_for(monkeypatch) -> None:
    tenant = uuid.uuid4()
    level = SimpleNamespace(
        tenant_id=tenant, item=uuid.uuid4(), warehouse=None, reorder_at=Decimal(10)
    )
    db = SimpleNamespace(get=lambda model, found: level)
    monkeypatch.setattr(purchase_link, "free_stock", lambda *given: Decimal(11))

    with pytest.raises(ConflictError, match="not low"):
        purchase_link._level_short(db, tenant, uuid.uuid4(), 200)


@pytest.mark.parametrize(
    ("found", "said"),
    [
        (None, "the material request was not found"),
        (SimpleNamespace(tenant_id=1, status="draft"), "is not approved"),
    ],
)
def test_a_request_that_can_not_be_bought_for_is_refused_in_words(
    found: SimpleNamespace | None, said: str
) -> None:
    db = SimpleNamespace(get=lambda *asked: found)
    with pytest.raises(ConflictError, match=said):
        purchase_link._short(db, 1, uuid.uuid4())


def test_a_level_that_is_not_there_is_refused_in_words() -> None:
    db = SimpleNamespace(get=lambda *asked: None)
    with pytest.raises(ConflictError, match="the stock level was not found"):
        purchase_link._level_short(db, 1, uuid.uuid4(), 200)


def test_what_is_on_order_is_not_ordered_again(monkeypatch) -> None:
    line = ShortLine(uuid.uuid4(), "Cable", Decimal(16), "m")
    monkeypatch.setattr(sources, "resolve", lambda *a, **k: 200)
    monkeypatch.setattr(sources.ports, "level_short", lambda: lambda *a: line)
    monkeypatch.setattr(sources, "_last_price", lambda *a: Decimal(1))
    row = SimpleNamespace(tenant_id=uuid.uuid4(), id=uuid.uuid4(), stock_level_id=1)
    added: list[object] = []
    db = SimpleNamespace(scalar=lambda query: None, add=added.append)

    monkeypatch.setattr(sources, "_on_order", lambda *a: Decimal(10))
    sources._from_level(db, row)
    assert added[0].quantity == Decimal(6)

    monkeypatch.setattr(sources, "_on_order", lambda *a: Decimal(16))
    with pytest.raises(ConflictError, match="already ordered"):
        sources._from_level(db, row)

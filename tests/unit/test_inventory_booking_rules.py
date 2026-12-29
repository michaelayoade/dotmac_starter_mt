"""The rules of booking a stock document, on rows in memory. Not run.

Each was protected by a test of the old writers, or only by their code.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_inventory import posting
from dotmac_inventory.contracts import CostingMethod, DocumentKind, ItemType
from dotmac_inventory.models import (
    Item,
    Lot,
    LotBalance,
    Serial,
    StockBalance,
    StockDocumentLine,
    Warehouse,
    _value_method,
)
from dotmac_inventory.service import (
    InsufficientStock,
    InventoryError,
    SerialUnavailable,
    TraceabilityRequired,
)
from dotmac_kernel.exceptions import BadRequestError

_NOW = datetime(2026, 12, 26, tzinfo=UTC)


def _thing(**said: Any) -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), **said)


class _Stock:
    """What a booking locks, kept from one booking to the next."""

    def __init__(self, **item: Any) -> None:
        self.item = _thing(
            **{
                "name": "Cable",
                "item_type": ItemType.STOCK,
                "costing_method": CostingMethod.WEIGHTED_AVERAGE,
                "standard_cost": None,
                "currency_code": "NGN",
                "track_lots": False,
                "track_serials": False,
                "is_active": True,
                **item,
            }
        )
        place = {
            "name": "Store",
            "is_active": True,
            "allows_receipts": True,
            "allows_issues": True,
            "allow_negative": False,
        }
        self.store, self.van = _thing(**place), _thing(**place)
        self.rows: dict[type, list[Any]] = {
            Item: [self.item],
            Warehouse: [self.store, self.van],
        }
        self.tenant_id, self.actor_id = uuid4(), "staff"

    def all(self, model: type) -> list[Any]:
        return self.rows.get(model, [])

    def book(self, kind: DocumentKind, quantity: str, **said: Any) -> Any:
        line = _thing(
            item=self.item.id,
            line=1,
            quantity=Decimal(quantity),
            unit_cost=None,
            currency_code=None,
            lot_code=None,
            lot=None,
            serial=None,
            serial_numbers=None,
            reservation=None,
            cause_line=None,
            updated_at=_NOW,
        )
        for name in ("unit_cost", "lot_code", "serial_numbers", "currency_code"):
            if name in said:
                setattr(line, name, said.pop(name))
        self.rows[StockDocumentLine] = [line]
        document = _thing(
            movement=kind,
            happened_on=date(2026, 12, 26),
            from_warehouse=self.store.id,
            to_warehouse=self.van.id,
            explanation="found",
        )
        if kind == DocumentKind.RECEIPT:
            document.to_warehouse = self.store.id
        line.document = document.id
        made = posting.book(self, document, None, _NOW)  # type: ignore[arg-type]
        for row in made:
            if isinstance(row, StockBalance | Lot | LotBalance | Serial):
                self.rows.setdefault(type(row), []).append(row)
        return SimpleNamespace(line=line, made=made)

    def balance(self, place: Any = None) -> Any:
        place = place or self.store
        (found,) = [x for x in self.all(StockBalance) if x.warehouse_id == place.id]
        return found


@pytest.fixture(autouse=True)
def _lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        posting, "lines_of", lambda locked, _d: locked.all(StockDocumentLine)
    )


def _receive(stock: _Stock, quantity: str, cost: str, **said: Any) -> Any:
    return stock.book(DocumentKind.RECEIPT, quantity, unit_cost=Decimal(cost), **said)


def test_average_cost_and_value_leaving() -> None:
    stock = _Stock()
    _receive(stock, "10", "5")
    _receive(stock, "10", "7")
    issued = stock.book(DocumentKind.ISSUE, "5")
    held = stock.balance()
    assert (held.quantity_on_hand, held.total_value) == (15, 90)
    assert issued.line.value == 30


def test_never_below_zero() -> None:
    stock = _Stock()
    _receive(stock, "2", "5")
    with pytest.raises(InsufficientStock, match="available"):
        stock.book(DocumentKind.ISSUE, "3")


def test_a_transfer_moves_value_and_makes_none() -> None:
    stock = _Stock()
    _receive(stock, "10", "8")
    moved = stock.book(DocumentKind.TRANSFER, "3")
    out, into = [x for x in moved.made if hasattr(x, "quantity_delta")]
    assert out.quantity_delta + into.quantity_delta == 0
    assert out.value_delta + into.value_delta == 0
    assert out.movement_group_id == into.movement_group_id
    assert stock.balance(stock.van).total_value == 24


def test_a_correction_is_signed_both_ways() -> None:
    stock = _Stock()
    _receive(stock, "3", "4")
    stock.book(DocumentKind.CORRECTION, "-1")
    stock.book(DocumentKind.CORRECTION, "2")
    assert stock.balance().quantity_on_hand == 4


def test_another_currency_is_refused() -> None:
    with pytest.raises(InventoryError, match="valued in NGN"):
        _receive(_Stock(), "1", "10", currency_code="USD")


def test_pieces_are_traced_and_never_taken_in_twice() -> None:
    stock = _Stock(track_lots=True, track_serials=True)
    with pytest.raises(TraceabilityRequired, match="name the lot"):
        _receive(stock, "1", "9", serial_numbers="A")
    _receive(stock, "2", "9", lot_code="B1", serial_numbers="A\nB")
    with pytest.raises(SerialUnavailable, match="already known"):
        _receive(stock, "1", "9", lot_code="B1", serial_numbers="A")
    stock.book(DocumentKind.ISSUE, "1", lot_code="B1", serial_numbers="A")
    states = {x.serial_number: x.status for x in stock.all(Serial)}
    assert states == {"A": "issued", "B": "available"}


def test_a_held_back_lot_and_a_closed_warehouse_receive_nothing() -> None:
    stock = _Stock(track_lots=True)
    _receive(stock, "1", "9", lot_code="B1")
    stock.all(Lot)[0].status = "quarantined"
    with pytest.raises(TraceabilityRequired, match="held back"):
        _receive(stock, "1", "9", lot_code="B1")
    stock.store.allows_receipts = False
    with pytest.raises(InventoryError, match="does not receive"):
        _receive(stock, "1", "9", lot_code="B2")


def test_item_rules() -> None:
    fifo = Item(costing_method=CostingMethod.FIFO, track_lots=False)
    _value_method(SimpleNamespace(new=[fifo]), None, None)  # type: ignore[arg-type]
    assert fifo.track_lots
    fixed = Item(costing_method=CostingMethod.STANDARD_COST, standard_cost=None)
    with pytest.raises(BadRequestError):
        _value_method(SimpleNamespace(new=[fixed]), None, None)  # type: ignore[arg-type]

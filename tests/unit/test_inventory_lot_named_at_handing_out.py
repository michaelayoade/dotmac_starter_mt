"""A hold may leave the lot open; handing out may not. Not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory.contracts import CostingMethod
from dotmac_inventory.posting import _lots_out, _serials_for
from dotmac_inventory.service import TraceabilityRequired


def test_a_lot_item_not_first_in_first_out_needs_its_lot_named() -> None:
    item = SimpleNamespace(
        id=uuid4(),
        name="Cable",
        track_lots=True,
        costing_method=CostingMethod.WEIGHTED_AVERAGE,
    )
    rows = SimpleNamespace(lots={}, lot_balances={})
    with pytest.raises(TraceabilityRequired):
        _lots_out(
            rows,  # type: ignore[arg-type]
            item,  # type: ignore[arg-type]
            SimpleNamespace(id=uuid4()),  # type: ignore[arg-type]
            Decimal(1),
            SimpleNamespace(lot_code=None),
        )


def test_every_piece_needs_its_serial_number() -> None:
    item = SimpleNamespace(name="Router", track_serials=True)
    with pytest.raises(TraceabilityRequired):
        _serials_for(
            item, Decimal(1), SimpleNamespace(serial_numbers=None, serial=None)
        )  # type: ignore[arg-type]

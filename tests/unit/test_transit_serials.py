"""A sent transfer's arrival names the pieces that were sent (D-512)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inventory.transit import _line_of, still_named


def _sent(numbers: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        item=uuid4(),
        lot=None,
        lot_code=None,
        serial=None,
        serial_numbers=numbers,
    )


def test_typed_numbers_go_with_the_arrival() -> None:
    line = _line_of(_sent("A1, A2"), Decimal(2))

    assert line["serial_numbers"] == "A1, A2"


def test_the_rest_names_only_what_is_still_on_the_way() -> None:
    sent = _sent("A1\nA2\nA3")

    assert still_named(sent, ["A2"]) == "A1\nA3"
    assert still_named(sent, ["A1, A2, A3"]) is None

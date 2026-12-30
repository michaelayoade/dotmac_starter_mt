"""What an order still waits for again after a return."""

from __future__ import annotations

from decimal import Decimal

from dotmac_procurement.return_followup import still_waiting


def test_what_has_not_arrived_again_is_waited_for() -> None:
    ten = Decimal(10)

    assert still_waiting(Decimal(3), ten, Decimal(7)) == 3
    assert still_waiting(Decimal(3), ten, Decimal(9)) == 1
    assert still_waiting(Decimal(3), ten, ten) == 0

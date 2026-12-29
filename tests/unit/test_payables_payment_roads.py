"""Recording or cancelling a supplier payment has one road: the command that
asks banking first. Written, not run."""

from __future__ import annotations

import dotmac_payables
import pytest
from dotmac_payables import bills, service


@pytest.mark.parametrize("name", ["record_supplier_payment", "cancel_supplier_payment"])
def test_no_public_call_records_or_cancels_a_payment_past_banking(
    name: str,
) -> None:
    assert not hasattr(dotmac_payables, name)
    assert not hasattr(service, name)
    assert name not in dotmac_payables.__all__


def test_paying_by_hand_is_reached_only_through_its_command() -> None:
    assert not hasattr(dotmac_payables, "pay_recorded")
    assert not hasattr(bills, "pay_recorded")

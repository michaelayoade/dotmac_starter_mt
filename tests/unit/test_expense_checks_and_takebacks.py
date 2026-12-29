"""Checking a receipt and taking back a use of an advance, as record actions."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_expenses import record_buttons
from dotmac_expenses.contracts import (
    InvalidCommand,
    ReceiptOutcome,
    ReceiptVerificationStatus,
)
from dotmac_kernel.testing.stand_ins import stand_in


def test_an_outcome_is_one_of_the_stored_statuses() -> None:
    for outcome in ReceiptOutcome:
        assert ReceiptVerificationStatus(outcome.value)


def test_only_a_use_of_this_advance_is_taken_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        record_buttons, "live_uses", stand_in(record_buttons.live_uses, lambda *a: [])
    )
    with pytest.raises(InvalidCommand):
        record_buttons._take_back_use(
            None,  # type: ignore[arg-type]
            uuid4(),
            reason="wrong claim",
            day=None,
            values={"use": str(uuid4())},
        )


def test_neither_is_offered_on_ones_own_page() -> None:
    offered = {c for codes in record_buttons._OWN_BUTTONS.values() for c in codes}
    assert not offered & {"check_receipt", "take_back_use"}

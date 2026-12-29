"""A refusal of payables is said to the person (D-1356): what was given is a
bad request, the state is a conflict, and the old classes still catch both."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import procurement_link, service
from dotmac_payables.contracts import (
    InvalidAmount,
    InvalidTransition,
    PayableLineInput,
)
from dotmac_payables.service import _required


def test_a_line_without_a_quantity_is_told() -> None:
    line = PayableLineInput(
        description="x",
        quantity=Decimal(0),
        unit_price=Decimal(1),
        posting_account_ref="5000",
    )
    with pytest.raises(BadRequestError, match="quantity must be positive") as caught:
        line.validate()
    assert isinstance(caught.value, InvalidAmount)


def test_a_missing_reason_is_told() -> None:
    with pytest.raises(ConflictError, match="reason is required") as caught:
        _required(" ", "reason", 10)
    assert isinstance(caught.value, InvalidTransition)


def test_a_receipt_that_is_not_accepted_is_told(monkeypatch) -> None:
    monkeypatch.setattr(procurement_link, "receipt_facts", lambda *a, **k: None)
    with pytest.raises(ConflictError, match="receipt is not accepted"):
        procurement_link._billable(None, uuid4(), None, uuid4())


class _Settled:
    """A database that holds a historical receipt's settlement and no position."""

    def __init__(self) -> None:
        self.answers = [uuid4(), None]

    def scalar(self, _: object) -> object:
        return self.answers.pop(0)


def test_history_without_its_deferral_position_is_told(monkeypatch) -> None:
    receipt = type("Receipt", (), {"id": uuid4()})()
    monkeypatch.setattr(
        service,
        "_historical_receipt",
        stand_in(service._historical_receipt, lambda *a: receipt),
    )
    with pytest.raises(ConflictError, match="no admitted deferral") as caught:
        service._require_historical_deferral_proven(
            _Settled(), uuid4(), uuid4(), "1400"
        )
    assert isinstance(caught.value, InvalidTransition)
    assert caught.value.code == "historical_deferral_unproven"
    assert "(" not in str(caught.value)

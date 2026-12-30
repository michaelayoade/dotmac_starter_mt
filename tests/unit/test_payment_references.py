"""A payment reference: what counts as paid, and booking once."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_payments import references
from dotmac_payments.manifest import module


def _waiting(amount: str) -> SimpleNamespace:
    return SimpleNamespace(
        status="waiting",
        amount=Decimal(amount),
        currency_code="NGN",
        not_booked=None,
        paid_on=None,
    )


def test_a_paid_answer_is_kept_with_the_providers_day() -> None:
    row = _waiting("15")
    answer = {"amount": "15.00", "currency": "NGN", "paid_on": "2026-02-03"}
    references.keep_paid(row, answer)
    assert (row.status, row.paid_on, row.not_booked) == (
        "paid",
        date(2026, 2, 3),
        None,
    )


def test_another_amount_or_no_day_is_kept_and_not_booked() -> None:
    for answer in (
        {"amount": "14", "currency": "NGN", "paid_on": "2026-02-03"},
        {"amount": "15", "currency": "USD", "paid_on": "2026-02-03"},
        {"amount": "15", "currency": "NGN"},
    ):
        row = _waiting("15")
        references.keep_paid(row, answer)
        assert row.status == "paid"
        assert row.not_booked


def test_only_the_connectors_paid_in_live_money_counts() -> None:
    assert references.said_paid({"state": "paid", "live": True})
    assert not references.said_paid({"state": "paid", "live": False})
    assert not references.said_paid({"state": "under_way", "live": True})
    assert not references.said_paid({"provider_status": "00", "live": True})


def test_saying_it_was_paid_asks_why() -> None:
    with pytest.raises(BadRequestError):
        references.mark_paid(SimpleNamespace(), str(uuid4()), {"why": "  "})


def test_only_a_waiting_reference_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        references, "_locked", lambda ctx, one: SimpleNamespace(status="paid")
    )
    with pytest.raises(ConflictError):
        references.cancel(SimpleNamespace(db=MagicMock()), str(uuid4()), {})


def test_saying_paid_by_hand_has_a_right_of_its_own() -> None:
    codes = {p.code for p in module.permissions}
    assert "payments.reference.mark_paid" in codes

"""What a payment can be for is said by the modules that settle it."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_kernel.money import Money, currency
from dotmac_money_flows import settle
from dotmac_payments import Purpose, purpose_rule, purposes


def _nothing(*_: object) -> None:
    return None


def test_what_settles_money_must_be_able_to_take_it_back() -> None:
    with pytest.raises(ValueError, match="must take it back"):
        Purpose("NEW_ONE", "New one", settle=_nothing)


def test_the_three_of_money_flows_keep_their_rule_for_a_document() -> None:
    assert {p.code: p.needs_document for p in settle.PURPOSES} == {
        "INVOICE_SETTLEMENT": True,
        "SERVICE_FEE": True,
        "ACCOUNT_CREDIT_DEPOSIT": False,
    }


def test_money_before_an_invoice_is_settled_by_nobody() -> None:
    assert purposes.PURCHASE_FUNDING.settle is None


def test_an_unknown_purpose_has_no_rule(monkeypatch) -> None:
    monkeypatch.setattr(purposes, "contributed", lambda: settle.PURPOSES)
    assert purpose_rule("NOT_ONE") is None


def test_nothing_is_asked_of_a_provider_for_a_purpose_that_is_off(
    monkeypatch,
) -> None:
    from dotmac_payments import provider
    from dotmac_payments.contracts import Conflict

    monkeypatch.setattr(purposes, "contributed", lambda: ())
    with pytest.raises(Conflict, match="nobody takes this kind of payment"):
        provider.open_provider_ask(
            None,  # type: ignore[arg-type]
            scope=None,  # type: ignore[arg-type]
            reference="abc123",
            payer_reference="account:1",
            target_reference="invoice:1",
            pays_document=True,
            provider="PAYSTACK",
            channel="ONLINE",
            amount=Money.of(Decimal("1.00"), currency("NGN")),
        )

"""Paying by hand is an action on the claim or the advance."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_expenses import record_buttons
from dotmac_expenses.contracts import InvalidCommand
from dotmac_expenses.web import router
from dotmac_kernel.testing.stand_ins import stand_in


def test_the_work_page_is_gone() -> None:
    assert not [r for r in router.routes if "/pay" in r.path and "/mine" not in r.path]  # type: ignore[attr-defined]


def test_every_money_action_is_previewed() -> None:
    assert {"pay", "pay_out", "repaid"} <= set(record_buttons._MONEY)


def test_only_an_offered_account_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        record_buttons,
        "cash_accounts",
        stand_in(record_buttons.cash_accounts, lambda *a: []),
    )
    with pytest.raises(InvalidCommand):
        record_buttons._account(None, uuid4(), uuid4())  # type: ignore[arg-type]


def test_none_of_them_is_offered_on_ones_own_page() -> None:
    offered = {c for codes in record_buttons._OWN_BUTTONS.values() for c in codes}
    assert not offered & {"pay", "pay_out", "repaid"}

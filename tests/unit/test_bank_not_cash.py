"""A bank account whose ledger account doesn't count as cash is named."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import booking


class _Ledger:
    def cash_accounts(self, db: Any, *, tenant_id: Any, refs: Any) -> Any:
        return {ref for ref in refs if ref == "cash"}


@pytest.fixture(autouse=True)
def _own() -> Any:
    held, ledger = list(booking._bank_accounts), booking._ledger
    yield
    booking._bank_accounts[:] = held
    booking.bind_ledger(ledger)


def _declare() -> None:
    booking.declare_bank_ledger_accounts(
        "banking.account.read",
        lambda db, tenant: {"Main": "cash", "Till": "other", "New": ""},
    )


def test_only_the_accounts_not_marked_are_named() -> None:
    _declare()
    booking.bind_ledger(_Ledger())  # type: ignore[arg-type]
    assert booking.banks_not_cash(None, uuid4())[1] == ("Till",)  # type: ignore[arg-type]


def test_a_ledger_that_cannot_answer_counts_none_as_cash() -> None:
    _declare()
    booking.bind_ledger(None)
    assert booking.banks_not_cash(None, uuid4())[1] == ("Main", "Till")  # type: ignore[arg-type]

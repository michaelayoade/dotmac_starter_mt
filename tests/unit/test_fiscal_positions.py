"""A fiscal position exchanges a tax or an account; nothing else changes."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_tax.positions import FISCAL_POSITIONS


def test_without_a_position_nothing_changes() -> None:
    code, account = uuid4(), uuid4()
    target = FISCAL_POSITIONS.target
    assert target.tax_code(None, uuid4(), None, code) == code
    assert target.account(None, uuid4(), None, account) == account


def test_a_ticked_exchange_means_no_tax(monkeypatch) -> None:
    target = FISCAL_POSITIONS.target
    monkeypatch.setattr(
        target,
        "_map",
        lambda *a: SimpleNamespace(to_code_id=None, to_account_id=None, no_tax=True),
    )
    code, account = uuid4(), uuid4()
    assert target.tax_code(None, uuid4(), uuid4(), code) is None
    # an account is never dropped
    assert target.account(None, uuid4(), uuid4(), account) == account

"""Money is paid from an account picked from the list, and no other."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_expenses import choices, money, record_buttons
from dotmac_expenses.contracts import InvalidCommand
from dotmac_kernel.suggestions import Suggestion
from dotmac_kernel.testing.stand_ins import stand_in


def test_no_ledger_offers_no_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(money, "accounts_dataset", lambda: None)
    assert choices.cash_accounts(SimpleNamespace(), uuid.uuid4()) == []  # type: ignore[arg-type]


@pytest.mark.parametrize("said", ["", str(uuid.uuid4()), "1000 Bank"])
def test_an_account_not_offered_is_refused(
    monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    offered = str(uuid.uuid4())
    monkeypatch.setattr(
        record_buttons,
        "cash_accounts",
        stand_in(
            record_buttons.cash_accounts, lambda *_: [Suggestion(offered, "1000 Bank")]
        ),
    )
    ctx = SimpleNamespace()
    with pytest.raises(InvalidCommand, match="from the list"):
        record_buttons._account(ctx, uuid.uuid4(), said)  # type: ignore[arg-type]
    picked = record_buttons._account(ctx, uuid.uuid4(), offered)  # type: ignore[arg-type]
    assert picked == uuid.UUID(offered)

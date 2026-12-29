"""A closed customer's debt keeps a person from retiring."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_customers import standing


@pytest.mark.parametrize("money", [True, False])
def test_only_money_counts_and_no_level_is_asked(
    monkeypatch: pytest.MonkeyPatch, money: bool
) -> None:
    account = uuid4()
    source = SimpleNamespace(
        label="Unpaid invoices",
        money=money,
        level=None,
        open_in=lambda _db, _tenant, one: [("Unpaid", "billing_account", str(one))],
    )
    monkeypatch.setattr(standing, "_sources", lambda: [("made_up", source)])
    db = SimpleNamespace(scalars=lambda _query: SimpleNamespace(all=lambda: [account]))
    found = standing.money_of_party(db, uuid4(), uuid4())  # type: ignore[arg-type]
    assert found == (["Unpaid invoices (1)"] if money else [])

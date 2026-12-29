"""Where Banking isn't composed, recording a payment says where statements are
loaded; nothing else changes. Not run: testing is off."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_billing import money_buttons, payment_banks

CTX = SimpleNamespace(db=None, tenant_id=uuid.uuid4())


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("the finance system", "Bank statements are loaded in the finance system"),
        ("", "No bank statements are loaded here"),
    ],
)
def test_without_banking_the_choice_says_where(monkeypatch, typed, said) -> None:
    monkeypatch.setattr(payment_banks, "_partner", lambda: None)
    monkeypatch.setattr(payment_banks, "resolve", lambda *a, **k: typed)

    assert money_buttons._received_into(CTX) == [
        (payment_banks.NOT_KNOWN, f"Not known here. {said}")
    ]
    # and a transfer is still recorded with no bank named
    assert payment_banks.said_bank(None, CTX.tenant_id, "NGN", "") == ""


def test_with_banking_nothing_changes(monkeypatch) -> None:
    keeps = SimpleNamespace(offered=lambda *a: (("main", "Main", "NGN"),))
    monkeypatch.setattr(payment_banks, "_partner", lambda: keeps)

    assert money_buttons._received_into(CTX) == [
        ("main", "Main"),
        (payment_banks.NOT_KNOWN, "Not known yet"),
    ]

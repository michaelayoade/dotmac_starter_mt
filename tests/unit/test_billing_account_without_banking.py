"""An invoice can't name a chosen account where no module offers accounts: the
refusal says where to say it instead. Written, not run."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_billing import documents, invoice_draft


def test_a_chosen_account_without_banking_points_to_set_bank_details(
    monkeypatch,
) -> None:
    monkeypatch.setattr(documents, "active_contributions", lambda point: ())
    choice = SimpleNamespace(account_code="main")
    db = SimpleNamespace(scalar=lambda statement: choice)
    with pytest.raises(documents.DocumentsRefused) as refused:
        documents.paid_by(db, uuid.uuid4(), "NGN", prepaid=False)
    assert refused.value.code == "payment_account_without_banking"
    assert "Set bank details" in refused.value.said
    said = invoice_draft._SAID[f"billing.{refused.value.code}"]
    assert "Set bank details" in said.default

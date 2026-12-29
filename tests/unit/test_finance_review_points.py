"""The architect's points on the finance commits."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import month_signing
from dotmac_accounting.manifest import module as accounting
from dotmac_banking import ledger_accounts
from dotmac_banking.manifest import module as banking
from dotmac_kernel.exceptions import ConflictError
from dotmac_payments import references
from dotmac_payments.models import PaymentReference
from dotmac_tax.positions import FISCAL_POSITIONS, FiscalPositionMap


def test_accounting_says_which_accounts_a_line_may_not_be_booked_to() -> None:
    point = ledger_accounts.ACCOUNT_REFUSALS
    assert point in {p.name for p in banking.extension_points}
    assert point in {c.point for c in accounting.contributions}


def test_an_account_a_module_keeps_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    partner = SimpleNamespace(target=lambda db, tenant, accounts, why: "kept")
    monkeypatch.setattr(ledger_accounts, "active_contributions", lambda _: [partner])
    assert ledger_accounts.refusal(None, uuid4(), uuid4(), "") == "kept"  # type: ignore[arg-type]


def test_a_signature_counts_until_something_is_posted_after_it() -> None:
    now = datetime.now(UTC)
    row = SimpleNamespace(signed_at=now, files=[{"name": "a.pdf"}])
    assert month_signing._words(row, None) == "Signed: a.pdf"
    assert "no longer counts" in month_signing._words(row, now + timedelta(1))
    assert month_signing._words(row, now - timedelta(1)) == "Signed: a.pdf"


@pytest.mark.parametrize("active", [False, None])
def test_a_position_not_in_use_is_refused(active: bool | None) -> None:
    db = SimpleNamespace(scalar=lambda query: active)
    with pytest.raises(ConflictError):
        FISCAL_POSITIONS.target.tax_code(db, uuid4(), uuid4(), uuid4())  # type: ignore[attr-defined]


def test_no_tax_is_a_tick_of_its_own() -> None:
    assert "no_tax" in FiscalPositionMap.__table__.c


def test_a_reference_got_outside_waits_for_a_person() -> None:
    row = SimpleNamespace(
        amount=Decimal("5"), currency_code="XXX", detail={"got_outside": "yes"}
    )
    answer = {"amount": "5", "currency": "XXX", "paid_on": "2027-01-02"}
    references.keep_paid(row, answer)
    assert row.status == "paid" and row.paid_on == date(2027, 1, 2)
    assert "press It was paid" in row.not_booked


def test_one_number_is_held_once() -> None:
    names = {index.name for index in PaymentReference.__table__.indexes}
    assert "uq_payment_references_number" in names

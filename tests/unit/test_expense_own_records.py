"""What a person gives on their own claims and advances, and what stays staff's."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_expenses import money, paid_notices, receipt_access, record_buttons, service
from dotmac_expenses.contracts import (
    InvalidCommand,
    InvalidLifecycle,
    NotFound,
    NotPermitted,
)
from dotmac_expenses.models import CashAdvance, ExpenseClaim, ExpenseClaimLine
from dotmac_expenses.refusals import refusals
from dotmac_kernel.datasets import OWN
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.testing.stand_ins import stand_in


def _shown(model: type) -> object:
    return next(s for s in model.__kind__.shown if s.audience == OWN)


def test_a_person_gives_no_amount_on_the_claim_and_no_owner_anywhere() -> None:
    claim, line = _shown(ExpenseClaim), _shown(ExpenseClaimLine)
    assert claim.creates == ("purpose", "currency_code")
    assert "approved_amount" not in line.creates
    assert "claimant_party_id" not in claim.creates + claim.fields


def test_a_person_hands_in_an_advance_and_corrects_its_amount_no_more() -> None:
    assert _shown(CashAdvance).actions == ("submit", "change_amount")
    assert record_buttons._OWN_BUTTONS[CashAdvance] == ("submit", "change_amount")


def test_a_person_settles_their_own_claim_from_their_own_advance() -> None:
    assert "use_advance" in _shown(ExpenseClaim).actions
    assert "use_advance" in record_buttons._OWN_BUTTONS[ExpenseClaim]


def test_a_refusal_reaches_the_page_in_words() -> None:
    with pytest.raises(ConflictError, match="say why"), refusals():
        raise InvalidCommand("say why")
    with pytest.raises(NotFoundError), refusals():
        raise NotFound("gone")


def test_the_total_is_what_the_lines_say() -> None:
    claim = SimpleNamespace(
        lines=[SimpleNamespace(claimed_amount=Decimal("2.50"))],
        total_approved_amount=Decimal(1),
        evaluation_batch_id=uuid4(),
    )
    service._lines_changed(claim)  # type: ignore[arg-type]
    assert claim.total_claimed_amount == Decimal("2.50")
    assert claim.total_approved_amount is None


def test_the_paid_message_names_no_amount() -> None:
    assert set(paid_notices.PAID.variables) == {"what", "number"}


@pytest.mark.parametrize("part", ["payee_bank", "payee_number"])
def test_an_empty_part_of_the_account_is_refused(part: str) -> None:
    with pytest.raises(InvalidCommand):
        money.set_payee_part(None, uuid4(), part, "  ")  # type: ignore[arg-type]


def test_a_claim_may_be_made_with_the_id_the_form_chose() -> None:
    chosen = uuid4()
    command = service.CreateClaim(
        reference=None,
        claimant_party_id=uuid4(),
        purpose="made up",
        claim_date=date(2030, 1, 1),
        currency_code="NGN",
        lines=(),
        claim_id=chosen,
    )
    assert command.claim_id == chosen


def test_a_persons_file_on_a_line_is_their_receipt() -> None:
    line = _shown(ExpenseClaimLine)
    assert line.attaches


def test_the_one_who_may_read_claims_may_open_a_receipt() -> None:
    """Planted: a receipt nobody but its owner could open."""
    db = SimpleNamespace(scalar=lambda *a, **k: uuid4())
    said = receipt_access.RECEIPTS_OF_LINES
    # the page's code, which the files hang under: under the second name the
    # guard is never asked
    assert said.record_type == "expenses.claim_line"
    assert said.may_see(
        db,
        scope=SimpleNamespace(tenant_id=uuid4()),
        person_id=uuid4(),
        holds=lambda code: code == "expenses.claims.read",
        record_id=uuid4(),
    )


def test_a_receipt_of_no_line_is_nobodys() -> None:
    db = SimpleNamespace(scalar=lambda *a, **k: None)
    assert not receipt_access.RECEIPTS_OF_LINES.may_see(
        db,
        scope=SimpleNamespace(tenant_id=uuid4()),
        person_id=uuid4(),
        holds=lambda code: True,
        record_id=uuid4(),
    )


def _on_own_page(
    monkeypatch: pytest.MonkeyPatch, *, status: str = "draft", own: bool = True
) -> tuple[SimpleNamespace, SimpleNamespace]:
    actor = uuid4()
    row = SimpleNamespace(
        person_party_id=actor if own else uuid4(),
        # who asked for another's may change it at the staff, not here
        requested_by_id=actor,
        status=status,
        kind="advance",
        currency_code="NGN",
        amount=Decimal("500.00"),
        approved_amount=None,
        lowered_reason=None,
    )
    monkeypatch.setattr(money, "_person", lambda _: actor)
    monkeypatch.setattr(money, "_advance", stand_in(money._advance, lambda *_: row))
    db = SimpleNamespace(flush=lambda: None)
    return SimpleNamespace(db=db, audience=OWN, actor_id=str(actor)), row


def _change(ctx: SimpleNamespace) -> None:
    record_buttons._change_advance_amount(
        ctx,  # type: ignore[arg-type]
        uuid4(),
        values={"new_amount": "700.00"},
    )


def test_one_changes_the_amount_of_ones_own_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, row = _on_own_page(monkeypatch)
    _change(ctx)
    assert row.amount == Decimal("700.00")


def test_somebody_elses_advance_is_refused_on_ones_own_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, row = _on_own_page(monkeypatch, own=False)
    with pytest.raises(NotPermitted):
        _change(ctx)
    assert row.amount == Decimal("500.00")


@pytest.mark.parametrize("status", ["submitted", "approved", "paid_out", "settled"])
def test_what_left_draft_is_not_changed(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    ctx, row = _on_own_page(monkeypatch, status=status)
    with pytest.raises(InvalidLifecycle):
        _change(ctx)
    assert row.amount == Decimal("500.00")

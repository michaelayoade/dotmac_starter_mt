"""Receipts of a claim another application sent: said when they were not sent
(D-1876), and one receipt for a claim typed here and the same one sent
(D-1877, D-1900). Not run.

SQLite, so no lock between two at once. The files are Files' own rows, with the
checksum each case chooses, and a receipt holds its file by a real link. Stood in:
moving a file from the received claim to its line, and which received claims
hold a content.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_approvals import DecisionAction
from dotmac_expenses import (
    ClaimStatus,
    claim_received,
    inbox,
    money,
    service,
)
from dotmac_expenses.claim_records import (
    ClaimAnswerShare,
    ClaimReceived,
    ClaimSent,
    ReceivedState,
)
from dotmac_expenses.contracts import Conflict, InvalidLifecycle
from dotmac_expenses.models import (
    ClaimLiability,
    ClaimLiabilitySettlement,
    ClaimSettlementReversal,
    CompanyCard,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseReceipt,
)
from dotmac_files import PreparedFile, stage_file
from dotmac_files.models import TenantFileLink, TenantStoredFile
from dotmac_kernel.audit_record import job_run
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_expense_claim_received_flow import (
    _category,
    _line,
    _match,
    _take,
    _world,
)
from tests.unit.test_expenses_approvals import (
    ADA,
    BOLA,
    FIONA,
    NOW,
    SCOPE,
    TENANT,
    Organisation,
    _claim,
    _shown,
    _submit,
    _vote,
    db,
    org,
)

__all__ = ["_world", "db", "org"]

#: The case's own database, for `_file`.
HERE: list[Session] = []
SAME = "a" * 64
JOB = "expenses.claims_received"


@pytest.fixture(autouse=True)
def _files(monkeypatch: pytest.MonkeyPatch, db: Session) -> Any:
    HERE[:] = [db]
    TenantFileLink.__table__.create(db.get_bind(), checkfirst=True)

    def holding(db, *, tenant_id, record_type, checksum_sha256) -> set[uuid.UUID]:
        """As Files answers: a receipt stays on the received claim until it is
        moved to a line."""
        assert record_type == claim_received.RECEIVED_TYPE
        moved = set(db.scalars(select(ExpenseReceipt.file_id)))
        return {
            row.id
            for row in db.scalars(select(ClaimReceived))
            for taken in row.files_taken.values()
            if taken
            and uuid.UUID(taken) not in moved
            and db.get(TenantStoredFile, uuid.UUID(taken)).checksum_sha256
            == checksum_sha256
        }

    road = SimpleNamespace(move=lambda *a: None, staff_take=None)
    monkeypatch.setattr(service, "records_with_content", holding)
    monkeypatch.setattr(claim_received, "record_files_road", lambda: road)
    monkeypatch.setattr(service, "holders", lambda *a: ())


def _file(content: str = SAME) -> uuid.UUID:
    file_id = uuid.uuid4()
    return stage_file(
        HERE[0],
        prepared=PreparedFile(
            id=file_id,
            scope=SCOPE,
            provider_code="memory",
            storage_key=f"tenants/{TENANT}/files/{file_id}",
            original_filename="receipt.pdf",
            size_bytes=7,
            declared_media_type="application/pdf",
            detected_media_type="application/pdf",
            checksum_sha256=f"sha256:{content}",
            uploaded_by=ADA,
        ),
    ).id


def _needing(db: Session, what: str | None) -> ExpenseCategory:
    """``what`` is what happens without a needed receipt; None: none needed."""
    category = _category(db)
    if what is not None:
        category.requires_receipt, category.missing_receipt = True, what
        db.flush()
    return category


def _sent(db: Session, category: ExpenseCategory, *names: str, **said: Any) -> Any:
    """A received claim of one line per name, its category matched."""
    lines = [_line(files=[name]) for name in names]
    said.setdefault("files", [{"id": name} for name in names])
    row = _take(db, lines=lines, **said)
    _match(db, category)
    return row


def _hand_in(db: Session, row: Any) -> bool:
    with job_run(JOB):
        return claim_received.hand_in(db, TENANT, row.id, NOW)


def _claim_of(db: Session, row: Any) -> ExpenseClaim:
    claim = db.get(ExpenseClaim, row.claim_id)
    assert claim is not None
    return claim


def _receipts(db: Session, claim: ExpenseClaim) -> list[uuid.UUID]:
    return [x.file_id for line in claim.lines for x in line.receipts]


def _typed(db: Session, file_id: uuid.UUID) -> ExpenseClaim:
    """A claim typed here by the same person, with this receipt."""
    claim = _claim(db)
    service.add_line_receipt(
        db,
        scope=SCOPE,
        line_id=claim.lines[0].id,
        file_id=file_id,
        actor_party_id=ADA,
        recorded_at=NOW,
    )
    return claim


# ----------------------------------------------------------------- D-2468


def test_the_receipt_of_a_received_claim_is_the_file_and_holds_it(
    db: Session,
) -> None:
    row = _sent(db, _needing(db, "refuse"), "f1")
    file_id = _file()
    row.files_taken = {"f1": str(file_id)}
    assert _hand_in(db, row), row.waits
    (line,) = _claim_of(db, row).lines
    (kept,) = line.receipts
    assert (kept.file_id, kept.original_filename, kept.media_type) == (
        file_id,
        "receipt.pdf",
        "application/pdf",
    )
    assert (kept.size_bytes, kept.sha256) == (7, SAME)
    held = db.scalars(select(TenantFileLink)).one()
    assert (held.file_id, held.record_type, held.record_id) == (
        file_id,
        claim_received.LINE_TYPE,
        line.id,
    )
    # the job again: once
    assert not _hand_in(db, row)
    assert _receipts(db, _claim_of(db, row)) == [file_id]


# ----------------------------------------------------------------- D-1876


def test_not_sent_and_needed_it_waits_and_says_so(db: Session) -> None:
    row = _sent(db, _needing(db, "refuse"), "f1", files=[])
    assert row.file_note.startswith(claim_received.NOT_SENT)
    assert "line 1" in row.file_note
    assert not _hand_in(db, row)
    assert row.waits == claim_received.NEEDS_SENT
    assert row.claim_id is None


@pytest.mark.parametrize("what", ["warn", None])
def test_not_sent_where_the_setting_lets_it_pass_the_approver_is_told(
    db: Session, what: str | None
) -> None:
    row = _sent(db, _needing(db, what), "f1", files=[])
    assert _hand_in(db, row), row.waits
    claim = _claim_of(db, row)
    assert claim.status == ClaimStatus.SUBMITTED and not _receipts(db, claim)
    shown = dict(inbox._claim_shown(db, TENANT, str(claim.id)))
    assert shown["Receipts"] == row.file_note


def test_nothing_missing_nothing_said(db: Session) -> None:
    row = _sent(db, _needing(db, None), "f1")
    assert not row.file_note and row.waits == claim_received.NO_FILES


def test_sent_later_while_it_waits_it_goes_on_with_them(db: Session) -> None:
    category = _needing(db, "refuse")
    row = _sent(db, category, "f1", files=[])
    assert not _hand_in(db, row)
    file_id = _file()
    _sent(db, category, "f1")
    row.files_taken = {"f1": str(file_id)}
    assert not row.file_note
    assert _hand_in(db, row), row.waits
    assert _receipts(db, _claim_of(db, row)) == [file_id]


def test_sent_later_the_approver_votes_on_what_is_there(
    db: Session, org: Organisation
) -> None:
    category = _needing(db, "warn")
    row = _sent(db, category, "f1", files=[])
    assert _hand_in(db, row), row.waits
    claim = _claim_of(db, row)
    old_run, old_shown = claim.approval_run_id, _shown(db, claim)
    file_id = _file()
    _sent(db, category, "f1")
    row.files_taken = {"f1": str(file_id)}
    assert _hand_in(db, row), row.waits
    assert claim.status == ClaimStatus.SUBMITTED
    assert claim.approval_run_id != old_run
    assert _receipts(db, claim) == [file_id]
    # a vote on what was shown before counts for nothing
    with pytest.raises(InvalidLifecycle):
        _vote(db, org, claim, FIONA, shown=old_shown)
    # the job again: once
    new_run = claim.approval_run_id
    assert not _hand_in(db, row)
    assert claim.approval_run_id == new_run and _receipts(db, claim) == [file_id]


def test_sent_later_and_used_already_it_is_not_approved(
    db: Session, org: Organisation
) -> None:
    category = _needing(db, "warn")
    row = _sent(db, category, "f1", files=[])
    assert _hand_in(db, row), row.waits
    claim = _claim_of(db, row)
    _typed(db, _file())
    _sent(db, category, "f1")
    row.files_taken = {"f1": str(_file())}
    run = claim.approval_run_id
    assert not _hand_in(db, row)
    assert claim.approval_run_id == run and not _receipts(db, claim)
    assert row.note.startswith(claim_received.USED_TWICE)
    with pytest.raises(InvalidLifecycle, match=claim_received.USED_TWICE):
        _vote(db, org, claim, FIONA)


def test_sent_after_the_approval_nothing_on_it_changes(
    db: Session, org: Organisation
) -> None:
    category = _needing(db, "warn")
    row = _sent(db, category, "f1", files=[])
    assert _hand_in(db, row), row.waits
    claim = _claim_of(db, row)
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED
    _sent(db, category, "f1")
    row.files_taken = {"f1": str(_file())}
    assert not _hand_in(db, row)
    assert claim.status == ClaimStatus.APPROVED and not _receipts(db, claim)
    assert row.note == claim_received.TOO_LATE


# ----------------------------------------------------------------- D-1877


def test_typed_first_then_sent_waits_and_names_their_own_claim(
    db: Session,
) -> None:
    typed = _typed(db, _file())
    row = _sent(db, _needing(db, None), "f1")
    row.files_taken = {"f1": str(_file())}
    assert not _hand_in(db, row)
    assert "already used on another claim" in row.waits
    assert typed.reference in row.waits
    assert row.claim_id is None


def test_sent_first_then_typed_is_refused(db: Session) -> None:
    row = _sent(db, _needing(db, None), "f1")
    row.files_taken = {"f1": str(_file())}
    assert _hand_in(db, row), row.waits
    with pytest.raises(Conflict, match=_claim_of(db, row).reference):
        _typed(db, _file())


def test_another_persons_claim_is_not_named(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "person_now", lambda *a: None)
    row = _sent(db, _needing(db, None), "f1")
    row.files_taken = {"f1": str(_file())}
    assert _hand_in(db, row), row.waits
    _claim_of(db, row).claimant_party_id = uuid.uuid4()
    db.flush()
    with pytest.raises(Conflict) as refused:
        _typed(db, _file())
    assert str(refused.value) == "this receipt is already used on another claim"


def test_one_receipt_for_two_lines_of_one_sent_claim_passes(db: Session) -> None:
    row = _sent(db, _needing(db, None), "f1", "f2")
    row.files_taken = {"f1": str(_file()), "f2": str(_file())}
    assert _hand_in(db, row), row.waits
    assert len(_receipts(db, _claim_of(db, row))) == 2


def test_the_typed_one_rejected_the_sent_one_passes(db: Session) -> None:
    typed = _typed(db, _file())
    typed.status = ClaimStatus.REJECTED
    db.flush()
    row = _sent(db, _needing(db, None), "f1")
    row.files_taken = {"f1": str(_file())}
    assert _hand_in(db, row), row.waits


def test_two_typed_claims_without_cards_are_as_before(db: Session) -> None:
    _typed(db, _file())
    _typed(db, _file())
    assert len(db.scalars(select(ExpenseReceipt)).all()) == 2


def test_two_at_once_wait_on_the_content_before_they_look(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PostgreSQL: the lock on company and content is taken before the look."""
    seen: list[str] = []
    fake = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=lambda statement: seen.append(str(statement)),
    )
    monkeypatch.setattr(service, "receipt_used_on", lambda *a, **k: seen.append("look"))
    line = SimpleNamespace(id=uuid.uuid4(), claim_id=uuid.uuid4())
    service._receipt_not_used(fake, TENANT, line, SAME)
    assert "pg_advisory_xact_lock" in seen[0] and seen[1] == "look"


# ----------------------------------------------------------------- D-1884


def _approved_without(db: Session, org: Organisation) -> tuple[Any, ExpenseCategory]:
    """Approved before its receipt was sent."""
    category = _needing(db, "warn")
    row = _sent(db, category, "f1", files=[])
    assert _hand_in(db, row), row.waits
    _vote(db, org, _claim_of(db, row), FIONA)
    return row, category


def test_a_receipt_after_the_approval_cannot_be_claimed_again(
    db: Session, org: Organisation
) -> None:
    row, category = _approved_without(db, org)
    _sent(db, category, "f1")
    row.files_taken = {"f1": str(_file())}
    db.flush()
    assert not _hand_in(db, row) and row.note == claim_received.TOO_LATE
    with pytest.raises(Conflict, match=_claim_of(db, row).reference):
        _typed(db, _file())
    # another receipt is another receipt
    _typed(db, _file("b" * 64))


def test_and_not_after_its_claim_was_rejected(db: Session, org: Organisation) -> None:
    row, _ = _approved_without(db, org)
    row.files_taken = {"f1": str(_file())}
    _claim_of(db, row).status = ClaimStatus.REJECTED
    db.flush()
    _typed(db, _file())


# ----------------------------------------------------------- D-1889, D-1890


def test_the_approver_is_told_of_a_receipt_on_its_way_refused_or_being_added(
    db: Session,
) -> None:
    category = _needing(db, "warn")
    row = _sent(db, category, "f1", files=[])
    assert _hand_in(db, row), row.waits
    claim = _claim_of(db, row)

    def said() -> str:
        return claim_received.not_sent_of(db, TENANT, claim.id)

    assert said().startswith(claim_received.NOT_SENT)
    _sent(db, category, "f1")
    assert said().startswith(claim_received.ON_ITS_WAY) and "line 1" in said()
    row.files_taken = {"f1": ""}
    assert said().startswith(claim_received.REFUSED_HERE)
    row.files_taken = {"f1": str(_file())}
    assert said().startswith(claim_received.BEING_ADDED)
    assert _hand_in(db, row), row.waits
    assert said() == ""


def test_a_taken_receipt_is_not_called_missing(db: Session) -> None:
    category = _needing(db, "warn")
    row = _sent(db, category, "f1")
    row.files_taken = {"f1": str(_file())}
    assert _hand_in(db, row), row.waits
    _sent(db, category, "f1", files=[])
    assert not row.file_note
    assert claim_received.not_sent_of(db, TENANT, row.claim_id) == ""


def test_what_the_note_said_before_is_kept(db: Session, org: Organisation) -> None:
    row, category = _approved_without(db, org)
    row.note = "They approved it anew with other lines: compare."
    _sent(db, category, "f1")
    row.files_taken = {"f1": str(_file())}
    for _ in range(2):
        _hand_in(db, row)
    assert row.note == (
        "They approved it anew with other lines: compare. " + claim_received.TOO_LATE
    )


# ------------------------------------------------------------------ D-1897


def _said(db: Session, standing: ReceivedState) -> Any:
    """A received claim with its receipt and no claim of ours."""
    row = _sent(db, _needing(db, None), "f1")
    row.files_taken = {"f1": str(_file())}
    row.standing = standing
    db.flush()
    return row


def test_a_receipt_paid_before_a_restore_cannot_be_claimed_again(
    db: Session,
) -> None:
    row = _said(db, ReceivedState.PAID_BEFORE)
    with pytest.raises(Conflict, match=row.number):
        _typed(db, _file())


def test_a_refused_received_claim_holds_no_receipt(db: Session) -> None:
    _said(db, ReceivedState.REFUSED)
    _typed(db, _file())


# ------------------------------------------------------------------ D-1900

NOT_HERE = "take back this one's approval, or that one's"
REJECT = "reject this one, or that one"


def _card(db: Session) -> None:
    db.add(
        CompanyCard(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            name="Card",
            card_kind="pay_later",
            issuer="Bank",
            last_four="0001",
            currency_code="NGN",
            starts_on=date(2026, 1, 1),
        )
    )
    db.flush()


def _was_paid(db: Session, row: Any) -> None:
    row.held = True
    db.flush()
    ctx = SimpleNamespace(
        db=db, tenant_id=TENANT, now=NOW, actor=SimpleNamespace(id=FIONA)
    )
    claim_received.was_paid(
        ctx, row.id, {"paid_amount": "100", "paid_day": NOW.date().isoformat()}
    )


def _waiting(db: Session) -> Any:
    """A received claim with its receipt, still waiting."""
    row = _sent(db, _needing(db, None), "f1")
    row.files_taken = {"f1": str(_file())}
    db.flush()
    return row


def _approved_typed(db: Session, org: Organisation) -> ExpenseClaim:
    claim = _typed(db, _file())
    _submit(db, org, claim)
    _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.APPROVED
    return claim


def _liability(db: Session, claim: ExpenseClaim) -> ClaimLiability:
    owed = ClaimLiability(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        claim_id=claim.id,
        claimant_party_id=ADA,
        currency_code="NGN",
        amount=Decimal(100),
        amount_settled=Decimal(0),
        status="open",
        paid_by="person",
    )
    db.add(owed)
    db.flush()
    return owed


def _money_out(
    db: Session, monkeypatch: pytest.MonkeyPatch, claim: ExpenseClaim
) -> list[str]:
    """What the bank file, the hand payment and the advance each say: the
    refusal, or "" where the question is passed."""
    # importing the bank part sets who keeps "paid once": put back afterwards
    monkeypatch.setattr(money, "_paid_once", money._paid_once)
    from dotmac_expenses import bank_pay

    owed = _liability(db, claim)
    monkeypatch.setattr(bank_pay, "_ready", lambda *a, **k: "ready")
    monkeypatch.setattr(money, "_allowed", lambda *a: FIONA)
    monkeypatch.setattr(money, "_person", lambda *a: ADA)
    monkeypatch.setattr(money, "_advance", lambda *a: SimpleNamespace())

    class _Passed(Exception):
        pass

    def passed(*a: Any, **k: Any) -> None:
        raise _Passed

    # the first thing each road asks after the refusals
    monkeypatch.setattr(money, "_money_account", passed)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, now=NOW, actor_id=str(ADA))
    ready = bank_pay._read_claim(db, TENANT, owed.id)
    said = ["" if ready == "ready" else ready.reason]
    for road in (
        lambda: money.pay_claim_by_hand(
            ctx, claim.id, from_account_id=uuid.uuid4(), day=NOW.date(), reference="r"
        ),
        lambda: money.use_advance(ctx, uuid.uuid4(), claim.id),
    ):
        try:
            road()
        except InvalidLifecycle as refused:
            said.append(str(refused))
        except (_Passed, AttributeError):  # the stand-in advance has nothing
            said.append("")
    db.delete(owed)
    db.flush()
    return said


@pytest.mark.parametrize("cards", [False, True])
def test_typed_first_then_it_was_paid_is_not_approved_and_is_rejected(
    db: Session, org: Organisation, cards: bool
) -> None:
    if cards:
        _card(db)
    typed = _typed(db, _file())
    _submit(db, org, typed)
    row = _waiting(db)
    _was_paid(db, row)
    assert row.note == f"{claim_received.USED_TWICE}: compare."
    with pytest.raises(InvalidLifecycle, match=REJECT) as refused:
        _vote(db, org, typed, BOLA)
    # nobody's claim is named
    assert row.number not in str(refused.value)
    _vote(db, org, typed, BOLA, DecisionAction.REJECT, reason="paid already")
    assert typed.status == ClaimStatus.REJECTED


@pytest.mark.parametrize("answer", [None, "refused", "part_paid", "paid"])
def test_it_was_paid_says_that_the_typed_one_is_with_the_other_application(
    db: Session, org: Organisation, answer: str | None
) -> None:
    typed = _approved_typed(db, org)
    ClaimSent.__table__.create(db.get_bind(), checkfirst=True)
    db.add(
        ClaimSent(
            id=typed.id,
            tenant_id=TENANT,
            application="Finance",
            number="C-1",
            only_there=False,
            answer=answer,
        )
    )
    row = _waiting(db)
    _was_paid(db, row)
    said = f"{claim_received.USED_TWICE}: compare."
    if answer is None:
        said += " It is with Finance: ask them to refuse it."
    elif answer == "part_paid":
        said += (
            " Finance paid part of it too: ask them to stop the rest, "
            "and for the money back."
        )
    elif answer == "paid":
        said += " It was paid by Finance too: ask for the money back."
    assert row.note == said


def test_typed_and_approved_then_it_was_paid_no_money_goes_out(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = _approved_typed(db, org)
    assert claim_received.why_receipt_twice(db, TENANT, typed.id) == ""
    row = _waiting(db)
    _was_paid(db, row)  # a fact: always taken
    assert row.standing == ReceivedState.PAID_BEFORE
    assert claim_received.USED_TWICE in row.note
    said = _money_out(db, monkeypatch, typed)
    assert len(said) == 3 and all(NOT_HERE in x for x in said), said


def _late(db: Session, category: ExpenseCategory, row: Any) -> None:
    _sent(db, category, "f1")
    row.files_taken = {"f1": str(_file())}
    db.flush()
    _hand_in(db, row)


def test_a_late_receipt_then_the_typed_one_is_not_approved(
    db: Session, org: Organisation
) -> None:
    row, category = _approved_without(db, org)
    typed = _typed(db, _file())
    _submit(db, org, typed)
    _late(db, category, row)
    with pytest.raises(InvalidLifecycle, match=REJECT):
        _vote(db, org, typed, BOLA)
    _vote(db, org, typed, BOLA, DecisionAction.REJECT, reason="twice")
    assert typed.status == ClaimStatus.REJECTED


def test_a_late_receipt_holds_both_until_one_approval_is_taken_back(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, category = _approved_without(db, org)
    typed = _approved_typed(db, org)
    _late(db, category, row)
    theirs = _claim_of(db, row)
    for claim in (typed, theirs):
        assert all(NOT_HERE in x for x in _money_out(db, monkeypatch, claim))
    theirs.status = ClaimStatus.APPROVAL_WITHDRAWN
    db.flush()
    assert _money_out(db, monkeypatch, typed) == ["", "", ""]


def test_the_received_one_rejected_the_typed_one_passes(
    db: Session, org: Organisation
) -> None:
    typed = _typed(db, _file())
    _submit(db, org, typed)
    row = _waiting(db)
    row.standing = ReceivedState.REFUSED
    db.flush()
    _vote(db, org, typed, BOLA)
    assert typed.status == ClaimStatus.APPROVED


def test_a_claim_is_not_held_by_its_own_receipts(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    typed = _approved_typed(db, org)
    assert _money_out(db, monkeypatch, typed) == ["", "", ""]
    row = _sent(db, _needing(db, None), "f1")
    row.files_taken = {"f1": str(_file("b" * 64))}
    assert _hand_in(db, row), row.waits
    _vote(db, org, _claim_of(db, row), FIONA)
    assert claim_received.why_not_paid_twice(db, TENANT, row.claim_id) == ""


# ------------------------------------------------------------------ D-1916


def test_paid_there_it_is_recorded_though_the_typed_one_has_its_receipt(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    category = _needing(db, "warn")
    row = _sent(db, category, "f1", files=[])
    assert _hand_in(db, row), row.waits
    typed = _approved_typed(db, org)
    _sent(db, category, "f1", answered="paid", said_here=True)
    assert row.ended_there == "paid"
    row.files_taken = {"f1": str(_file())}
    db.flush()
    theirs = _claim_of(db, row)
    said = claim_received.not_sent_of(db, TENANT, theirs.id)
    assert said.startswith(claim_received.USED_TWICE)
    _vote(db, org, theirs, FIONA)
    assert theirs.status == ClaimStatus.APPROVED
    bank, by_hand, advance = _money_out(db, monkeypatch, theirs)
    assert by_hand == ""  # only the record of a fact
    assert bank == advance == claim_received.PAID_THERE
    assert all(NOT_HERE in x for x in _money_out(db, monkeypatch, typed))


# ------------------------------------------------------------------ D-1924


@pytest.mark.parametrize("on_another", [False, True])
def test_paid_there_stays_so_after_its_record_is_taken_back(
    db: Session,
    org: Organisation,
    monkeypatch: pytest.MonkeyPatch,
    on_another: bool,
) -> None:
    category = _needing(db, "warn")
    row = _sent(db, category, "f1", files=[])
    assert _hand_in(db, row), row.waits
    if on_another:
        _approved_typed(db, org)
    said_there = {"answered": "paid", "said_here": True}
    _sent(db, category, "f1", **said_there)
    row.files_taken = {"f1": str(_file())}
    db.flush()
    theirs = _claim_of(db, row)
    _vote(db, org, theirs, FIONA)
    for model in (ClaimLiabilitySettlement, ClaimSettlementReversal):
        model.__table__.create(db.get_bind(), checkfirst=True)

    def answered() -> str:
        claim_received.answer_one(db, row)
        db.flush()
        share = db.get(ClaimAnswerShare, row.id)
        assert share is not None
        return str(share.state)

    # recorded here, then taken back, as the books would show it
    owed = _liability(db, theirs)
    owed.amount_settled, owed.status = Decimal(100), "settled"
    db.flush()
    assert answered() == "paid"
    assert row.ended_there == "paid" and row.said_paid
    owed.amount_settled, owed.status = Decimal(0), "open"
    db.flush()
    assert answered() == "booked"
    _sent(db, category, "f1", **said_there)  # the same message again
    assert row.ended_there == "paid" and row.said_paid
    assert answered() == "booked"
    db.delete(owed)
    db.flush()

    bank, by_hand, advance = _money_out(db, monkeypatch, theirs)
    assert by_hand == ""
    assert bank == advance == claim_received.PAID_THERE
    theirs.status = ClaimStatus.APPROVAL_WITHDRAWN
    db.flush()
    assert answered() == "refused"


def test_the_hand_in_takes_the_contents_in_one_order(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken: list[str] = []
    monkeypatch.setattr(
        service, "wait_on_content", lambda db, tenant, sha256: taken.append(sha256)
    )
    row = _sent(db, _needing(db, None), "f1", "f2")
    row.files_taken = {"f1": str(_file("b" * 64)), "f2": str(_file("a" * 64))}
    assert _hand_in(db, row), row.waits
    assert taken[:2] == ["a" * 64, "b" * 64]

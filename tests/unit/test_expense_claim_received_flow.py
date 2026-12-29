"""A claim approved in another application (E66, D-1364), from what arrived to
its last word, through the real claim and approval services. Not run.

SQLite, no row locks; the integrator, the staff links and "who has left" are
stood in. Booking and paying need a ledger and are the walk's.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_approvals import (
    ApprovalError,
    DecisionAction,
    Definition,
    ProcessSettings,
    Step,
    StepKind,
    Who,
    WhoKind,
)
from dotmac_approvals.delegations import create_delegation
from dotmac_banking import bankfile
from dotmac_expenses import (
    ClaimStatus,
    claim_port,
    claim_received,
    claim_sending,
    money,
    resubmit_claim,
    second,
)
from dotmac_expenses.claim_records import (
    ClaimAnswerShare,
    ClaimCategoryMatch,
    ClaimMoney,
    ClaimReceived,
    ClaimReceiving,
    ClaimSent,
    ClaimToPayShare,
)
from dotmac_expenses.contracts import InvalidLifecycle
from dotmac_expenses.models import (
    ClaimLiability,
    ClaimLiabilitySettlement,
    ClaimSettlementReversal,
    ExpenseCategory,
    ExpenseClaim,
    PayeeAccount,
)
from dotmac_kernel import contributions
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext, SaidRefusal
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_expenses_approvals import (
    ADA,
    BOLA,
    DAYO,
    FIONA,
    NOW,
    SCOPE,
    TENANT,
    Organisation,
    _claim,
    _publish,
    _settings,
    _submit,
    _vote,
    db,
    org,
)

__all__ = ["db", "org"]

#: Ada claimed it over there and Bola approved it there.
STAFF_IDS = {"staff-ada": ADA, "staff-bola": BOLA}
LEFT: set[uuid.UUID] = set()
VAT = ["none"]


@pytest.fixture(autouse=True)
def _world(db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch) -> Any:
    org.managers = {ADA: BOLA, BOLA: FIONA}
    for model in (
        ClaimReceived,
        ClaimCategoryMatch,
        ClaimReceiving,
        ClaimAnswerShare,
        ClaimMoney,
        ClaimSent,
        ClaimToPayShare,
        ClaimLiability,
        PayeeAccount,
    ):
        model.__table__.create(db.get_bind(), checkfirst=True)
    approvals_ground = contributions.command_ground
    monkeypatch.setattr(
        contributions,
        "command_ground",
        lambda name: (
            claim_received.claim_ground.CLAIM_GROUND
            if name == claim_received.claim_ground.GROUND
            else approvals_ground(name)
        ),
    )
    monkeypatch.setattr(
        claim_port,
        "_RECEIVER",
        [
            claim_port.Receiver(
                lambda d, t: ("m1", False), lambda *a: None, lambda *a: set()
            )
        ],
    )
    monkeypatch.setattr(second, "resolve", lambda db, spec, **_: spec.default)
    monkeypatch.setattr(claim_received, "party_of", lambda d, t, s: STAFF_IDS.get(s))
    monkeypatch.setattr(claim_received, "company_currency", lambda d, t: "NGN")
    monkeypatch.setattr(claim_received, "resolve", lambda db, spec, **_: VAT[0])
    monkeypatch.setattr(
        claim_received, "_left_before", lambda d, t, person, day: person in LEFT
    )
    monkeypatch.setattr(claim_received, "KernelPeople", lambda d, t: org)
    LEFT.clear()
    VAT[0] = "none"
    yield


def _category(db: Session, name: str = "Travel") -> ExpenseCategory:
    row = ExpenseCategory(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        code=f"c{uuid.uuid4().hex[:6]}",
        name=name,
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def _line(**said: Any) -> dict[str, Any]:
    return {
        "category": "their-fuel",
        "category_name": "Fuel",
        "words": "Diesel",
        "amount": "100.00",
        "tax": "0",
        "day": "2026-12-20",
        "files": [],
        **said,
    }


def _take(
    db: Session, other: str = "x1", application: str = "sub", **said: Any
) -> ClaimReceived:
    record = {
        "number": "EXP-1",
        "claimant": "staff-ada",
        "approver": "staff-bola",
        "approved_at": "2026-12-21T09:00:00+00:00",
        "purpose": "Site visit",
        "day": "2026-12-22",
        "currency": "NGN",
        "lines": [_line()],
        "files": [],
        **said,
    }
    row = claim_received.take(
        db,
        SimpleNamespace(
            tenant_id=TENANT,
            installation_id=uuid.uuid4(),
            payload={"id": other, "source_application": application, "record": record},
        ),
    )
    assert row is not None
    return row


def _match(db: Session, category: ExpenseCategory) -> None:
    for asked in db.scalars(select(ClaimCategoryMatch)):
        asked.category_id = category.id
    db.flush()


def _handed_in(db: Session, **said: Any) -> tuple[ClaimReceived, ExpenseClaim]:
    row = _take(db, **said)
    _match(db, _category(db))
    assert claim_received.hand_in(db, TENANT, row.id, NOW), row.waits
    claim = db.get(ExpenseClaim, row.claim_id)
    assert claim is not None
    return row, claim


def test_one_claim_however_often_it_comes_or_the_job_runs(db: Session) -> None:
    row, claim = _handed_in(db)
    _take(db)
    assert not claim_received.hand_in(db, TENANT, row.id, NOW)
    assert len(db.scalars(select(ExpenseClaim)).all()) == 1
    assert claim.claimant_party_id == ADA and claim.status == ClaimStatus.SUBMITTED
    assert claim.id == claim_received.claim_id_of(row)


def test_one_vote_here_by_another_completes_it(db: Session, org: Organisation) -> None:
    _, claim = _handed_in(db)
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED


@pytest.mark.parametrize("who", [ADA, BOLA])
def test_no_stored_choice_lets_the_claimant_or_the_approver_there_vote(
    db: Session, org: Organisation, who: uuid.UUID
) -> None:
    step = Step(StepKind.APPROVAL, "Approve", (Who(WhoKind.PERSON, str(who)),))
    _publish(db, org, Definition(otherwise=(step,)))
    _settings(db, org, ProcessSettings(allow_own_approval=True))
    _, claim = _handed_in(db)
    with pytest.raises(InvalidLifecycle):
        _vote(db, org, claim, who, DecisionAction.APPROVE, reason="sole")
    assert claim.status == ClaimStatus.SUBMITTED


def test_nobody_votes_for_the_approver_there(db: Session, org: Organisation) -> None:
    step = Step(StepKind.APPROVAL, "Approve", (Who(WhoKind.PERSON, str(BOLA)),))
    _publish(db, org, Definition(otherwise=(step,)))
    today = date.today()
    create_delegation(
        db,
        tenant_id=TENANT,
        from_person=BOLA,
        to_person=DAYO,
        starts_on=today,
        ends_on=today,
        created_by=BOLA,
        permissions=org,
    )
    _settings(db, org, ProcessSettings(allow_own_approval=True))
    _, claim = _handed_in(db)
    with pytest.raises((InvalidLifecycle, ApprovalError)):
        _vote(db, org, claim, DAYO, on_behalf_of=BOLA)
    assert claim.status == ClaimStatus.SUBMITTED


def test_without_a_secondary_approver_a_vote_here_is_still_asked(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        second, "needed", stand_in(second.needed, lambda *a, **k: False)
    )
    _, claim = _handed_in(db)
    assert claim.status == ClaimStatus.SUBMITTED
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED


def test_two_of_their_categories_may_be_one_of_ours_and_a_change_moves_no_claim(
    db: Session,
) -> None:
    lines = [_line(), _line(category="their-toll", category_name="Toll")]
    row = _take(db, lines=lines)
    ours = _category(db)
    _match(db, ours)
    assert claim_received.hand_in(db, TENANT, row.id, NOW), row.waits
    claim = db.get(ExpenseClaim, row.claim_id)
    assert {x.category_id for x in claim.lines} == {ours.id}
    _match(db, _category(db, "Other"))
    claim_received.hand_in(db, TENANT, row.id, NOW)
    assert {x.category_id for x in claim.lines} == {ours.id}


def test_a_matched_category_no_longer_in_use_waits_again(db: Session) -> None:
    row = _take(db)
    ours = _category(db)
    _match(db, ours)
    ours.is_active = False
    db.flush()
    assert not claim_received.hand_in(db, TENANT, row.id, NOW)
    assert "Fuel" in row.waits and row.claim_id is None


def test_a_second_application_with_the_same_category_id_is_asked_again(
    db: Session,
) -> None:
    _take(db)
    _match(db, _category(db))
    other = _take(db, application="fin")
    assert "Fuel" in other.waits
    assert len(db.scalars(select(ClaimCategoryMatch)).all()) == 2


@pytest.mark.parametrize(
    ("setting", "tax", "said"), [("none", "0", True), ("immediate", "6.98", False)]
)
def test_the_vat_inside_a_lowered_line(
    db: Session, setting: str, tax: str, said: bool
) -> None:
    VAT[0] = setting
    # what Ops sends: 100 claimed with 7.50, lowered to 93
    _, claim = _handed_in(db, lines=[_line(amount="93.00", tax="6.98")])
    (line,) = claim.lines
    assert line.claimed_amount == Decimal("93.00")
    assert line.tax_amount == Decimal(tax)
    assert ("VAT 6.98 inside" in line.description) is said


def test_a_claimant_who_left_is_owed_and_a_day_after_waits_for_a_person(
    db: Session,
) -> None:
    LEFT.add(ADA)
    row = _take(db)
    _match(db, _category(db))
    assert not claim_received.hand_in(db, TENANT, row.id, NOW)
    assert row.waits == claim_received.AFTER_LEFT
    row.after_left_ok = True
    assert claim_received.hand_in(db, TENANT, row.id, NOW), row.waits


def test_nobody_reopens_it_once_rejected(db: Session, org: Organisation) -> None:
    _, claim = _handed_in(db)
    _vote(db, org, claim, FIONA, DecisionAction.REJECT, reason="no receipt")
    with pytest.raises(InvalidLifecycle, match="Claim it again in sub"):
        resubmit_claim(
            db, scope=SCOPE, claim_id=claim.id, actor_reference="a", recorded_at=NOW
        )
    assert claim.status == ClaimStatus.REJECTED


def test_an_approver_rejects_and_never_sends_back(
    db: Session, org: Organisation
) -> None:
    _, claim = _handed_in(db)
    with pytest.raises(InvalidLifecycle, match="Reject it with the reason"):
        _vote(db, org, claim, FIONA, DecisionAction.SEND_BACK, reason="again")


def test_ended_there_no_vote_passes(db: Session, org: Organisation) -> None:
    _, claim = _handed_in(db)
    _take(db, answered="refused")
    with pytest.raises(InvalidLifecycle, match="ended it there"):
        _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.SUBMITTED


def test_a_bank_file_made_before_it_ended_is_neither_finished_nor_taken(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both ask ``_all_stand``, which asks the claim again."""
    # importing the bank part sets who keeps "paid once": put back afterwards
    monkeypatch.setattr(money, "_paid_once", money._paid_once)
    monkeypatch.setattr(money, "payee_of", stand_in(money.payee_of, lambda *a: None))
    from dotmac_expenses import bank_pay

    row, claim = _handed_in(db)
    _vote(db, org, claim, FIONA)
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
    monkeypatch.setattr(bankfile, "_source", lambda kind: bank_pay.SOURCES[0])
    line = SimpleNamespace(
        source_kind=money.CLAIM_SOURCE,
        source_id=owed.id,
        line_number=1,
        payee_name="Ada",
    )
    row.ended_there = "refused"
    db.flush()
    with pytest.raises(ConflictError, match="ended it there"):
        bankfile._all_stand(db, TENANT, [line], "Leave these out first")


def test_handed_in_while_finance_paid_and_approved_after_it_stopped(
    db: Session, org: Organisation
) -> None:
    """B2: one approver was asked here, so it isn't booked here on that one."""
    switch = ClaimMoney(id=uuid.uuid4(), tenant_id=TENANT, application="fin")
    db.add(switch)
    db.flush()
    claim = _claim(db)
    _submit(db, org, claim)
    switch.application = None
    db.flush()
    with pytest.raises(InvalidLifecycle, match="handed in again"):
        _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.SUBMITTED


@pytest.mark.parametrize("other_holder", [True, False])
def test_nobody_says_what_became_of_their_own_sent_claim(
    db: Session, monkeypatch: pytest.MonkeyPatch, other_holder: bool
) -> None:
    claim = _claim(db)
    db.add(
        ClaimSent(
            id=claim.id,
            tenant_id=TENANT,
            application="fin",
            number=claim.reference,
            currency_code="NGN",
        )
    )
    db.flush()
    monkeypatch.setattr(claim_port, "_PAYER", [])
    others = [SimpleNamespace(id=BOLA)] if other_holder else []
    monkeypatch.setattr(
        claim_sending, "holders", lambda *a: [SimpleNamespace(id=ADA), *others]
    )
    ctx = SimpleNamespace(
        db=db, tenant_id=TENANT, now=NOW, actor=SimpleNamespace(id=ADA)
    )
    said = {"compared": "true", "what_became": "Closed"}
    if other_holder:
        with refused_saying("own claim"):
            claim_sending.not_paid_there(ctx, claim.id, said)
    else:
        claim_sending.not_paid_there(ctx, claim.id, said)
        assert db.get(ClaimSent, claim.id).answer == "refused"
        assert db.get(ClaimReceived, claim.id) is None


def test_paid_there_it_is_approved_and_never_rejected_and_says_nothing_new(
    db: Session, org: Organisation
) -> None:
    row, claim = _handed_in(db)
    before = db.get(ClaimAnswerShare, row.id).why
    _take(db, answered="paid", said_here=True)
    with pytest.raises(InvalidLifecycle, match="paid already"):
        _vote(db, org, claim, FIONA, DecisionAction.REJECT, reason="twice")
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED
    claim_received.answer_one(db, row)
    assert db.get(ClaimAnswerShare, row.id).why == before


def test_an_approval_there_by_the_claimant_leaves_no_vote_of_their_own(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        second, "needed", stand_in(second.needed, lambda *a, **k: False)
    )
    step = Step(StepKind.APPROVAL, "Approve", (Who(WhoKind.PERSON, str(ADA)),))
    _publish(db, org, Definition(otherwise=(step,)))
    _settings(db, org, ProcessSettings(allow_own_approval=True))
    _, claim = _handed_in(db, approver="staff-ada")
    with pytest.raises(InvalidLifecycle, match="your own"):
        _vote(db, org, claim, ADA, reason="sole")


def test_written_down_after_a_returned_payment_it_is_refused(
    db: Session, org: Organisation
) -> None:
    """E2: nothing paid and nothing owed any more."""
    row, claim = _handed_in(db)
    _vote(db, org, claim, FIONA)
    for model in (ClaimLiabilitySettlement, ClaimSettlementReversal):
        model.__table__.create(db.get_bind(), checkfirst=True)
    db.add(
        ClaimLiability(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            claim_id=claim.id,
            claimant_party_id=ADA,
            currency_code="NGN",
            amount=Decimal(100),
            amount_settled=Decimal(0),
            amount_adjusted=Decimal(-100),
            status="settled",
            paid_by="person",
        )
    )
    db.flush()
    assert claim_received.standing_of(db, row)["state"] == "refused"


def test_where_another_application_pays_a_received_claim_is_not_sent_on(
    db: Session, org: Organisation
) -> None:
    """D-1488: booked here, as every received claim."""
    db.add(ClaimMoney(id=uuid.uuid4(), tenant_id=TENANT, application="third"))
    db.flush()
    _, claim = _handed_in(db)
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED
    assert db.scalars(select(ClaimToPayShare)).all() == []


def test_the_claimant_names_the_account_once_after_it_is_handed_in(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1487: nobody else, and once all three are there it is fixed."""
    monkeypatch.setattr(money, "_person", lambda ctx: uuid.UUID(ctx.actor_id))
    row, claim = _handed_in(db)
    _vote(db, org, claim, FIONA)
    assert claim_received.standing_of(db, row)["why"] == claim_received.SAY_WHERE

    def ctx(person: uuid.UUID) -> ListContext:
        return ListContext(db, TENANT, None, str(person), NOW, audience=STAFF)

    with pytest.raises(money.NotPermitted):
        money._payee_row(ctx(FIONA), claim.id)
    named = money._payee_row(ctx(ADA), claim.id)
    named.bank_code, named.account_name = "058", "Ada"
    named.account_secret_sealed = "sealed"
    db.flush()
    assert claim_received.standing_of(db, row)["why"] is None
    with pytest.raises(InvalidLifecycle, match="fixed"):
        money._payee_row(ctx(ADA), claim.id)

"""A claim has an approver and a secondary approver: two people, neither the
one who claims; where there is nobody to ask it waits, and is never passed by
itself."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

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
    get_run,
)
from dotmac_approvals.delegations import create_delegation
from dotmac_approvals.processes import stuck_steps
from dotmac_expenses import CLAIM_PROCESS, ClaimStatus, resubmit_claim, second
from dotmac_expenses.money_settings import SECONDARY_APPROVER, SECONDARY_FROM
from sqlalchemy.orm import Session

from tests.unit.test_expenses_approvals import (
    ADA,
    BOLA,
    FIONA,
    NOW,
    SCOPE,
    TENANT,
    Organisation,
    _claim,
    _publish,
    _submit,
    _vote,
    db,
    org,
)
from tests.unit.test_expenses_approvals import (
    _settings as _settings_of,
)

__all__ = ["db", "org"]

DAY = date(2026, 12, 27)


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(second, "resolve", lambda db, spec, **_: spec.default)


def test_the_start() -> None:
    assert SECONDARY_APPROVER.default is True
    assert SECONDARY_FROM.default == 0
    assert CLAIM_PROCESS.default_settings.allow_own_approval is False
    assert CLAIM_PROCESS.default_settings.allow_repeat_approver is False


def test_both_approve_before_it_is_approved(db: Session, org: Organisation) -> None:
    org.managers = {ADA: BOLA, BOLA: FIONA}
    claim = _claim(db)
    _submit(db, org, claim)

    _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.SUBMITTED
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED


def test_nobody_next_in_line_waits_and_says_so(db: Session, org: Organisation) -> None:
    claim = _claim(db)
    _submit(db, org, claim)

    _vote(db, org, claim, BOLA)

    # the second step has nobody: it stays, and never passes by itself
    assert claim.status == ClaimStatus.SUBMITTED
    (stuck,) = stuck_steps(
        db,
        tenant_id=TENANT,
        declarations={CLAIM_PROCESS.code: CLAIM_PROCESS},
        people=org,
    )
    assert (stuck.position, stuck.available) == (2, 0)
    assert "no manager" in (stuck.reason or "") or "nobody" in (stuck.reason or "")


def test_the_claimant_approves_neither_step(db: Session, org: Organisation) -> None:
    org.managers = {ADA: BOLA, BOLA: FIONA}
    claim = _claim(db)
    _submit(db, org, claim)

    with pytest.raises(ApprovalError):
        _vote(db, org, claim, ADA, DecisionAction.APPROVE, reason="mine")


def test_from_an_amount(monkeypatch: pytest.MonkeyPatch) -> None:
    said = {SECONDARY_APPROVER.key: True, SECONDARY_FROM.key: 500}
    monkeypatch.setattr(second, "resolve", lambda db, spec, **_: said[spec.key])
    monkeypatch.setattr(second, "company_currency", lambda *_: "NGN")

    assert not second.needed(None, ADA, Decimal("499.99"), "NGN", DAY)
    assert second.needed(None, ADA, Decimal("500"), "NGN", DAY)


@pytest.mark.parametrize(
    ("rate", "asked"),
    [("1500", True), ("1", False), (None, True)],
)
def test_another_currency_is_compared_at_the_days_rate(
    monkeypatch: pytest.MonkeyPatch, rate: str | None, asked: bool
) -> None:
    """400 abroad against a limit of 50,000 at home; no rate asks the second."""
    said = {SECONDARY_APPROVER.key: True, SECONDARY_FROM.key: 50000}
    monkeypatch.setattr(second, "resolve", lambda db, spec, **_: said[spec.key])
    monkeypatch.setattr(second, "company_currency", lambda *_: "NGN")
    found = None if rate is None else SimpleNamespace(rate=Decimal(rate))
    monkeypatch.setattr(second, "day_rate", lambda *_: found)

    assert second.needed(None, ADA, Decimal("400"), "USD", DAY) is asked


def test_nobody_further_up_asks_the_fallback_approver(
    db: Session, org: Organisation
) -> None:
    _settings_of(db, org, ProcessSettings(fallback_approver=FIONA))
    claim = _claim(db)
    _submit(db, org, claim)

    _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.SUBMITTED
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED


def test_the_claimant_is_never_the_fallback(db: Session, org: Organisation) -> None:
    _settings_of(db, org, ProcessSettings(fallback_approver=ADA))
    claim = _claim(db)
    _submit(db, org, claim)

    _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.SUBMITTED
    with pytest.raises(ApprovalError):
        _vote(db, org, claim, ADA, DecisionAction.APPROVE, reason="mine")


def test_own_approval_allowed_and_one_step_of_two_people(
    db: Session, org: Organisation
) -> None:
    """A stored process: one step asking two, own approval allowed."""
    _publish(
        db,
        org,
        Definition(
            otherwise=(
                Step(
                    StepKind.APPROVAL,
                    "Both",
                    (Who(WhoKind.PERSON, str(ADA)), Who(WhoKind.PERSON, str(BOLA))),
                    how_many=2,
                ),
            )
        ),
    )
    _settings_of(db, org, ProcessSettings(allow_own_approval=True))
    claim = _claim(db)
    _submit(db, org, claim)

    with pytest.raises(ApprovalError):
        _vote(db, org, claim, ADA, DecisionAction.APPROVE, reason="mine")


def test_rejected_and_handed_in_again_asks_both_again(
    db: Session, org: Organisation
) -> None:
    org.managers = {ADA: BOLA, BOLA: FIONA}
    claim = _claim(db)
    _submit(db, org, claim)
    _vote(db, org, claim, BOLA)
    _vote(db, org, claim, FIONA, DecisionAction.REJECT, reason="no receipt")
    resubmit_claim(
        db, scope=SCOPE, claim_id=claim.id, actor_reference="ada", recorded_at=NOW
    )
    _submit(db, org, claim)

    _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.SUBMITTED
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED


def test_a_delegate_stands_for_one_of_the_two_only(
    db: Session, org: Organisation
) -> None:
    org.managers = {ADA: BOLA, BOLA: FIONA}
    today = datetime.now(UTC).date()
    create_delegation(
        db,
        tenant_id=TENANT,
        from_person=FIONA,
        to_person=BOLA,
        starts_on=today,
        ends_on=today,
        created_by=FIONA,
        permissions=org,
    )
    claim = _claim(db)
    _submit(db, org, claim)
    _vote(db, org, claim, BOLA)

    with pytest.raises(ApprovalError):
        _vote(db, org, claim, BOLA, on_behalf_of=FIONA)
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED


def test_two_votes_in_one_step(db: Session, org: Organisation) -> None:
    both = Step(
        StepKind.APPROVAL,
        "Both",
        (Who(WhoKind.PERSON, str(BOLA)), Who(WhoKind.PERSON, str(FIONA))),
        how_many=2,
    )
    _publish(db, org, Definition(otherwise=(both,)))
    claim = _claim(db)
    _submit(db, org, claim)

    _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.SUBMITTED
    with pytest.raises(ApprovalError):
        _vote(db, org, claim, BOLA)
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED


def test_a_claimant_without_a_manager_waits_in_both_steps(
    db: Session, org: Organisation
) -> None:
    org.managers = {}
    claim = _claim(db)
    _submit(db, org, claim)

    steps = get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id).steps
    assert claim.status == ClaimStatus.SUBMITTED
    assert [step.assignees for step in steps] == [(), ()]


def test_a_stand_in_never_decides_the_claimants_own_claim(
    db: Session, org: Organisation
) -> None:
    """The approver hands their approvals to the claimant: still refused."""
    org.managers = {ADA: BOLA, BOLA: FIONA}
    today = datetime.now(UTC).date()
    create_delegation(
        db,
        tenant_id=TENANT,
        from_person=BOLA,
        to_person=ADA,
        starts_on=today,
        ends_on=today,
        created_by=BOLA,
        permissions=org,
    )
    claim = _claim(db)
    _submit(db, org, claim)

    with pytest.raises(ApprovalError):
        _vote(db, org, claim, ADA, on_behalf_of=BOLA)
    assert claim.status == ClaimStatus.SUBMITTED


def test_what_was_asked_at_hand_in_holds_at_the_vote(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    both = Step(
        StepKind.APPROVAL,
        "Both",
        (Who(WhoKind.PERSON, str(ADA)), Who(WhoKind.PERSON, str(BOLA))),
        how_many=2,
    )
    _publish(db, org, Definition(otherwise=(both,)))
    _settings_of(db, org, ProcessSettings(allow_own_approval=True))
    claim = _claim(db)
    _submit(db, org, claim)
    monkeypatch.setattr(second, "resolve", lambda *a, **_: False)

    with pytest.raises(ApprovalError):
        _vote(db, org, claim, ADA, DecisionAction.APPROVE, reason="mine")


def test_a_claimant_set_as_fallback_is_listed_as_nobody(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(second, "resolve", lambda *a, **_: False)  # one step
    org.managers = {}
    _publish(
        db,
        org,
        Definition(
            otherwise=(
                Step(StepKind.APPROVAL, "Manager", (Who(WhoKind.LINE_MANAGER),)),
            )
        ),
    )
    _settings_of(
        db, org, ProcessSettings(allow_own_approval=True, fallback_approver=ADA)
    )
    claim = _claim(db)
    _submit(db, org, claim)

    (step,) = get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id).steps
    assert step.assignees == ()

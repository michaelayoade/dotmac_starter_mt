"""Two approvers for a claim or an advance: an approver and, after them, a
secondary approver. Two different people, neither the person who claims. It is
one approval process with two steps; what is here only says when the second
step is asked and refuses one person standing in both places.

A claim another application sent already approved (D-1364) counts that approval
as the first of the two: the vote here is always a third person, neither the
claimant nor who approved there, whatever the process's stored choices say."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from datetime import date
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_approvals import (
    RunView,
    StepKind,
    StepState,
    StepView,
    WhoKind,
    run_fact,
)
from dotmac_kernel.display import company_currency
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.rates import day_rate
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_expenses.contracts import InvalidLifecycle
from dotmac_expenses.money_settings import SECONDARY_APPROVER, SECONDARY_FROM

FACT: Final = "needs_secondary"
#: The claim was approved where it was made: a fact of its run.
THERE: Final = "approved_there"

#: ``(db, tenant_id, claim_id)`` -> who approved it there, where that approval
#: counts. Given by the part that receives such claims.
_APPROVER_THERE: list[Callable[[Session, UUID, UUID], UUID | None]] = []


def use_approver_there(read: Callable[[Session, UUID, UUID], UUID | None]) -> None:
    _APPROVER_THERE[:] = [read]


def approver_there(db: Session, tenant_id: UUID, claim_id: UUID) -> UUID | None:
    if not _APPROVER_THERE:
        return None
    return _APPROVER_THERE[0](db, tenant_id, claim_id)


def needed(
    db: Session,
    tenant_id: UUID,
    amount: Decimal,
    currency: str,
    day: date,
    *,
    card: bool = False,
) -> bool:
    """The amount "from which" is the company's currency: another currency is
    compared at the day's rate, and asks the second where no rate is known."""
    if not resolve(db, SECONDARY_APPROVER, tenant_id=tenant_id):
        return False
    if card:
        return True  # card money: every amount
    start = Decimal(resolve(db, SECONDARY_FROM, tenant_id=tenant_id))
    if start <= 0:
        return True
    if currency != company_currency(db, tenant_id):
        try:
            found = day_rate(db, tenant_id, currency, day)
        except ConflictError:
            return True
        if found is None:
            return True
        amount = amount * found.rate
    return amount >= start


def asked_at_hand_in(db: Session, tenant_id: UUID, run_id: UUID) -> bool:
    """What was asked when it was handed in, as the run kept it: a rate or a
    setting that changed since does not change who may decide."""
    return bool(run_fact(db, tenant_id=tenant_id, run_id=run_id, name=FACT))


def sent_approved(db: Session, tenant_id: UUID, run_id: UUID) -> bool:
    """Whether the run was started on an approval given in another application."""
    return bool(run_fact(db, tenant_id=tenant_id, run_id=run_id, name=THERE))


def left_elsewhere(db: Session, tenant_id: UUID, run_id: UUID, fact: str) -> bool:
    return bool(run_fact(db, tenant_id=tenant_id, run_id=run_id, name=fact))


def voted_here(run: RunView) -> bool:
    return any(
        step.state is StepState.DONE and step.completed_by is not None
        for step in _approvals(run)
    )


def _approvals(run: RunView) -> list[StepView]:
    return [
        step
        for step in run.steps
        if step.kind is StepKind.APPROVAL and step.state is not StepState.SKIPPED
    ]


def check_sent(run: RunView, asked: bool, noun: str, *, there: bool = False) -> None:
    """A chain that can't give two people is refused at hand-in, never passed.
    ``there``: the first of the two was given in the other application."""
    steps = _approvals(run)
    if there and not steps:
        raise InvalidLifecycle(
            f"a {noun} approved in another application still needs an approver "
            "here: publish a process that asks one"
        )
    if not asked or not steps:
        return  # not asked, or the organisation says nobody approves
    if sum(step.how_many for step in steps) + int(there) < 2:
        raise InvalidLifecycle(
            f"a secondary approver is required and the approval process for this "
            f"{noun} has one approval: publish a version with two steps, or "
            "switch the secondary approver off"
        )
    named = [
        tuple(who.ref for who in step.assignees)
        for step in steps
        # a step with nobody waits; two of them are not one person twice
        if step.assignees and all(who.kind is WhoKind.PERSON for who in step.assignees)
    ]
    if len(named) != len(set(named)):
        raise InvalidLifecycle(
            "one person would be both approvers: the process allows a repeat "
            "approver; switch that off or name another secondary approver"
        )


def check_vote(
    run: RunView,
    asked: bool,
    *,
    owner: UUID,
    actor: UUID,
    on_behalf_of: UUID | None,
    noun: str,
    said_by: Collection[UUID] = (),
    there: UUID | None = None,
) -> None:
    """After an approving vote, before anything is saved."""
    # who said what somebody else's card money was for approves none of it
    if set(said_by) & {actor, on_behalf_of}:
        raise InvalidLifecycle(f"you said what this {noun} was for: others approve it")
    if there is not None:
        # no setting takes this away: who pays has a vote of its own
        if owner in {actor, on_behalf_of}:
            raise InvalidLifecycle(f"your own {noun} is approved by other people")
        if there in {actor, on_behalf_of}:
            raise InvalidLifecycle(f"one person can't be both approvers of this {noun}")
    steps = _approvals(run)
    if not asked:
        return
    # one step may ask two people, and a stored choice may allow own approval
    if owner in {actor, on_behalf_of}:
        raise InvalidLifecycle(f"your own {noun} is approved by two other people")
    if len(steps) < 2:
        return  # sent with one step: it finishes as it was sent in
    done: Iterable[UUID] = [
        step.completed_by
        for step in steps
        if step.state is StepState.DONE and step.completed_by is not None
    ]
    seen = list(done)
    # a vote for somebody else counts as theirs too
    if len(seen) != len(set(seen)) or (
        on_behalf_of is not None and on_behalf_of in seen
    ):
        raise InvalidLifecycle(f"one person can't be both approvers of this {noun}")


__all__ = [
    "FACT",
    "THERE",
    "approver_there",
    "asked_at_hand_in",
    "check_sent",
    "check_vote",
    "left_elsewhere",
    "needed",
    "sent_approved",
    "use_approver_there",
    "voted_here",
]

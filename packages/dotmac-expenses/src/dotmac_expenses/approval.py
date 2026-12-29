"""Expense claims decided through ``dotmac-approvals`` (ADR-0081).

Expenses declares the process and performs its own acts. Approvals says
who may vote and counts the votes; the organisation's admin configures both
there. What belongs to the item stays here and is checked at every vote: the
money limits and unchanged content.

Once an item has a run, commands lock the run first, then the item; submission
locks the item and creates its run. Each command runs in one savepoint of the
caller's transaction, so a refusal leaves no vote, decision or evaluation behind.
Decide one item per transaction: several in different orders can deadlock.

Anything that shows these items to people, a shared inbox included, votes through
this module. If a run was cancelled or finished without it, the reconcile command
brings the item into line.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, cast
from uuid import UUID, uuid4

from dotmac_approvals import (
    MANAGE_RUNS_PERMISSION,
    SUBMITTER,
    Basis,
    Condition,
    DecisionAction,
    Definition,
    Fact,
    FactKind,
    FactValue,
    Operator,
    Path,
    People,
    ProcessDeclaration,
    ProcessSettings,
    RunState,
    RunView,
    Shown,
    Step,
    StepKind,
    StepState,
    Who,
    WhoKind,
    cancel_run,
    complete_task,
    get_run,
    lock_run,
    record_vote,
    start_run,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.semantic_encoding import digest_of, encode_fields, encode_ordered
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses import (
    claim_received,
    claim_sending,
    leaver_returns,
    second,
    steps,
)
from dotmac_expenses.booking_claims import book_approved_claim, check_tax
from dotmac_expenses.contracts import (
    ApplyDecision,
    ApprovedLineAmount,
    ClaimStatus,
    Decision,
    EvaluationResult,
    InvalidCommand,
    InvalidLifecycle,
    NotFound,
    NotPermitted,
    PolicyContext,
    PolicyTarget,
    SubmissionOutcome,
)
from dotmac_expenses.models import ExpenseClaim, ExpenseClaimLine, PaidBy
from dotmac_expenses.service import (
    _cancel_claim,
    _claim,
    _conflict_scope,
    _decide_claim,
    _evaluate_subject,
    _return_to_draft,
    _submit_claim,
    lower_claim_lines,
)

CLAIM_PROCESS_CODE = "expense.claim"
CLAIM_APPROVE_PERMISSION = "expenses.claims.approve"
_APPROVER = "approver"
#: Who approved it in the application that sent it (D-1364).
_THERE_PERSON = "approver_there"


def _step(label: str, who: Who) -> tuple[Step, ...]:
    return (Step(StepKind.APPROVAL, label, (who,)),)


#: The first one up the claimant's line who may approve the amount and is
#: neither the claimant nor on an earlier step: the next in line.
_NEXT = Who(WhoKind.MANAGER_WITH_AUTHORITY)
_CHOSEN = _step("Chosen approver", Who(WhoKind.CHOSEN, _APPROVER))
_SECOND = _step("Secondary approver", _NEXT)
_PICKED = Condition("approver_chosen", Operator.EQUALS, True)
_TWO = Condition(second.FACT, Operator.EQUALS, True)
#: The second approver was needed and left to the application that pays.
_ELSEWHERE: Final = "second_elsewhere"
_APPROVED_THERE = Condition(second.THERE, Operator.EQUALS, True)

#: What applies until the organisation publishes its own: the approver (the
#: line, or the one the submitter named), then where asked the secondary one.
_DEFAULT = Definition(
    paths=(
        # approved where it was made: the one approver here is the second
        Path((_APPROVED_THERE,), _SECOND),
        Path((_PICKED, _TWO), _CHOSEN + _SECOND),
        Path((_PICKED,), _CHOSEN),
        Path((_TWO,), _step("Approver", _NEXT) + _SECOND),
    ),
    otherwise=_step("Line manager", Who(WhoKind.LINE_MANAGER)),
)

_FACTS = (
    Fact("amount", FactKind.AMOUNT),
    Fact("over_limit", FactKind.YES_NO),
    Fact("approver_chosen", FactKind.YES_NO),
    Fact(second.FACT, FactKind.YES_NO),
    Fact(second.THERE, FactKind.YES_NO),
    Fact(_ELSEWHERE, FactKind.YES_NO),
)

#: A claim or advance pays money to who asks: nobody approves their own, and no
#: one person is both approvers (Michael, 27 December). An organisation's stored
#: choice stays.
_SETTINGS = ProcessSettings(allow_own_approval=False, allow_repeat_approver=False)

CLAIM_PROCESS = ProcessDeclaration(
    own_money=True,
    record="expense_claim",
    code=CLAIM_PROCESS_CODE,
    subject_type="expense.claim",
    facts=_FACTS,
    own_people=("claimant", _THERE_PERSON, SUBMITTER),
    commands=("expense.claim.approve",),
    act_permission=CLAIM_APPROVE_PERMISSION,
    chosen_people=(_APPROVER,),
    # What an approver's authority limit is measured against. None set, none applies.
    limited_fact="amount",
    title="Expense claim",
    link="/expenses/claims/{subject_id}",
    default_definition=_DEFAULT,
    default_settings=_SETTINGS,
    waits_when_nobody=True,
)

#: Every process this module declares, for whoever lists work across modules.
PROCESSES = (CLAIM_PROCESS,)

_Item = ExpenseClaim


@dataclass(frozen=True, slots=True)
class _Kind:
    """What differs between the things this module has approved."""

    noun: str
    declaration: ProcessDeclaration
    model: type[ExpenseClaim]
    target: PolicyTarget
    owner: str
    owner_column: str
    submitted: str


_CLAIM = _Kind(
    "claim",
    CLAIM_PROCESS,
    ExpenseClaim,
    PolicyTarget.CLAIM,
    "claimant",
    "claimant_party_id",
    ClaimStatus.SUBMITTED,
)


def _load(
    db: Session, scope: TenantScope, kind: _Kind, item_id: UUID, *, lock: bool = True
) -> _Item:
    return _claim(
        db, tenant_id=scope.tenant_id, **{f"{kind.noun}_id": item_id}, lock=lock
    )


def _read(
    db: Session, scope: TenantScope, kind: _Kind, item_id: UUID, name: str
) -> Any:
    """One column of the item, read without a lock so the run can be locked first."""
    row = db.execute(
        select(getattr(kind.model, name)).where(
            kind.model.tenant_id == scope.tenant_id, kind.model.id == item_id
        )
    ).one_or_none()
    if row is None:
        raise NotFound(f"expense {kind.noun} {item_id} was not found")
    return row[0]


def _run_id(db: Session, scope: TenantScope, kind: _Kind, item_id: UUID) -> UUID:
    run_id: UUID | None = _read(db, scope, kind, item_id, "approval_run_id")
    if run_id is None:
        raise InvalidLifecycle(f"this {kind.noun} was not submitted for approval")
    return run_id


def _line(line_id: UUID, category_id: UUID, description: str) -> list[tuple[str, str]]:
    return [
        ("id", str(line_id)),
        ("category", str(category_id)),
        ("description", description),
    ]


def _digest(item: _Item) -> str:
    """The content an approver decides: what was asked for and its receipts."""
    lines: list[tuple[UUID, bytes]] = []
    noun, owner, who, on = (
        "claim",
        "claimant",
        item.claimant_party_id,
        item.claim_date,
    )
    for claimed in item.lines:
        receipts = sorted(f"{r.id}:{r.file_id}:{r.sha256}" for r in claimed.receipts)
        fields = [
            *_line(claimed.id, claimed.category_id, claimed.description),
            ("amount", f"{claimed.claimed_amount:.2f}"),
            ("date", claimed.expense_date.isoformat()),
            ("receipts", encode_ordered(receipts)),
        ]
        if claimed.tax_amount:
            fields.append(("vat", f"{claimed.tax_amount:.2f}"))
        lines.append((claimed.id, encode_fields(fields)))
    content = encode_fields(
        [
            ("id", str(item.id)),
            ("reference", item.reference),
            (owner, str(who)),
            ("purpose", item.purpose),
            ("date", on.isoformat()),
            ("currency", item.currency_code),
            ("lines", encode_ordered([row for _, row in sorted(lines, key=_by_id)])),
        ]
    )
    domain = f"expenses.{noun}-approval.v1"
    return f"sha256:{digest_of(domain, content).rsplit(':', 1)[-1]}"


def _by_id(row: tuple[UUID, bytes]) -> str:
    return str(row[0])


def _total(item: _Item) -> Money:
    return Money.of(item.total_claimed_amount, currency(item.currency_code))


def _locked(
    db: Session, scope: TenantScope, kind: _Kind, item_id: UUID, run: RunView
) -> _Item:
    item = _load(db, scope, kind, item_id)
    if item.status != kind.submitted or item.approval_run_id != run.id:
        raise InvalidLifecycle(
            f"this {kind.noun} is no longer waiting on that approval"
        )
    if _digest(item) != run.content_digest:
        raise InvalidLifecycle(f"the {kind.noun} changed after it was submitted")
    return item


def _check_limits(
    db: Session,
    scope: TenantScope,
    kind: _Kind,
    item: _Item,
    context: PolicyContext,
    at: datetime,
) -> tuple[str, ...]:
    """Apply today's limits again. Returns the rules that ask for approval."""
    batch_id = uuid4()
    rows = _evaluate_subject(
        db,
        tenant_id=scope.tenant_id,
        target=kind.target,
        subject=item,
        context=context,
        batch_id=batch_id,
        evaluated_at=at,
    )
    blocked = sorted(
        {r.reason_code for r in rows if r.result == EvaluationResult.BLOCKED}
    )
    if blocked:
        raise InvalidLifecycle(f"the {kind.noun} is over a limit: {', '.join(blocked)}")
    item.evaluation_batch_id = batch_id
    return _rules_requiring_approval((r.result, r.reason_code) for r in rows)


def _decide(
    db: Session,
    scope: TenantScope,
    item: _Item,
    command: ApplyDecision,
    actor_reference: str,
    at: datetime,
    proof: steps.Proof,
    then: Callable[[], None] | None = None,
) -> None:
    _decide_claim(
        db,
        scope=scope,
        claim=item,
        command=command,
        actor_reference=actor_reference,
        decided_at=at,
        proof=proof,
        then=then,
    )


def _apply(
    db: Session,
    scope: TenantScope,
    kind: _Kind,
    item: _Item,
    run: RunView,
    *,
    actor_party_id: UUID,
    actor_reference: str,
    at: datetime,
) -> None:
    """Spend the finished approval and perform the item's own transition."""
    if why := claim_received.why_ended(db, scope.tenant_id, item.id):
        raise InvalidLifecycle(why)
    if why := claim_received.why_receipt_twice(db, scope.tenant_id, item.id):
        raise InvalidLifecycle(why)
    received = claim_received.of_claim(db, scope.tenant_id, item.id) is not None
    if (
        received or second.sent_approved(db, scope.tenant_id, run.id)
    ) and not second.voted_here(run):
        raise InvalidLifecycle(
            f"a {kind.noun} approved in another application still needs an approver "
            "here: publish a process that asks one"
        )
    # one approver was asked here: it may not be booked here on that one
    if second.left_elsewhere(db, scope.tenant_id, run.id, _ELSEWHERE) and not (
        claim_sending.paid_by(db, scope.tenant_id, lock="share")
    ):
        raise InvalidLifecycle(
            "Who pays staff claims changed after this was handed in: send it "
            "back, so it is handed in again."
        )
    proof = steps.Proof(
        run.id,
        _content(db, scope, kind, item.id),
        kind.declaration.commands[0],
    )
    # a claim's step is a command on the run's ground, which spends it itself
    reasons = {
        Basis.NOT_NEEDED: "no approval needed",
    }
    #: What approvers lowered on the way, whichever road completes the run.
    approved_lines = tuple(
        ApprovedLineAmount(line.id, line.approved_amount)
        for line in item.lines
        if line.approved_amount is not None
    )

    def booking() -> None:
        # In the same save: the cost is in the books or the approval did not
        # happen.
        db.expire(item)  # the command's lock left its lines unreadable
        claim_sending.approved(db, scope.tenant_id, item, run)
        book_approved_claim(
            db,
            tenant_id=scope.tenant_id,
            claim=item,
            actor=actor_reference,
            at=at,
        )

    _decide(
        db,
        scope,
        item,
        ApplyDecision(
            decision=Decision.APPROVED,
            decision_reference=f"approvals:{run.id}",
            reason=reasons.get(run.basis) if run.basis else None,
            approved_lines=approved_lines,
        ),
        actor_reference,
        at,
        proof,
        booking,
    )
    claim_received.note_unrecorded(db, scope.tenant_id, item.id)


def _reject(
    db: Session,
    scope: TenantScope,
    kind: _Kind,
    item: _Item,
    run: RunView,
    reason: str | None,
    actor_reference: str,
    at: datetime,
) -> None:
    _decide(
        db,
        scope,
        item,
        ApplyDecision(
            decision=Decision.REJECTED,
            decision_reference=f"approvals:{run.id}",
            reason=reason,
        ),
        actor_reference,
        at,
        steps.Proof(
            run.id,
            _content(db, scope, kind, item.id),
            kind.declaration.commands[0],
            refused="rejected",
        ),
    )


def _refuse_unapproved_over_limit(
    kind: _Kind, run: RunView, rules: Sequence[str]
) -> None:
    """Two of the administrator's settings contradict each other: say which."""
    asks = any(
        s.kind is StepKind.APPROVAL and s.state is not StepState.SKIPPED
        for s in run.steps
    )
    if not rules or asks:
        return
    code = kind.declaration.code
    if any(s.kind is StepKind.APPROVAL for s in run.steps):
        other = f"the setting 'approval required' is off for process {code!r}"
    else:
        other = (
            f"version {run.definition_version} of process {code!r} marks this "
            f"{kind.noun}'s path 'no approval needed'"
        )
    raise InvalidLifecycle(
        f"the expense limit rule {', '.join(rules)} is set to 'require approval', "
        f"but {other}. Change the rule's action, or give the {kind.noun} an "
        "approval step."
    )


def _rules_requiring_approval(codes: Iterable[tuple[str, str]]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                repr(reason.removeprefix("policy.").upper())
                for result, reason in codes
                if result == EvaluationResult.APPROVAL_REQUIRED
            }
        )
    )


def _submit(
    db: Session,
    kind: _Kind,
    *,
    scope: TenantScope,
    item_id: UUID,
    context: PolicyContext,
    actor_party_id: UUID,
    actor_reference: str,
    submitted_at: datetime,
    people: People,
    chosen_people: Mapping[str, UUID] | None,
    proof: steps.Proof | None = None,
) -> SubmissionOutcome:
    with _conflict_scope(db):
        item = _load(db, scope, kind, item_id)
        owner: UUID = getattr(item, kind.owner_column)
        card = getattr(item, "paid_by", "") == PaidBy.COMPANY_CARD.value
        if actor_party_id != owner:
            if not _for_a_leaver(db, scope, item, actor_party_id, submitted_at):
                raise NotPermitted(f"only the {kind.owner} may submit this {kind.noun}")
            item.explained_by_party_id = actor_party_id  # so no approver of it
        outcome = _submit_claim(
            db,
            scope=scope,
            **{f"{kind.noun}_id": item_id},
            context=context,
            actor_reference=actor_reference,
            submitted_at=submitted_at,
            **({} if proof is None else {"proof": proof}),
        )
        if outcome.blocked:
            return outcome
        twice = False
        if kind.noun == "claim":
            check_tax(db, scope.tenant_id, item, submitted_at)
            from dotmac_expenses.cards import same_purchase  # it imports approval

            twice = same_purchase(db, scope.tenant_id, item)
        if card:
            claim_sending.not_here(db, scope.tenant_id, "claim card spending")
        received = claim_received.of_claim(db, scope.tenant_id, item.id) is not None
        chosen = dict(chosen_people or {})
        rules = _rules_requiring_approval(
            (f.result, f.reason_code) for f in outcome.evaluations
        )
        two = second.needed(
            db,
            scope.tenant_id,
            item.total_claimed_amount,
            item.currency_code,
            company_day(db, scope.tenant_id, submitted_at),
            card=card,
        )
        # finance asks its own approver: the second is not asked here. The
        # switch is held, so a return at the same moment can't slip between.
        elsewhere = (
            two
            and not received  # never sent on
            and bool(claim_sending.paid_by(db, scope.tenant_id, lock="share"))
        )
        two = two and not elsewhere
        there = second.approver_there(db, scope.tenant_id, item.id)
        facts: dict[str, FactValue] = {
            second.FACT: two,
            second.THERE: there is not None,
            _ELSEWHERE: elsewhere,
            "amount": _total(item),
            "over_limit": outcome.approval_required,
            "approver_chosen": _APPROVER in chosen,
        }
        run = start_run(
            db,
            tenant_id=scope.tenant_id,
            declaration=kind.declaration,
            subject_id=str(item.id),
            content_digest=_digest(item),
            command=kind.declaration.commands[0],
            submitted_by=actor_party_id,
            # every declared person is named at each start; without an
            # approval from elsewhere it is the claimant once more
            own_people={kind.owner: owner, _THERE_PERSON: there or owner},
            facts=facts,
            idempotency_key=(
                f"expenses.{kind.noun}:{item.id}:{outcome.evaluation_batch_id}"
            ),
            people=people,
            line_manager_of=owner,
            chosen_people=chosen,
            title=item.reference,
            # A rule asking for approval is not answered by an earlier one.
            approval_asked=bool(rules) or twice or received,
        )
        second.check_sent(run, two, kind.noun, there=there is not None)
        item.approval_run_id = run.id
        db.flush()
        _refuse_unapproved_over_limit(kind, run, rules)
        if run.state != RunState.COMPLETED:
            return outcome
        if card or twice or received or there is not None:
            raise InvalidLifecycle(
                "card spending, and an amount also claimed with other money, need "
                "approvers: publish a process that asks them"
            )
        _apply(
            db,
            scope,
            kind,
            item,
            run,
            actor_party_id=actor_party_id,
            actor_reference=actor_reference,
            at=submitted_at,
        )
        return replace(outcome, status=item.status.value)


def _for_a_leaver(
    db: Session, scope: TenantScope, item: _Item, actor: UUID, at: datetime
) -> bool:
    """A card claim of someone who left is handed in by who explained a line of
    it, or by a card manager: the spending never just stays. A claim of their own
    money that came back to them undecided is handed in, unchanged, by whoever
    may act on another's claim: what they are owed never just stays either."""
    if not leaver_returns.has_left(db, scope.tenant_id, item.claimant_party_id, at):
        return False
    if getattr(item, "paid_by", "") != PaidBy.COMPANY_CARD.value:
        if not leaver_returns.came_back(db, scope.tenant_id, item.id):
            return False
        right = leaver_returns.KEEPER_RIGHT
    else:
        from dotmac_expenses.cards import MANAGE_RIGHT  # it imports approval

        if actor in _said_by(item):
            return True
        right = MANAGE_RIGHT
    tenant, party = db.get(Tenant, scope.tenant_id), db.get(Party, actor)
    return bool(
        tenant is not None
        and party is not None
        and authorize_party(db, tenant=tenant, party=party, code=right)
    )


def _said_by(item: _Item) -> set[UUID]:
    """Who said, for somebody else, what card money was for."""
    said = {getattr(item, "explained_by_party_id", None)}
    said.update(getattr(line, "explained_by_party_id", None) for line in item.lines)
    return {x for x in said if x is not None}


def _allowed_total(
    db: Session,
    scope: TenantScope,
    kind: _Kind,
    item_id: UUID,
    lowered: tuple[ApprovedLineAmount, ...],
) -> Money:
    """What the claim comes to with these amounts, for the approver's limit.
    The lines are checked again under the lock, where they are lowered."""
    given = {item.line_id: item.amount for item in lowered}
    rows = db.execute(
        select(
            ExpenseClaimLine.id,
            ExpenseClaimLine.claimed_amount,
            ExpenseClaimLine.approved_amount,
        ).where(
            ExpenseClaimLine.tenant_id == scope.tenant_id,
            ExpenseClaimLine.claim_id == item_id,
        )
    )
    total = sum(
        (
            given.get(line_id, claimed if approved is None else approved)
            for line_id, claimed, approved in rows
        ),
        Decimal("0"),
    )
    code = _read(db, scope, kind, item_id, "currency_code")
    return Money.of(total, currency(code))


def _vote(
    db: Session,
    kind: _Kind,
    *,
    scope: TenantScope,
    item_id: UUID,
    shown: Shown,
    vote: DecisionAction,
    context: PolicyContext,
    actor_party_id: UUID,
    actor_reference: str,
    decided_at: datetime,
    people: People,
    reason: str | None,
    on_behalf_of: UUID | None,
    approved_lines: tuple[ApprovedLineAmount, ...] = (),
) -> RunView:
    # what stands allowed, also where an earlier approver lowered it
    lowered_to = _allowed_total(db, scope, kind, item_id, approved_lines)
    with _conflict_scope(db):
        run = record_vote(
            db,
            tenant_id=scope.tenant_id,
            declaration=kind.declaration,
            subject_id=str(item_id),
            shown=shown,
            actor_id=actor_party_id,
            vote=vote,
            people=people,
            reason=reason,
            on_behalf_of=on_behalf_of,
            lowered_to=lowered_to,
        )
        item = _locked(db, scope, kind, item_id, run)
        if vote not in (DecisionAction.APPROVE, DecisionAction.REJECT):
            if claim_received.of_claim(db, scope.tenant_id, item_id) is not None:
                raise InvalidLifecycle(
                    "Reject it with the reason: they claim it again there."
                )
        if vote == DecisionAction.REJECT:
            # D-1925: paid there, it is rejected only where all was paid here
            if (
                why := claim_received.why_paid_there(db, scope.tenant_id, item_id)
            ) and not claim_received.all_double(db, scope.tenant_id, item_id):
                raise InvalidLifecycle(why)
        if vote == DecisionAction.APPROVE:
            if why := claim_received.why_ended(db, scope.tenant_id, item_id):
                raise InvalidLifecycle(why)
            if why := claim_received.why_receipt_twice(db, scope.tenant_id, item_id):
                raise InvalidLifecycle(why)
            # E3: also where the approval there does not count
            if claim_received.of_claim(db, scope.tenant_id, item_id) is not None and (
                getattr(item, kind.owner_column) in {actor_party_id, on_behalf_of}
            ):
                raise InvalidLifecycle(f"your own {kind.noun} is approved by others")
            there = second.approver_there(db, scope.tenant_id, item_id)
            if there is None and second.sent_approved(db, scope.tenant_id, run.id):
                raise InvalidLifecycle(
                    f"who approved this {kind.noun} in the other application "
                    "can't be read: nobody approves it until it can"
                )
            second.check_vote(
                run,
                second.asked_at_hand_in(db, scope.tenant_id, run.id),
                owner=getattr(item, kind.owner_column),
                actor=actor_party_id,
                on_behalf_of=on_behalf_of,
                noun=kind.noun,
                said_by=_said_by(item),
                there=there,
            )
        if approved_lines:
            if vote != DecisionAction.APPROVE:
                raise InvalidCommand("amounts are lowered when approving a claim")
            lower_claim_lines(db, claim=item, lines=approved_lines)
        # D-1925: asked after what this vote lowers
        if vote == DecisionAction.APPROVE:
            if why := claim_received.why_double(db, scope.tenant_id, item_id):
                raise InvalidLifecycle(why)
        if run.state == RunState.REJECTED:
            _reject(db, scope, kind, item, run, reason, actor_reference, decided_at)
            claim_received.note_unrecorded(db, scope.tenant_id, item_id)
            return run
        if run.state == RunState.SENT_BACK:
            _send_back(
                db,
                scope,
                kind,
                item,
                run,
                actor_party_id=actor_party_id,
                actor_reference=actor_reference,
                at=decided_at,
                people=people,
            )
            return run
        _check_limits(db, scope, kind, item, context, decided_at)
        if run.state == RunState.COMPLETED:
            _apply(
                db,
                scope,
                kind,
                item,
                run,
                actor_party_id=actor_party_id,
                actor_reference=actor_reference,
                at=decided_at,
            )
        db.flush()
        return get_run(db, tenant_id=scope.tenant_id, run_id=run.id)


def _send_back(
    db: Session,
    scope: TenantScope,
    kind: _Kind,
    item: _Item,
    run: RunView,
    *,
    actor_party_id: UUID,
    actor_reference: str,
    at: datetime,
    people: People,
) -> None:
    """Back to a draft of its maker, as an expired claim goes: what earlier
    approvers lowered is cleared, and handing it in again asks from the start."""
    _return_to_draft(
        db,
        scope=scope,
        claim=item,
        actor_reference=actor_reference,
        recorded_at=at,
        reason=f"{leaver_returns.SENT_BACK_BY_VOTE}{run.outcome_reason}",
        **_returned_on(db, scope, kind, item, run, actor_party_id, people),
    )
    # the maker who still works here is told by approvals' own message
    leaver_returns.returned(
        db,
        scope.tenant_id,
        leaver_returns.CLAIM,
        getattr(item, kind.owner_column),
        item.id,
        item.reference or "",
        f"{run.id}",
        at,
    )


def _complete(
    db: Session,
    kind: _Kind,
    *,
    scope: TenantScope,
    item_id: UUID,
    shown: Shown,
    position: int,
    context: PolicyContext,
    actor_party_id: UUID,
    actor_reference: str,
    completed_at: datetime,
    people: People,
    note: str | None,
) -> RunView:
    with _conflict_scope(db):
        run = complete_task(
            db,
            tenant_id=scope.tenant_id,
            subject_id=str(item_id),
            shown=shown,
            position=position,
            completed_by=actor_party_id,
            people=people,
            note=note,
        )
        item = _locked(db, scope, kind, item_id, run)
        if run.state == RunState.COMPLETED:
            rules = _check_limits(db, scope, kind, item, context, completed_at)
            _refuse_unapproved_over_limit(kind, run, rules)
            _apply(
                db,
                scope,
                kind,
                item,
                run,
                actor_party_id=actor_party_id,
                actor_reference=actor_reference,
                at=completed_at,
            )
        return get_run(db, tenant_id=scope.tenant_id, run_id=run.id)


def _withdraw(
    db: Session,
    kind: _Kind,
    *,
    scope: TenantScope,
    item_id: UUID,
    actor_party_id: UUID,
    actor_reference: str,
    cancelled_at: datetime,
    reason: str,
) -> _Item:
    with _conflict_scope(db):
        run_id = _run_id(db, scope, kind, item_id)
        if actor_party_id != _read(db, scope, kind, item_id, kind.owner_column):
            raise NotPermitted(f"only the {kind.owner} may cancel this {kind.noun}")
        run = get_run(db, tenant_id=scope.tenant_id, run_id=run_id)
        if run.state in (RunState.OPEN, RunState.COMPLETED):
            cancel_run(
                db,
                tenant_id=scope.tenant_id,
                run_id=run_id,
                cancelled_by=actor_party_id,
                reason=reason,
            )
        item = _load(db, scope, kind, item_id)
        if item.status != kind.submitted or item.approval_run_id != run_id:
            raise InvalidLifecycle(
                f"only a {kind.noun} waiting for approval can be withdrawn"
            )
        return _cancel_claim(
            db,
            scope=scope,
            claim=item,
            actor_reference=actor_reference,
            cancelled_at=cancelled_at,
            reason=reason,
        )


def _reconcile(
    db: Session,
    kind: _Kind,
    *,
    scope: TenantScope,
    item_id: UUID,
    context: PolicyContext,
    actor_party_id: UUID,
    actor_reference: str,
    at: datetime,
    people: People,
) -> _Item:
    with _conflict_scope(db):
        run_id = _run_id(db, scope, kind, item_id)
        if not (
            actor_party_id == _read(db, scope, kind, item_id, kind.owner_column)
            or people.holds(actor_party_id, kind.declaration.act_permission)
            or people.holds(actor_party_id, MANAGE_RUNS_PERMISSION)
        ):
            raise NotPermitted(f"you cannot act on this {kind.noun}")
        run = lock_run(db, tenant_id=scope.tenant_id, run_id=run_id)
        if run.state == RunState.OPEN:
            raise InvalidLifecycle(f"this {kind.noun} is still waiting for approval")
        item = _locked(db, scope, kind, item_id, run)
        if run.state == RunState.COMPLETED:
            rules = _check_limits(db, scope, kind, item, context, at)
            _refuse_unapproved_over_limit(kind, run, rules)
            _apply(
                db,
                scope,
                kind,
                item,
                run,
                actor_party_id=actor_party_id,
                actor_reference=actor_reference,
                at=at,
            )
        elif run.state == RunState.REJECTED:
            _reject(db, scope, kind, item, run, run.outcome_reason, actor_reference, at)
        else:
            why = f"approval {run.state}: {run.outcome_reason}"
            _return_to_draft(
                db,
                scope=scope,
                claim=item,
                actor_reference=actor_reference,
                recorded_at=at,
                reason=why,
                **_returned_on(db, scope, kind, item, run, actor_party_id, people),
            )
        return item


def _content(
    db: Session, scope: TenantScope, kind: _Kind, item_id: UUID
) -> Callable[[], str]:
    """The item's fingerprint, read when the command asks for it."""
    return lambda: _digest(_load(db, scope, kind, item_id, lock=False))


def _returned_on(
    db: Session,
    scope: TenantScope,
    kind: _Kind,
    item: _Item,
    run: RunView,
    actor: UUID,
    people: People,
) -> dict[str, Any]:
    """Sent back: on the run's ground. Ended otherwise: by whichever right let
    this person act on it."""
    if run.state == RunState.SENT_BACK:
        return {
            "proof": steps.Proof(
                run.id,
                _content(db, scope, kind, item.id),
                kind.declaration.commands[0],
                refused="sent_back",
            )
        }
    if actor == getattr(item, kind.owner_column):
        return {}
    if people.holds(actor, kind.declaration.act_permission):
        return {"right": kind.declaration.act_permission}
    return {"right": MANAGE_RUNS_PERMISSION}


def submit_claim_for_approval(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    context: PolicyContext,
    actor_party_id: UUID,
    actor_reference: str,
    submitted_at: datetime,
    people: People,
    chosen_people: Mapping[str, UUID] | None = None,
    proof: steps.Proof | None = None,
) -> SubmissionOutcome:
    """Submit a claim and start its approval process in the same transaction.

    ``actor_party_id`` is the authenticated person and must be the claimant.
    A claim over a blocking limit stays a draft and starts nothing. Where no
    approval is needed it is approved here. Approvals' own refusals
    (``ApprovalError``) pass through.
    """
    return _submit(
        db,
        _CLAIM,
        scope=scope,
        item_id=claim_id,
        context=context,
        actor_party_id=actor_party_id,
        actor_reference=actor_reference,
        submitted_at=submitted_at,
        people=people,
        chosen_people=chosen_people,
        proof=proof,
    )


def vote_on_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    shown: Shown,
    vote: DecisionAction,
    context: PolicyContext,
    actor_party_id: UUID,
    actor_reference: str,
    decided_at: datetime,
    people: People,
    reason: str | None = None,
    on_behalf_of: UUID | None = None,
    approved_lines: tuple[ApprovedLineAmount, ...] = (),
) -> RunView:
    """Approve, reject or send back a claim; the last vote applies the decision.

    The claim's rules are checked at every approving vote. Sent back, it is a
    draft of its maker again.
    """
    return _vote(
        db,
        _CLAIM,
        scope=scope,
        item_id=claim_id,
        shown=shown,
        vote=vote,
        context=context,
        actor_party_id=actor_party_id,
        actor_reference=actor_reference,
        decided_at=decided_at,
        people=people,
        reason=reason,
        on_behalf_of=on_behalf_of,
        approved_lines=approved_lines,
    )


def complete_claim_task(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    shown: Shown,
    position: int,
    context: PolicyContext,
    actor_party_id: UUID,
    actor_reference: str,
    completed_at: datetime,
    people: People,
    note: str | None = None,
) -> RunView:
    """Complete a task step of a claim's process; the last step applies it."""
    return _complete(
        db,
        _CLAIM,
        scope=scope,
        item_id=claim_id,
        shown=shown,
        position=position,
        context=context,
        actor_party_id=actor_party_id,
        actor_reference=actor_reference,
        completed_at=completed_at,
        people=people,
        note=note,
    )


def cancel_claim_approval(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    actor_party_id: UUID,
    actor_reference: str,
    cancelled_at: datetime,
    reason: str,
) -> ExpenseClaim:
    """Withdraw a claim that is waiting for approval; only its own person may."""
    return cast(
        ExpenseClaim,
        _withdraw(
            db,
            _CLAIM,
            scope=scope,
            item_id=claim_id,
            actor_party_id=actor_party_id,
            actor_reference=actor_reference,
            cancelled_at=cancelled_at,
            reason=reason,
        ),
    )


def reconcile_claim(
    db: Session,
    *,
    scope: TenantScope,
    claim_id: UUID,
    context: PolicyContext,
    actor_party_id: UUID,
    actor_reference: str,
    at: datetime,
    people: People,
) -> ExpenseClaim:
    """Bring a submitted claim into line with its finished run.

    Approved: apply it, under its limits. Rejected: reject it. Cancelled or sent
    back: return it to draft. An open run is left alone.
    """
    return cast(
        ExpenseClaim,
        _reconcile(
            db,
            _CLAIM,
            scope=scope,
            item_id=claim_id,
            context=context,
            actor_party_id=actor_party_id,
            actor_reference=actor_reference,
            at=at,
            people=people,
        ),
    )


__all__ = [
    "CLAIM_APPROVE_PERMISSION",
    "CLAIM_PROCESS",
    "CLAIM_PROCESS_CODE",
    "PROCESSES",
    "cancel_claim_approval",
    "complete_claim_task",
    "reconcile_claim",
    "submit_claim_for_approval",
    "vote_on_claim",
]

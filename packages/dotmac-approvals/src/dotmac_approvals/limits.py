"""Authority limits: how much a person or a role may approve of a process.

A process declares which of its amount facts is limited
(`ProcessDeclaration.limited_fact`). An organisation sets limits on it for a
person or a role, per item and per calendar period; `authority` holds the rules.
Every approving vote is checked under a lock, so two votes at once cannot both
fit inside what only one of them fits.

A period's use is the amounts of the items the person has approved since it
began that were not later rejected, sent back or cancelled, each item once. A
delegate's vote is checked, and counted, against the person they act for.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_approvals.authority import (
    Amount,
    LimitPeriod,
    LimitView,
    OverAuthorityLimit,
    applicable,
    check_amount,
    code_of,
    load_amount,
    shortfall,
)
from dotmac_approvals.conditions import stored_value
from dotmac_approvals.contracts import ApprovalError, DecisionAction, PermissionRefused
from dotmac_approvals.definition_checks import named_people
from dotmac_approvals.models import (
    ApprovalDecision,
    AuthorityLimit,
    ProcessRun,
    ProcessRunStep,
    ProcessSetting,
)
from dotmac_approvals.organisation_time import period_start
from dotmac_approvals.process_contracts import (
    MANAGE_LIMITS_PERMISSION,
    People,
    ProcessDeclaration,
    RunState,
    Who,
    WhoKind,
)


def set_authority_limit(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    holder: Who,
    period: LimitPeriod,
    amount: Amount,
    set_by: UUID,
    people: People,
) -> None:
    """Create or replace the one limit of this holder for this period."""
    _manage(people, set_by)
    if declaration.limited_fact is None:
        raise ApprovalError(f"{declaration.code} declares no amount to limit")
    if holder.kind not in (WhoKind.PERSON, WhoKind.ROLE):
        raise ApprovalError("a limit is for a person or a role")
    named_people(holder, people)  # refuses an unknown person or role
    period = LimitPeriod(period)
    check_amount(amount)
    currency_code = code_of(amount)
    row = _row(db, tenant_id, declaration.code, holder, period, currency_code)
    old = None if row is None else row.limit_value
    if row is None:
        row = AuthorityLimit(
            tenant_id=tenant_id,
            process_code=declaration.code,
            holder_kind=str(holder.kind),
            holder_ref=holder.ref,
            period=str(period),
            currency_code=currency_code,
            limit_value=stored_value(amount),
            set_by=set_by,
        )
        try:
            with conflict_savepoint(db):
                db.add(row)
                db.flush()
        except IntegrityError as error:
            raise ApprovalError("the limit was set by somebody else; retry") from error
    row.limit_value = stored_value(amount)
    row.set_by = set_by
    db.flush()
    _audit_change(
        db,
        tenant_id,
        set_by,
        "approvals.limit_set",
        declaration.code,
        holder,
        people,
        {
            "period": str(period),
            "currency": currency_code,
            "old": old,
            "new": row.limit_value,
        },
    )


def remove_authority_limit(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    holder: Who,
    period: LimitPeriod,
    currency_code: str,
    removed_by: UUID,
    people: People,
) -> None:
    """Remove one limit. The holder need not exist any more."""
    _manage(people, removed_by)
    row = _row(
        db, tenant_id, declaration.code, holder, LimitPeriod(period), currency_code
    )
    if row is None:
        return
    old = row.limit_value
    db.delete(row)
    db.flush()
    _audit_change(
        db,
        tenant_id,
        removed_by,
        "approvals.limit_removed",
        declaration.code,
        holder,
        people,
        {"period": str(period), "currency": currency_code, "old": old},
    )


def list_authority_limits(
    db: Session, *, tenant_id: UUID, declaration: ProcessDeclaration
) -> tuple[LimitView, ...]:
    rows = db.scalars(
        select(AuthorityLimit)
        .where(
            AuthorityLimit.tenant_id == tenant_id,
            AuthorityLimit.process_code == declaration.code,
        )
        .order_by(
            AuthorityLimit.holder_kind,
            AuthorityLimit.holder_ref,
            AuthorityLimit.period,
            AuthorityLimit.currency_code,
        )
    )
    return tuple(_view(row) for row in rows)


def approvers_without_limit(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    viewed_by: UUID,
    people: People,
) -> tuple[UUID, ...]:
    """The people who may approve this process and have no limit of their own or
    through a role."""
    _manage(people, viewed_by)
    limited: set[UUID] = set()
    for limit in list_authority_limits(
        db, tenant_id=tenant_id, declaration=declaration
    ):
        if limit.holder.kind is WhoKind.PERSON:
            limited.add(UUID(limit.holder.ref))
        else:
            limited.update(people.role_members(limit.holder.ref) or ())
    return tuple(sorted(people.holders(declaration.act_permission) - limited, key=str))


def authority_refusal(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    facts: Mapping[str, object],
    person_id: UUID,
    people: People,
    run_id: UUID | None = None,
    lock: bool = False,
    amount: Amount | None = None,
) -> str | None:
    """Why this person may not approve this item's amount, or None.

    `amount`: what is allowed where an approver lowered the item; used only
    where it is less, in the same currency.

    `facts` is the run's stored facts. With `lock`, the process's limit rows are
    held until the transaction ends, so the answer stays true while the caller
    records the vote it allows.
    """
    if declaration.limited_fact is None:
        return None
    query = (
        select(AuthorityLimit)
        .where(
            AuthorityLimit.tenant_id == tenant_id,
            AuthorityLimit.process_code == declaration.code,
        )
        .order_by(AuthorityLimit.id)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    rows = [_view(row) for row in db.scalars(query)]
    required = _limit_required(db, tenant_id, declaration)
    if not rows and not required:
        return None
    stored = facts.get(declaration.limited_fact)
    if stored is None:
        return "the item carries no amount to hold against a limit"
    item = load_amount(stored)
    if (
        amount is not None
        and code_of(amount) == code_of(item)
        and amount.amount < item.amount
    ):
        item = amount
    try:
        limits = applicable(rows, person_id, people, code_of(item))
    except OverAuthorityLimit as refused:
        return str(refused)
    if not limits:
        if required:
            return "this process needs an approver limit and they have none"
        return None
    for period, limit in sorted(limits.items()):
        spent: list[Amount] = []
        if period is not LimitPeriod.ITEM:
            since = period_start(db, tenant_id, str(period))
            spent = _approved_since(
                db, tenant_id, declaration, person_id, since, run_id
            )
        refusal = shortfall(period, limit, item, spent)
        if refusal:
            return refusal
    return None


def _manage(people: People, person_id: UUID) -> None:
    if not people.holds(person_id, MANAGE_LIMITS_PERMISSION):
        raise PermissionRefused(f"{MANAGE_LIMITS_PERMISSION} is required")


def _limit_required(
    db: Session, tenant_id: UUID, declaration: ProcessDeclaration
) -> bool:
    required = db.scalar(
        select(ProcessSetting.require_approver_limit).where(
            ProcessSetting.tenant_id == tenant_id,
            ProcessSetting.process_code == declaration.code,
        )
    )
    if required is None:
        return declaration.default_settings.require_approver_limit
    return required


def _view(row: AuthorityLimit) -> LimitView:
    return LimitView(
        Who(WhoKind(row.holder_kind), row.holder_ref),
        LimitPeriod(row.period),
        load_amount(row.limit_value),
    )


def _row(
    db: Session,
    tenant_id: UUID,
    process_code: str,
    holder: Who,
    period: LimitPeriod,
    currency_code: str,
) -> AuthorityLimit | None:
    return db.scalars(
        select(AuthorityLimit)
        .where(
            AuthorityLimit.tenant_id == tenant_id,
            AuthorityLimit.process_code == process_code,
            AuthorityLimit.holder_kind == str(holder.kind),
            AuthorityLimit.holder_ref == holder.ref,
            AuthorityLimit.period == str(period),
            AuthorityLimit.currency_code == currency_code,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()


def _approved_since(
    db: Session,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    person_id: UUID,
    since: datetime,
    excluding: UUID | None,
) -> list[Amount]:
    """The amount of each other item this person's approval counts on."""
    query = (
        select(ProcessRun.id, ProcessRun.facts)
        .join(
            ProcessRunStep,
            (ProcessRunStep.tenant_id == ProcessRun.tenant_id)
            & (ProcessRunStep.run_id == ProcessRun.id),
        )
        .join(
            ApprovalDecision,
            (ApprovalDecision.tenant_id == ProcessRunStep.tenant_id)
            & (ApprovalDecision.request_id == ProcessRunStep.request_id),
        )
        .where(
            ProcessRun.tenant_id == tenant_id,
            ProcessRun.process_code == declaration.code,
            ProcessRun.state.in_((RunState.OPEN, RunState.COMPLETED)),
            ApprovalDecision.action == str(DecisionAction.APPROVE),
            ApprovalDecision.decided_at >= since,
            (ApprovalDecision.delegated_from == person_id)
            | (
                ApprovalDecision.delegated_from.is_(None)
                & (ApprovalDecision.actor_id == person_id)
            ),
        )
    )
    items: dict[UUID, Mapping[str, object]] = dict(db.execute(query).tuples().all())
    if excluding is not None:
        items.pop(excluding, None)
    code = declaration.limited_fact or ""
    return [load_amount(facts[code]) for facts in items.values() if code in facts]


def _audit_change(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    action: str,
    process_code: str,
    holder: Who,
    people: People,
    details: dict[str, object],
) -> None:
    """Record a limit change, marked when it changes the actor's own limit."""
    own = (
        holder.ref == str(actor)
        if holder.kind is WhoKind.PERSON
        else actor in (people.role_members(holder.ref) or ())
    )
    details = {
        "holder_kind": str(holder.kind),
        "holder_ref": holder.ref,
        "own_limit": own,
        **details,
    }
    _audit(db, tenant_id, actor, action, process_code, details)
    if own:
        _audit(
            db, tenant_id, actor, "approvals.own_limit_changed", process_code, details
        )


def _audit(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    action: str,
    process_code: str,
    details: dict[str, object],
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=str(actor),
        action=action,
        entity_type="approvals.process",
        entity_id=process_code,
        details=details,
    )

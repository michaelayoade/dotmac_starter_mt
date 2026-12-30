"""A line a person has to move: money or an invoice was taken back and the run
can't tell which days are still owed. The person says from which day it is
billed again.

The day is kept as a period of no length and no price, which every reader takes
as "nothing given; the next is from here". A day already billed is refused."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.display import company_day
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.lists import ListContext, Worked
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session, aliased

from dotmac_subscriptions.cadence import invoice_period
from dotmac_subscriptions.charges import (
    _cadence_from,
    _line,
    company_midnight,
    line_state,
)
from dotmac_subscriptions.kept_on import never_stopped_for_money
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
)
from dotmac_subscriptions.money import (
    needs_period,
    refusals,
)
from dotmac_subscriptions.statuses import ENDED

BILLED_ON_EVENT: Final = "subscriptions.subscription.billed_on"
CHOOSE: Final = "waits for you: press Bill on from a day, or end the service"


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"subscriptions.{key}", default)


NOTHING_WAITS: Final = _word("bill_on.nothing", "Nothing waits here")
ALREADY_BILLED: Final = _word(
    "bill_on.billed", "Days already billed can't be billed again"
)


def waiting(
    db: Session, tenant_id: UUID, contract_id: UUID | None = None
) -> list[tuple[SubscriptionContract, SubscriptionLineCharge]]:
    """The newest period of each line left to a person, while something can
    still be billed."""
    later = aliased(SubscriptionLineCharge)
    query = (
        select(SubscriptionContract, SubscriptionLineCharge)
        .join(
            SubscriptionLineCharge,
            SubscriptionLineCharge.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.credit_left.is_(True),
            ~exists().where(
                later.tenant_id == tenant_id,
                later.contract_line_key == SubscriptionLineCharge.contract_line_key,
                later.number > SubscriptionLineCharge.number,
            ),
            or_(
                SubscriptionContract.status.not_in(ENDED),
                SubscriptionContract.end_owed.is_(True),
            ),
        )
        .order_by(SubscriptionLineCharge.credit_at)
    )
    if contract_id is not None:
        query = query.where(SubscriptionContract.id == contract_id)
    return [(contract, row) for contract, row in db.execute(query)]


def billed_until(db: Session, tenant_id: UUID, row: Any) -> tuple[date, date]:
    """``(first day of the period, first day not billed)``. Money gone back: its
    used days were billed up to the day it went back. A credit note: the period
    was given to its end. An invoice voided with no answer: nothing."""
    state = line_state(db, tenant_id, row)
    began = getattr(state, "starts_at", None) or row.starts_at or row.due_at
    starts = company_day(db, tenant_id, began)
    if state is None or state.state != "taken_back":
        return starts, starts
    given = company_day(db, tenant_id, state.ends_at or began)
    ends = row.ends_at
    if ends is None:
        version = db.get(SubscriptionContractVersion, row.contract_version_id)
        ends = invoice_period(
            cadence=_cadence_from(version), contract_start=began, index=0
        ).ends_at
    back = company_day(db, tenant_id, row.credit_at)
    return starts, max(given, min(back, company_day(db, tenant_id, ends)))


def _day(value: object) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _fixed_days(ctx: ListContext, contract: Any) -> bool:
    """Its periods have their own days; else one begins when it is paid."""
    if never_stopped_for_money(ctx.db, ctx.tenant_id, contract.id):
        return True
    try:
        return needs_period(ctx.db, ctx.tenant_id, contract.billing_account_id, ctx.now)
    except refusals():
        return False


def bill_on_preview(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    found = waiting(ctx.db, ctx.tenant_id, UUID(record_id))
    if not found:
        return Worked()
    day = _day(values.get("from_day"))
    rows = []
    for contract, row in found:
        starts, floor = billed_until(ctx.db, ctx.tenant_id, row)
        already = "Nothing"
        if floor > starts:
            already = f"{starts:%d %B %Y} to {floor - timedelta(days=1):%d %B %Y}"
        skipped = then = ""
        if day is not None and day < floor:
            then = "Not possible: already billed"
        elif day is not None:
            skipped = "None"
            if day > floor:
                skipped = f"{floor:%d %B %Y} to {day - timedelta(days=1):%d %B %Y}"
            if contract.ended_on is not None and day >= contract.ended_on:
                then = "Nothing more is billed"
            elif _fixed_days(ctx, contract):
                then = f"Billed from {day:%d %B %Y}"
            elif contract.status == "waiting":
                then = "Asked now; begins when it is paid"
            else:
                then = f"Asked on {day:%d %B %Y}; begins when it is paid"
        line = _line(
            ctx.db, ctx.tenant_id, row.contract_version_id, row.contract_line_key
        )
        rows.append(("" if line is None else line.description, already, skipped, then))
    return Worked(
        columns=("Line", "Already billed", "Never billed", "Then"), rows=tuple(rows)
    )


def bill_on(ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]) -> None:
    contract = ctx.db.scalars(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    ).one_or_none()
    day, why = _day(values.get("from_day")), str(values.get("why") or "").strip()
    found = [] if contract is None else waiting(ctx.db, ctx.tenant_id, contract_id)
    if not found or day is None or not why:
        raise ActionRefused(NOTHING_WAITS)
    if any(day < billed_until(ctx.db, ctx.tenant_id, row)[1] for _, row in found):
        raise ActionRefused(ALREADY_BILLED)
    confirm_worked()
    start = company_midnight(ctx.db, ctx.tenant_id, day)
    for _, row in found:
        row.credit_left = False
        ctx.db.add(
            SubscriptionLineCharge(
                tenant_id=ctx.tenant_id,
                contract_id=contract.id,
                contract_version_id=row.contract_version_id,
                contract_line_key=row.contract_line_key,
                number=row.number + 1,
                period_index=None,
                due_at=start,
                starts_at=start,
                ends_at=start,
                free=True,
                discounted=False,
            )
        )
    contract.not_charged = None
    if str(contract.status) in ENDED:
        contract.end_owed = True  # the run still asks what is left
    ctx.db.flush()
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=BILLED_ON_EVENT,
        entity_type="subscription",
        entity_id=str(contract.id),
        details={"from": day.isoformat(), "why": why[:400]},
    )


__all__ = [
    "BILLED_ON_EVENT",
    "CHOOSE",
    "bill_on",
    "bill_on_preview",
    "billed_until",
    "waiting",
]

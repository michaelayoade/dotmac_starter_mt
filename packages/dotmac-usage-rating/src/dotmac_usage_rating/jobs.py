"""The monthly run: work out the last closed month, then ask for its money
where the company has switched charging on. One save per service."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.display import settings_display
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_money_flows import (
    SwitchedOff,
    ask_for_charges,
    begun_with,
    charge_account,
    charge_state,
    lock_account,
    may_charge,
    still_charging,
)
from sqlalchemy import select

from dotmac_usage_rating.charges import (
    bought_charge,
    bought_key,
    charge_of,
    key_of,
    month_over,
)
from dotmac_usage_rating.models import (
    MonthState,
    RatedUsageObligation,
    TopUpState,
    UsageTopUp,
)
from dotmac_usage_rating.months import (
    BEHIND,
    OTHERS,
    final,
    keep,
    left_for_good,
    left_out,
    state_of,
    waiting,
)
from dotmac_usage_rating.periods import (
    close_period,
    closed,
    late_from,
    month_of,
    payer_port,
    use_port,
)
from dotmac_usage_rating.plans import follow_plan
from dotmac_usage_rating.settings import (
    CHARGE_FROM,
    CHARGE_USAGE,
    GRACE_DAYS,
)


def _value(db: Any, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


def _charge_from(said: str) -> date | None:
    try:
        return date.fromisoformat(said.strip())
    except ValueError:
        return None


def can_ask(db: Any, tenant_id: UUID, service_id: UUID, first: date) -> bool:
    """Whether the company charges this month's extra use: charging on for it,
    somebody pays, the month is that customer's alone and it was read."""
    since = _charge_from(str(_value(db, tenant_id, CHARGE_FROM)))
    if not (_value(db, tenant_id, CHARGE_USAGE) and since and first >= since):
        return False
    if left_for_good(db, tenant_id, service_id, month_of(first)[0]):
        return False
    if not may_charge(db, tenant_id, first):
        return False
    payers = payer_port()
    payer = payers and payers.payer(db, tenant_id, service_id)
    if payer is None or left_out(db, tenant_id, payer, month_of(first)[0]):
        return False
    port = use_port()
    if port is None or port.others_days(
        db, tenant_id, service_id, payer.customer_id, *month_of(first)
    ):
        return False
    start = port.countable_from(db, tenant_id)
    if start is not None and first < start:
        return False
    return True


def ask_month(
    ctx: ListContext, service_id: UUID, first: date, *, pressed: bool = False
) -> int:
    """Ask for a month's extra use that was not asked for yet, where the company
    charges it. How many were asked. ``pressed``: a person asks, so their right
    to issue an invoice is asked too."""
    db, tenant_id = ctx.db, ctx.tenant_id
    if not can_ask(db, tenant_id, service_id, first):
        return 0
    asked = 0
    for row in db.scalars(
        select(RatedUsageObligation).where(
            RatedUsageObligation.tenant_id == tenant_id,
            RatedUsageObligation.usage_reference.like(
                f"{service_id}:{first.isoformat()}:%"
            ),
        )
    ).all():
        if charge_state(db, tenant_id, key_of(row.id)) is not None:
            continue
        charge = charge_of(db, tenant_id, row)
        if charge is None:
            continue
        key = (
            Key("form", f"{ctx.key or 'recount'}:{row.id}")
            if pressed
            else Key("job", f"usage:{row.id}")
        )
        ask_for_charges(ctx, [charge], key)
        asked += 1
    return asked


def rate_periods(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    port = use_port()
    if port is None:
        return JobOutcome(detail="no_use", counters={})
    with sessions.transaction() as db:
        began = begun_with(db, tenant_id)  # this run charges for this switch only
        zone = settings_display(db, tenant_id).timezone
        grace = int(_value(db, tenant_id, GRACE_DAYS))
        services = port.services(db, tenant_id)
        # the list is kept only while the company charges by use
        since = _charge_from(str(_value(db, tenant_id, CHARGE_FROM)))
        listed = bool(_value(db, tenant_id, CHARGE_USAGE) and since)
        left_out = final(db, tenant_id)
        by_itself = late_from(db, tenant_id, now.astimezone(zone).date())
    first, last = month_of(now.astimezone(zone).date().replace(day=1) - timedelta(1))
    if not closed(last, now, zone, grace):
        first, last = month_of(first - timedelta(1))
    counted: dict[str, int] = {
        "rated": 0,
        "asked": 0,
        "needs_credit": 0,
        "credited": 0,
        "differs": 0,
        "two_customers": 0,
        "failed": 0,
    }
    codes: set[str] = set()
    wanted = [(service_id, first) for service_id in services]
    taken = set(wanted)
    if listed:
        assert since is not None
        with sessions.transaction() as db:
            for each in waiting(db, tenant_id, since, first):
                if each not in taken:
                    wanted.append(each)
                    taken.add(each)
    for service_id, month in wanted:
        if (service_id, month) in left_out:
            continue
        keeps = listed and since is not None and month >= since
        try:
            with sessions.transaction() as db:
                answer = close_period(
                    db,
                    scope=TenantScope(tenant_id),
                    service_id=service_id,
                    first=month,
                    zone=zone,
                    now=now,
                    grace_days=grace,
                )
                if answer.status in counted:
                    counted[answer.status] += 1
                late = month < by_itself
                if not late:
                    asked = ask_month(
                        ListContext(
                            db=db,
                            tenant_id=tenant_id,
                            actor=None,
                            actor_id=job,
                            now=now,
                            permissions=frozenset(),
                            # the organisation's own run; no right comes with it
                            audience=STAFF,
                        ),
                        service_id,
                        month,
                    )
                else:
                    asked = 0
                if keeps:
                    state = state_of(db, tenant_id, service_id, month, answer.status)
                    if late and state == MonthState.not_asked:
                        state = MonthState.waits_for_press
                    said = {"elsewhere": OTHERS, "behind": BEHIND}
                    detail = said.get(answer.status, "")
                    keep(db, tenant_id, service_id, month, state, detail)
                if asked:
                    still_charging(db, tenant_id, began)
        except SwitchedOff:  # nothing of this month is saved
            continue
        except Exception as error:  # listed; the other services are done
            counted["failed"] += 1
            code = str(getattr(error, "code", type(error).__name__))
            codes.add(code)
            if keeps:
                with sessions.transaction() as db:
                    keep(db, tenant_id, service_id, month, MonthState.failed, code)
        else:
            counted["asked"] += asked
    return JobOutcome(detail=" ".join(sorted(codes)) or None, counters=counted)


def _from_plans(
    sessions: Any,
    tenant_id: UUID,
    now: datetime,
    counted: dict[str, int],
    codes: set[str],
) -> None:
    payers = payer_port()
    if payers is None:
        return
    with sessions.transaction() as db:
        zone = settings_display(db, tenant_id).timezone
        today = now.astimezone(zone).date()
        planned = payers.planned(db, tenant_id)
    for service_id, customer_id, plan_id in planned:
        try:
            with sessions.transaction() as db:
                if follow_plan(
                    db,
                    tenant_id=tenant_id,
                    service_id=service_id,
                    customer_id=customer_id,
                    plan_id=plan_id,
                    today=today,
                    zone=zone,
                ):
                    counted["allowances"] += 1
        except Exception as error:  # listed; the others are done
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))


def settle_orders(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Ask for bought data and make it usable once it is paid (who pays ahead) or
    invoiced (billed after use). One save each."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    job = running_job()
    if job is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    counted = {"allowances": 0, "usable": 0, "failed": 0}
    codes: set[str] = set()
    _from_plans(sessions, tenant_id, now, counted, codes)
    with sessions.transaction() as db:
        began = begun_with(db, tenant_id)
        orders = list(
            db.scalars(
                select(UsageTopUp.id).where(
                    UsageTopUp.tenant_id == tenant_id,
                    UsageTopUp.state == TopUpState.ordered,
                )
            )
        )
    for record_id in orders:
        try:
            with sessions.transaction() as db:
                ctx = ListContext(
                    db=db,
                    tenant_id=tenant_id,
                    actor=None,
                    actor_id=job,
                    now=now,
                    permissions=frozenset(),
                    audience=STAFF,
                )
                order = db.get(UsageTopUp, record_id, with_for_update=True)
                if order is None or order.state != TopUpState.ordered:
                    continue
                zone = settings_display(db, tenant_id).timezone
                order.period_start = month_of(order.ordered_at.astimezone(zone).date())[
                    0
                ]
                payers = payer_port()
                payer = payers and payers.payer(db, tenant_id, order.service_id)
                key = bought_key(order.id)
                answer = charge_state(db, tenant_id, key)
                # "invoiced" is said only of a charge billed after use, whatever
                # the account's terms are by now (D-1915), and with no payer
                # left too (D-1906)
                enough = ("paid", "invoiced")
                # before anything about charging: what came in time counts, and
                # what did not is never charged
                if month_over(db, tenant_id, order):
                    # no money lands while it is decided: held is the account
                    # the charge stands on, not who pays for the service now.
                    # Nothing asked, nothing to pay.
                    account = charge_account(db, tenant_id, key)
                    if account is not None:
                        lock_account(db, tenant_id, account)
                        answer = charge_state(db, tenant_id, key)
                    if answer is None or answer.state in ("waiting", "withdrawn"):
                        order.state = TopUpState.lapsed
                        continue
                if answer is not None and answer.state in enough:
                    order.state = TopUpState.usable
                    counted["usable"] += 1
                    continue
                if not _value(db, tenant_id, CHARGE_USAGE):
                    continue
                if not may_charge(
                    db, tenant_id, order.ordered_at.astimezone(zone).date()
                ):
                    continue
                if payer is None:
                    continue
                if answer is None:
                    charge = bought_charge(db, tenant_id, order)
                    if charge is None:
                        continue
                    ask_for_charges(ctx, [charge], Key("job", f"data:{order.id}"))
                    still_charging(db, tenant_id, began)
                    answer = charge_state(db, tenant_id, key)
                if answer is not None and answer.state in enough:
                    order.state = TopUpState.usable
                    counted["usable"] += 1
        except SwitchedOff:  # the order waits, as while off
            continue
        except Exception as error:  # listed; the others are done
            counted["failed"] += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    return JobOutcome(detail=" ".join(sorted(codes)) or None, counters=counted)


__all__ = ["rate_periods", "settle_orders"]

"""Making an allowance and deciding a credit. The framework draws them."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_billing import BillingError
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_day, settings_display
from dotmac_kernel.doctype import Use
from dotmac_kernel.doctype_resource import ActionField, action, resource
from dotmac_kernel.errors import ConflictError
from dotmac_kernel.lists import ActionRefused, ListContext, TabSpec, Worked
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_usage_rating import definitions as _definitions
from dotmac_usage_rating.credits import (
    NotInvoiced,
    Shown,
    give,
    give_back,
    hold,
    settled_at,
    shown,
    still_due,
    voided,
    would_credit,
)
from dotmac_usage_rating.jobs import ask_month
from dotmac_usage_rating.models import (
    CreditState,
    MonthState,
    PlanAllowance,
    RatedUsageObligation,
    RatingRule,
    UsageAllowance,
    UsageCredit,
    UsageMonth,
    UsageTopUp,
)
from dotmac_usage_rating.month_use import (
    left_column,
    used_column,
    words_column,
)
from dotmac_usage_rating.months import keep, owed, state_of
from dotmac_usage_rating.periods import (
    AFTER_THEM,
    DAYS_ALONE,
    behind,
    close_period,
    customer_of,
    difference,
    differences,
    month_of,
    payer_port,
    rated_for,
    settled_months,
    use_port,
    worked,
)
from dotmac_usage_rating.plans import price_at
from dotmac_usage_rating.settings import GRACE_DAYS, PRICE_BACKDATED
from dotmac_usage_rating.unreadable import ByHand, NotSettled, assign, set_aside


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"usage_rating.{key}", default)


_NO_PLAN = _word("no_plan", "There is no such plan or price")

_NOT_WAITING = _word("not_waiting", "This credit isn't waiting for approval")

_COUNT_MOVED = _word(
    "count_moved",
    'Nothing changed: the count no longer says this credit. Use "Credit the '
    'difference", or refuse it',
)
_NOT_INVOICED = _word(
    "not_invoiced_yet",
    "Nothing changed: this use is not invoiced yet. Press again when it is",
)
_NOT_GIVEN = _word(
    "credit_not_given", "Nothing changed: billing refused the credit note"
)
_BUSY = _word("busy", "Somebody else is changing this. Press again")

_BAD_PRICE = _word("bad_price", "The price, currency or code isn't usable")
_TWICE = _word("twice", "There is already one from that moment")
_PAST = _word("past", "It can't start in the past")


def _not_past(ctx: Any, day: date) -> None:
    allowed = resolve_value(
        ctx.db, PRICE_BACKDATED.domain, PRICE_BACKDATED.key, tenant_id=ctx.tenant_id
    )
    if not allowed and day < company_day(ctx.db, ctx.tenant_id, datetime.now(UTC)):
        raise ActionRefused(_PAST)


def _new_plan(ctx: Any, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    port = payer_port()
    code = str(values.get("plan_code") or "").strip()
    plan_id = None if port is None else port.plan_id(ctx.db, ctx.tenant_id, code)
    price = str(values.get("price_code") or "").strip()
    day = date.fromisoformat(str(values.get("effective_from")))
    if (
        plan_id is None
        or price_at(
            ctx.db,
            ctx.tenant_id,
            price,
            day,
            settings_display(ctx.db, ctx.tenant_id).timezone,
        )
        is None
    ):
        raise ActionRefused(_NO_PLAN)
    _not_past(ctx, day)
    most = values.get("most_extra_bytes")
    if int(values.get("included_bytes") or 0) < 0 or (
        most not in (None, "") and int(most) < 0
    ):
        raise ActionRefused(_BAD_PRICE)
    ctx.db.add(
        PlanAllowance(
            id=record_id,
            tenant_id=ctx.tenant_id,
            plan_id=plan_id,
            plan_code=code,
            included_bytes=int(values.get("included_bytes") or 0),
            most_extra_bytes=None if most in (None, "") else int(most),
            price_code=price,
            effective_from=day,
        )
    )
    ctx.db.flush()
    return record_id


def _new_price(ctx: Any, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    said = datetime.fromisoformat(str(values.get("effective_from")))
    # a day or time typed without a zone is the company's
    moment = (
        said
        if said.tzinfo
        else said.replace(tzinfo=settings_display(ctx.db, ctx.tenant_id).timezone)
    )
    code = str(values.get("code") or "").strip()
    currency = str(values.get("currency") or "").strip().upper()
    price = Decimal(str(values.get("unit_price") or "0"))
    if not code or len(currency) != 3 or not currency.isalpha() or not price > 0:
        raise ActionRefused(_BAD_PRICE)
    _not_past(ctx, said.date())
    if ctx.db.scalar(
        select(RatingRule.id).where(
            RatingRule.tenant_id == ctx.tenant_id,
            RatingRule.code == code,
            RatingRule.effective_from == moment,
        )
    ):
        raise ActionRefused(_TWICE)
    ctx.db.add(
        RatingRule(
            id=record_id,
            tenant_id=ctx.tenant_id,
            code=code,
            meter_code="data",
            unit="GB",
            unit_price=price,
            currency=currency,
            effective_from=moment,
        )
    )
    ctx.db.flush()
    return record_id


_NOTHING_DIFFERS = _word("nothing_differs", "Nothing differs from what was invoiced")


_ONLY_LOWER = _word(
    "only_lower",
    "A settled month is never charged more: only a lower count can be credited",
)
_CANT_ASK = _word(
    "cant_ask",
    "The extra use can't be charged: charging is off, the account is prepaid "
    "and left out, nobody pays, or another customer used the month",
)


def _others_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    out: dict[Any, str] = {}
    port = use_port()
    if port is None:
        return out
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    since = month_of(today - timedelta(days=365))[0]
    for row in db.scalars(select(UsageAllowance).where(UsageAllowance.id.in_(ids))):
        days = port.others_days(
            db, row.tenant_id, row.service_id, row.customer_id, since, today
        )
        if days:
            out[row.id] = ", ".join(sorted({f"{day:%Y-%m}" for day in days}))
    return out


def _differs_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    out: dict[Any, str] = {}
    for row in db.scalars(select(UsageAllowance).where(UsageAllowance.id.in_(ids))):
        found = differences(db, row.tenant_id, row.service_id)
        if found:
            out[row.id] = ", ".join(
                f"{first:%Y-%m} {_differing(rated, extra)}"
                for first, rated, extra in found
            )
    return out


def _differing(stands: Decimal, counted: Decimal | str) -> str:
    if isinstance(counted, str):
        return f"can't be worked out: {counted}"
    return f"{counted - stands:+.2f} GB"


def _month_differs_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    out: dict[Any, str] = {}
    settled: dict[UUID, set[date]] = {}
    for row in db.scalars(select(UsageMonth).where(UsageMonth.id.in_(ids))):
        if row.service_id is None:
            continue
        if row.service_id not in settled:
            settled[row.service_id] = settled_months(db, row.tenant_id, row.service_id)
        found = difference(
            db,
            row.tenant_id,
            row.service_id,
            row.period_start,
            settled[row.service_id],
        )
        if found:
            out[row.id] = _differing(found[1], found[2])
    return out


def _unread_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    out: dict[Any, str] = {}
    port = use_port()
    if port is None:
        return out
    for row in db.scalars(select(UsageMonth).where(UsageMonth.id.in_(ids))):
        if row.service_id is None:
            continue
        days = port.unread_days(
            db, row.tenant_id, row.service_id, *month_of(row.period_start)
        )
        if days:
            out[row.id] = ", ".join(day.isoformat() for day in days)
    return out


#: What the page showed last in this save, for the press to give from.
_SEEN: Final = "usage_rating.seen_credit"


def _difference_shown(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    db, tenant_id = ctx.db, ctx.tenant_id
    row = db.get(UsageAllowance, UUID(str(record_id)))
    found = [] if row is None else differences(db, tenant_id, row.service_id)
    if not found:
        raise ActionRefused(_NOTHING_DIFFERS)
    assert row is not None
    zone = settings_display(db, tenant_id).timezone
    lines: list[tuple[str, ...]] = []
    seen: list[tuple[date, Decimal | str, list[Shown]]] = []
    for first, stands, counted in found:
        head = (f"{first:%Y-%m}", _exact(stands), _exact(counted))
        # a settled month is never rated higher, and one that can't be worked
        # out can't be credited: both stay shown
        each = (
            []
            if isinstance(counted, str)
            or counted >= stands
            or behind(db, tenant_id, row.service_id, first, zone)
            else would_credit(db, tenant_id, row.service_id, first, stands, counted)
        )
        lines += [(*head, *_cells(one)) for one in each]
        if not each:
            lines.append((*head, "", "no credit", "", "", ""))
        seen.append((first, counted, each))
    db.info[_SEEN] = seen
    return Worked(
        columns=_SHOWN,
        rows=tuple(lines),
        totals=_totals([one for _, _, each in seen for one in each]),
    )


_SHOWN: Final = (
    "Month",
    "Invoiced for, GB",
    "Counted now, GB",
    "This credit, GB",
    "Invoice",
    "Credited before",
    "Net",
    "VAT",
)


def _exact(gigabytes: Decimal | str) -> str:
    """Every figure that is kept, without rounding."""
    if isinstance(gigabytes, str):
        return gigabytes
    return f"{gigabytes.normalize():f}"


def _cells(one: Shown) -> tuple[str, ...]:
    return (
        _exact(one.gigabytes),
        one.invoice,
        *(
            "" if amount is None else f"{one.currency} {amount}"
            for amount in (one.before, one.net, one.vat)
        ),
    )


def _totals(said: list[Shown]) -> tuple[tuple[str, Decimal], ...]:
    found: dict[str, Decimal] = {}
    for one in said:
        for label, amount in (("Net", one.net), ("VAT", one.vat)):
            if amount is not None:
                key = f"{label}, {one.currency}"
                found[key] = found.get(key, Decimal(0)) + amount
    return tuple(found.items())


def _hold_of(model: Any) -> Any:
    """The action's ``first``: everything locked in one order before the pressed
    row's own version is read and locked."""

    def first(ctx: ListContext, record_id: str) -> None:
        row = ctx.db.get(model, UUID(str(record_id)))
        if row is None:
            return
        try:
            hold(ctx, row.service_id)
        except ConflictError:
            raise ActionRefused(_BUSY) from None

    return first


def _give(ctx: Any, row: UsageCredit) -> None:
    try:
        give(ctx, row)
    except NotInvoiced:
        raise ActionRefused(_NOT_INVOICED) from None
    except BillingError:
        raise ActionRefused(_NOT_GIVEN) from None


def _settle(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    """The credit of the months shown, by a person, from what was shown: nothing
    is counted again after they confirmed it."""
    db, tenant_id = ctx.db, ctx.tenant_id
    row = db.get(UsageAllowance, UUID(str(record_id)))
    db.info.pop(_SEEN, None)
    confirm_worked()
    if row is None:
        raise ActionRefused(_NOTHING_DIFFERS)
    if _SEEN not in db.info:  # pressed by a road that shows no page
        _difference_shown(ctx, record_id, values)
    later = done = False
    for first, counted, parts in db.info.pop(_SEEN):
        if not parts:
            continue
        if any(one.later for one in parts):
            later = True
            continue
        done = True
        give_back(
            db,
            tenant_id=tenant_id,
            service_id=row.service_id,
            customer_id=customer_of(db, tenant_id, row.service_id, first)
            or row.customer_id,
            first=first,
            rated=rated_for(db, tenant_id, row.service_id, first)[0],
            extra=counted,
            now=ctx.now,
            said_by=ctx.actor_id,
        )
        # what was just made: every older waiting one of the month was withdrawn
        for credit in db.scalars(
            select(UsageCredit)
            .where(
                UsageCredit.tenant_id == tenant_id,
                UsageCredit.service_id == row.service_id,
                UsageCredit.period_start == first,
                UsageCredit.state == CreditState.waiting,
            )
            .order_by(UsageCredit.obligation_id)
        ).all():
            _give(ctx, credit)
    if not done:
        raise ActionRefused(_NOT_INVOICED if later else _ONLY_LOWER)


ALLOWANCE = resource(
    UsageAllowance,
    changes=False,
    actions=(
        action(
            "settle_difference",
            _word("settle_difference", "Credit the difference"),
            _definitions.APPROVE,
            _settle,
            confirm=_word("settle_difference.confirm", "Credit the difference?"),
            works_out=_difference_shown,
            first=_hold_of(UsageAllowance),
            unavailable=_NOTHING_DIFFERS,
            refusals=(
                _NOTHING_DIFFERS,
                _ONLY_LOWER,
                _NOT_INVOICED,
                _NOT_GIVEN,
                _BUSY,
            ),
        ),
    ),
    computed=(
        computed(
            "this_month_words",
            "This month",
            words_column,
            label_id="usage_rating.pages.this_month_words",
            uses=Use.LIST | Use.PAGE,
        ),
        computed(
            "used_this_month",
            "Used this month",
            used_column,
            label_id="usage_rating.pages.used_this_month",
            uses=Use.LIST | Use.PAGE,
        ),
        computed(
            "left_this_month",
            "Left this month",
            left_column,
            label_id="usage_rating.pages.left_this_month",
            uses=Use.LIST | Use.PAGE,
        ),
        computed(
            "another_customers_use",
            "Months with another customer's use",
            _others_column,
            label_id="usage_rating.pages.another_customers_use",
            uses=Use.LIST | Use.PAGE,
        ),
        computed(
            "differs_from_invoiced",
            "Differs from what was invoiced",
            _differs_column,
            label_id="usage_rating.pages.differs_from_invoiced",
            uses=Use.LIST | Use.PAGE,
        ),
    ),
)
PLAN = resource(
    PlanAllowance,
    create=_new_plan,
    changes=False,
    refusals=(_NO_PLAN, _BAD_PRICE, _PAST),
)
PRICE = resource(
    RatingRule,
    create=_new_price,
    changes=False,
    refusals=(_BAD_PRICE, _PAST, _TWICE),
)
BOUGHT = resource(UsageTopUp, changes=False)

_NOT_SETTLED = _word(
    "not_settled",
    "Nothing changed: this use waits for nothing, or that month of that "
    "service is already settled",
)
_BY_HAND = _word(
    "by_hand",
    "Nothing changed: this month can't be charged by a press here. Put it on an "
    'invoice by hand and choose "Do not charge"',
)


def _assign(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    try:
        assign(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            use_id=UUID(str(record_id)),
            service_id=UUID(str(values.get("service"))),
            month=date.fromisoformat(str(values.get("month"))),
        )
    except ByHand:
        raise ActionRefused(_BY_HAND) from None
    except ValueError:
        raise ActionRefused(_NOT_SETTLED) from None


def _set_aside(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    try:
        set_aside(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            use_id=UUID(str(record_id)),
            why=str(values.get("why") or ""),
        )
    except NotSettled:
        raise ActionRefused(_NOT_SETTLED) from None


RATED = resource(
    RatedUsageObligation,
    changes=False,
    actions=(
        action(
            "assign",
            _word("assign", "It is this service"),
            "usage_rating.rated_usage.change",
            _assign,
            needs_module="services",
            ask=(
                ActionField(
                    name="service",
                    label=_word("ask.service", "Service"),
                    kind="record",
                    record="services.service",
                    required=True,
                ),
                ActionField(
                    name="month",
                    label=_word("ask.month", "Month used"),
                    kind="date",
                    required=True,
                    value_type="date",
                ),
            ),
            unavailable=_NOT_SETTLED,
            refusals=(_NOT_SETTLED, _BY_HAND),
        ),
        action(
            "set_aside",
            _word("set_aside", "Do not charge"),
            "usage_rating.rated_usage.change",
            _set_aside,
            ask=(
                ActionField(
                    name="why", label=_word("ask.why", "Reason"), required=True
                ),
            ),
            confirm=_word("set_aside.confirm", "Never charge this use?"),
            unavailable=_NOT_SETTLED,
            refusals=(_NOT_SETTLED,),
        ),
    ),
)


def _state_now(ctx: ListContext, credit_id: str) -> Mapping[str, str]:
    row = ctx.db.get(UsageCredit, UUID(str(credit_id)))
    return {"seen": "" if row is None else row.state.value}


def _refuse_now(ctx: ListContext, credit_id: str) -> Mapping[str, str]:
    # the reason is typed: a waiting credit has none stored
    return {**_state_now(ctx, credit_id), "why": ""}


def _month_now(ctx: ListContext, row: UsageCredit) -> Any:
    """The month's difference as counted now; refused where the month's waiting
    credits are no longer what is due back. A month from before the upgrade has
    no count to compare with: it must only still stand at this much."""
    db, tenant_id, service_id = ctx.db, ctx.tenant_id, row.service_id
    port = use_port()
    start = None if port is None else port.countable_from(db, tenant_id)
    if start is not None and row.period_start < start:
        rated = rated_for(db, tenant_id, service_id, row.period_start)[0]
        stands = settled_at(db, tenant_id, service_id, row.period_start, rated)
        if stands < row.gigabytes:
            raise ActionRefused(_COUNT_MOVED)
        return row.period_start, stands, "counted before the upgrade"
    found = difference(
        db,
        tenant_id,
        service_id,
        row.period_start,
        settled_months(db, tenant_id, service_id),
    )
    if found is None or isinstance(found[2], str):
        raise ActionRefused(_COUNT_MOVED)
    if not still_due(db, tenant_id, service_id, *found):
        raise ActionRefused(_COUNT_MOVED)
    return found


def _credit_shown(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    row = ctx.db.get(UsageCredit, UUID(str(record_id)))
    obligation = (
        None if row is None else ctx.db.get(RatedUsageObligation, row.obligation_id)
    )
    if row is None or obligation is None or row.state != CreditState.waiting:
        raise ActionRefused(_NOT_WAITING)
    month, stands, counted = _month_now(ctx, row)
    one = shown(ctx.db, ctx.tenant_id, obligation, row.gigabytes)
    head = (f"{month:%Y-%m}", _exact(stands), _exact(counted))
    return Worked(columns=_SHOWN, rows=((*head, *_cells(one)),), totals=_totals([one]))


def _approve(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(UsageCredit, UUID(str(record_id)))
    if row is not None:
        # read again, behind the locks: the page read it before them
        ctx.db.refresh(row)
    if row is None or row.state != CreditState.waiting:
        raise ActionRefused(_NOT_WAITING)
    _month_now(ctx, row)
    confirm_worked()
    _give(ctx, row)


def _refuse_credit(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(UsageCredit, UUID(str(record_id)), with_for_update=True)
    reason = str(values.get("why") or "").strip()
    if row is None or row.state != CreditState.waiting or not reason:
        raise ActionRefused(_NOT_WAITING)
    row.state = CreditState.refused
    row.refused_reason = reason[:255]
    row.decided_by = ctx.actor_id


def _voided_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    where = UsageCredit.id.in_(ids)
    tenants = db.scalars(select(UsageCredit.tenant_id).where(where).distinct())
    return {
        credit_id: "Its credit note was voided"
        for tenant_id in tenants.all()
        for credit_id in voided(db, tenant_id, where)
    }


CREDIT = resource(
    UsageCredit,
    changes=False,
    actions=(
        action(
            "approve",
            _word("approve", "Approve the credit"),
            _definitions.APPROVE,
            _approve,
            ask=(ActionField(name="seen", label=_word("field.seen", "Status")),),
            now=_state_now,
            works_out=_credit_shown,
            first=_hold_of(UsageCredit),
            unavailable=_NOT_WAITING,
            refusals=(
                _NOT_WAITING,
                _COUNT_MOVED,
                _NOT_INVOICED,
                _NOT_GIVEN,
                _BUSY,
            ),
        ),
        action(
            "refuse",
            _word("refuse", "Refuse the credit"),
            _definitions.APPROVE,
            _refuse_credit,
            ask=(
                ActionField(name="why", label=_word("field.why", "Why"), required=True),
                ActionField(name="seen", label=_word("field.seen", "Status")),
            ),
            now=_refuse_now,
            unavailable=_NOT_WAITING,
            refusals=(_NOT_WAITING,),
        ),
    ),
    computed=(
        computed(
            "credit_note_voided",
            "Credit note",
            _voided_column,
            label_id="usage_rating.pages.credit_note_voided",
            uses=Use.LIST | Use.PAGE,
        ),
    ),
)
_NOT_WAITING_MONTH = _word(
    "not_waiting_month", "This month isn't waiting to be charged"
)


def _waiting_month(ctx: ListContext, record_id: str) -> UsageMonth:
    row = ctx.db.get(UsageMonth, UUID(str(record_id)))
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.service_id is None
        or row.state != MonthState.waits_for_press
    ):
        raise ActionRefused(_NOT_WAITING_MONTH)
    return row


def _month_shown(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    row = _waiting_month(ctx, record_id)
    assert row.service_id is not None
    due = owed(ctx.db, ctx.tenant_id, row.service_id, row.period_start)
    if not due:
        raise ActionRefused(_NOT_WAITING_MONTH)
    return Worked(
        columns=("Month", "Extra, GB", "Amount before tax", "Currency"),
        rows=tuple(
            (
                f"{row.period_start:%Y-%m}",
                f"{rated.quantity:.2f}",
                f"{left:.2f}",
                rated.currency,
            )
            for rated, left in due
        ),
    )


def _charge_month(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    """A month too old for the run, charged by a person who saw the amount."""
    row = _waiting_month(ctx, record_id)
    # two presses at once: the second waits, then finds it no longer waiting
    ctx.db.refresh(row, with_for_update=True)
    if row.state != MonthState.waits_for_press:
        raise ActionRefused(_NOT_WAITING_MONTH)
    confirm_worked()
    assert row.service_id is not None
    if not ask_month(ctx, row.service_id, row.period_start, pressed=True):
        raise ActionRefused(_CANT_ASK)
    keep(ctx.db, ctx.tenant_id, row.service_id, row.period_start, MonthState.charged)


_NOT_SPLIT = _word("not_split", "This month has no two figures to choose between")


def _split_month(ctx: ListContext, record_id: str) -> UsageMonth:
    row = ctx.db.get(UsageMonth, UUID(str(record_id)))
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.service_id is None
        or row.state != MonthState.part_month
    ):
        raise ActionRefused(_NOT_SPLIT)
    return row


def _split_shown(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    """Both figures, whichever is being chosen."""
    row = _split_month(ctx, record_id)
    assert row.service_id is not None
    rows = []
    for choice, words in (
        (AFTER_THEM, "Included data used by the earlier days first"),
        (DAYS_ALONE, "Included data whole for the days charged here"),
    ):
        found = worked(
            ctx.db,
            ctx.tenant_id,
            row.service_id,
            row.period_start,
            lock=False,
            choice=choice,
        )
        if isinstance(found, str):
            raise ActionRefused(_NOT_SPLIT)
        _, rule, extra = found
        amount = (extra * rule.unit_price).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        rows.append((words, f"{extra:.2f}", f"{amount:.2f}", rule.currency))
    return Worked(
        columns=("How", "Extra, GB", "Amount before tax", "Currency"),
        rows=tuple(rows),
    )


def _choose_split(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    """A person says which figure: kept, rated and asked where it is charged."""
    row = _split_month(ctx, record_id)
    ctx.db.refresh(row, with_for_update=True)
    choice = str(values.get("how") or "")
    if row.state != MonthState.part_month or choice not in (AFTER_THEM, DAYS_ALONE):
        raise ActionRefused(_NOT_SPLIT)
    confirm_worked()
    assert row.service_id is not None
    row.part_month_choice = choice
    ctx.db.flush()
    grace = int(
        resolve_value(
            ctx.db, GRACE_DAYS.domain, GRACE_DAYS.key, tenant_id=ctx.tenant_id
        )
    )
    answer = close_period(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        service_id=row.service_id,
        first=row.period_start,
        zone=settings_display(ctx.db, ctx.tenant_id).timezone,
        now=datetime.now(UTC),
        grace_days=grace,
    )
    ask_month(ctx, row.service_id, row.period_start, pressed=True)
    state = state_of(
        ctx.db, ctx.tenant_id, row.service_id, row.period_start, answer.status
    )
    keep(ctx.db, ctx.tenant_id, row.service_id, row.period_start, state)


def _split(record: Mapping[str, Any]) -> bool:
    said = record.get("state")
    return str(getattr(said, "value", said)) == MonthState.part_month.value


def _waits(record: Mapping[str, Any]) -> bool:
    said = record.get("state")
    return str(getattr(said, "value", said)) == MonthState.waits_for_press.value


MONTH = resource(
    UsageMonth,
    changes=False,
    computed=(
        computed(
            "days_not_read",
            "Days not read",
            _unread_column,
            label_id="usage_rating.pages.days_not_read",
            uses=Use.LIST | Use.PAGE,
        ),
        computed(
            "differs",
            "Differs",
            _month_differs_column,
            label_id="usage_rating.pages.month_differs",
            uses=Use.LIST | Use.PAGE,
        ),
    ),
    actions=(
        action(
            "charge_month",
            _word("charge_month", "Charge this month"),
            _definitions.APPROVE,
            _charge_month,
            confirm=_word("charge_month.confirm", "Charge this month?"),
            works_out=_month_shown,
            applies_to=_waits,
            unavailable=_NOT_WAITING_MONTH,
            refusals=(_NOT_WAITING_MONTH, _CANT_ASK),
        ),
        action(
            "split_month",
            _word("split_month", "Say how the split month counts"),
            _definitions.APPROVE,
            _choose_split,
            ask=(
                ActionField(
                    "how",
                    _word("field.how", "How"),
                    "select",
                    required=True,
                    options=(
                        (AFTER_THEM, _word("how.after", "Earlier days first")),
                        (DAYS_ALONE, _word("how.alone", "Whole for these days")),
                    ),
                ),
            ),
            confirm=_word("split_month.confirm", "Charge this figure?"),
            works_out=_split_shown,
            applies_to=_split,
            unavailable=_NOT_SPLIT,
            refusals=(_NOT_SPLIT,),
        ),
    ),
    tabs=(
        TabSpec(
            "uncharged",
            _word("tab.uncharged", "Not charged"),
            {"uncharged": "true"},
            opens=True,
        ),
        TabSpec("all", _word("tab.all", "All")),
    ),
)
RESOURCES = (ALLOWANCE, PLAN, PRICE, BOUGHT, CREDIT, MONTH, RATED)

__all__ = ["ALLOWANCE", "BOUGHT", "CREDIT", "PLAN", "PRICE", "RESOURCES"]

"""The one way extra use is written out as a charge of kind ``usage``."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_billing import DocumentsRefused
from dotmac_kernel.display import load_display
from dotmac_kernel.money import Money, currency
from dotmac_money_flows import (
    NO_LINE_VERSION,
    ChargeSource,
    ChargeV1,
    FundedChargeRefused,
    RatedChargeKeyV1,
    WouldAsk,
    charge_state,
    no_line_ref,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_usage_rating.credits import (
    SOURCE_KIND,
    SOURCE_SYSTEM,
    key_of,
    not_asked,
    not_charged,
    settled_at,
)
from dotmac_usage_rating.models import (
    RatedUsageObligation,
    TopUpState,
    UsageTopUp,
)
from dotmac_usage_rating.months import final, left_out
from dotmac_usage_rating.periods import (
    late_from,
    month_of,
    payer_port,
    rated_for,
    worked,
)

BOUGHT_KIND: Final = "usage_rating.bought_data"


def _day(db: Session, tenant_id: UUID, when: date | datetime) -> date:
    """The company's day of ``when``."""
    if not isinstance(when, datetime):
        return when
    zone = ZoneInfo(str(load_display(db, tenant_id).timezone))
    return when.astimezone(zone).date()


def _month(
    db: Session, tenant_id: UUID, when: date | datetime
) -> tuple[datetime, datetime]:
    """The company's month that holds ``when``."""
    zone = ZoneInfo(str(load_display(db, tenant_id).timezone))
    if isinstance(when, datetime):
        when = when.astimezone(zone).date()
    first = when.replace(day=1)
    after = (first + timedelta(days=32)).replace(day=1)
    return datetime.combine(first, time(), zone), datetime.combine(after, time(), zone)


def _used_on(row: RatedUsageObligation) -> date | datetime:
    """The first day of the month as the reference says it, whatever the
    company's time zone is by now; else the stored moment."""
    try:
        return date.fromisoformat(row.usage_reference.split(":")[1])
    except (IndexError, ValueError):
        return row.usage_occurred_at


def bought_key(top_up_id: UUID) -> RatedChargeKeyV1:
    return RatedChargeKeyV1(SOURCE_SYSTEM, BOUGHT_KIND, str(top_up_id), "1")


def never_charged(db: Session, tenant_id: UUID, row: UsageTopUp, payer: Any) -> bool:
    """No charge can ever be made of this bought data here: nothing to pay, or
    bought while another system charged."""
    if row.price <= 0:
        return True
    since = None if payer is None else payer.since
    return since is not None and _day(db, tenant_id, row.ordered_at) < since


def month_over(db: Session, tenant_id: UUID, row: UsageTopUp) -> bool:
    """The month data was bought in has ended, by the company's day."""
    today = _day(db, tenant_id, datetime.now(UTC))
    bought = _day(db, tenant_id, row.ordered_at)
    return (today.year, today.month) > (bought.year, bought.month)


def _never_usable(db: Session, tenant_id: UUID, row: UsageTopUp) -> bool:
    """Data not paid (who pays ahead) or invoiced (who pays after) by the end of
    its month could never be used, and what was used above the allowance was
    charged as extra use: charging it too would be twice."""
    if row.state == TopUpState.lapsed:
        return True
    if row.state != TopUpState.ordered or not month_over(db, tenant_id, row):
        return False
    found = charge_state(db, tenant_id, bought_key(row.id))
    return found is None or found.state not in ("paid", "invoiced")


def bought_charge(db: Session, tenant_id: UUID, row: UsageTopUp) -> ChargeV1 | None:
    port = payer_port()
    payer = None if port is None else port.payer(db, tenant_id, row.service_id)
    if payer is None or never_charged(db, tenant_id, row, payer):
        return None
    if _never_usable(db, tenant_id, row):
        return None
    return ChargeV1(
        key=bought_key(row.id),
        billing_account_id=payer.billing_account_id,
        kind="usage",
        description=f"Data bought, {row.bytes // 1_000_000_000} GB",
        price=Money.of(row.price, currency(row.currency)),
        price_includes_tax=payer.price_includes_tax,
        tax_category=payer.tax_category,
        due_at=row.ordered_at,
        starts_at=None,
        ends_at=None,
        used_in=_month(db, tenant_id, row.period_start),
        service_ref=None,
        contract_line_ref=no_line_ref(bought_key(row.id)),
        contract_version=NO_LINE_VERSION,
        price_version_id=f"usage:{row.currency}",
    )


def read_bought(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> ChargeV1 | None:
    row = db.scalar(
        select(UsageTopUp).where(
            UsageTopUp.tenant_id == tenant_id,
            UsageTopUp.id == UUID(key.source_fact_id),
        )
    )
    return None if row is None else bought_charge(db, tenant_id, row)


def _at_the_part(db: Session, tenant_id: UUID, service_id: UUID, first: date) -> bool:
    """Whether what stands rated of a split month is no more than the part that
    is this application's."""
    answer = worked(db, tenant_id, service_id, first, lock=False)
    if isinstance(answer, str):
        return False
    rated = rated_for(db, tenant_id, service_id, first)[0]
    return settled_at(db, tenant_id, service_id, first, rated) <= answer[2]


def charge_of(
    db: Session, tenant_id: UUID, row: RatedUsageObligation
) -> ChargeV1 | None:
    """``None``: nobody to ask. No service reference is given: an unpaid use
    charge never stops a service and a prepaid one is never a debt."""
    port = payer_port()
    try:
        service_id = UUID(row.service_reference)
    except ValueError:  # kept from before the door refused it: nobody to ask
        return None
    payer = None if port is None else port.payer(db, tenant_id, service_id)
    net = (row.net_amount - not_charged(db, tenant_id, row.id)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if payer is None or net <= 0:
        return None
    if payer.since is not None:
        first, last = month_of(_day(db, tenant_id, _used_on(row)))
        if last < payer.since:
            return None  # charged by another system
        if first < payer.since and not _at_the_part(db, tenant_id, service_id, first):
            return None  # rated as a whole month: not asked until it is the part
    month = date.fromisoformat(row.usage_reference.split(":")[1])
    if left_out(db, tenant_id, payer, month):
        return None  # prepaid use is never a debt
    return ChargeV1(
        key=key_of(row.id),
        billing_account_id=payer.billing_account_id,
        kind="usage",
        # what is asked, not what was rated: a part taken off is off the words too
        description="Extra data, "
        f"{(row.quantity - not_asked(db, tenant_id, row.id)).normalize():f} GB",
        price=Money.of(net, currency(row.currency)),
        price_includes_tax=payer.price_includes_tax,
        tax_category=payer.tax_category,
        due_at=row.rated_at,
        starts_at=None,
        ends_at=None,
        used_in=_month(db, tenant_id, _used_on(row)),
        service_ref=None,
        contract_line_ref=no_line_ref(key_of(row.id)),
        contract_version=NO_LINE_VERSION,
        price_version_id=str(row.rule_id),
    )


def read_charge(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> ChargeV1 | None:
    row = db.scalar(
        select(RatedUsageObligation).where(
            RatedUsageObligation.tenant_id == tenant_id,
            RatedUsageObligation.id == UUID(key.source_fact_id),
        )
    )
    return None if row is None else charge_of(db, tenant_id, row)


CHARGE_SOURCE = ChargeSource(source_kind=SOURCE_KIND, read=read_charge)


def bought_begun(
    db: Session, tenant_id: UUID, key: RatedChargeKeyV1
) -> datetime | None:
    """The order's moment: the charge is dated by its month."""
    return db.scalar(
        select(UsageTopUp.ordered_at).where(
            UsageTopUp.tenant_id == tenant_id,
            UsageTopUp.id == UUID(key.source_fact_id),
        )
    )


BOUGHT_SOURCE = ChargeSource(
    source_kind=BOUGHT_KIND,
    read=read_bought,
    begun=bought_begun,
    really_began=bought_begun,
)


class _Preview:
    """In the preview of switching charging on: the extra use already worked out
    that the next run would ask for, from the day named and no further back than
    late months are charged by themselves."""

    def would_ask(self, ctx: Any, from_day: date) -> tuple[WouldAsk, ...]:
        db, tenant_id = ctx.db, ctx.tenant_id
        zone = load_display(db, tenant_id).timezone
        since = max(from_day, late_from(db, tenant_id, ctx.now.astimezone(zone).date()))
        services: dict[str, set[str]] = {}
        totals: dict[str, Decimal] = {}
        oldest: dict[str, date] = {}
        already = {(str(service), month) for service, month in final(db, tenant_id)}
        for row in db.scalars(
            select(RatedUsageObligation).where(
                RatedUsageObligation.tenant_id == tenant_id
            )
        ):
            month = date.fromisoformat(row.usage_reference.split(":")[1])
            if (
                month < since
                or (row.service_reference, month) in already
                or charge_state(db, tenant_id, key_of(row.id)) is not None
            ):
                continue
            try:
                charge = charge_of(db, tenant_id, row)
            except (
                FundedChargeRefused,
                DocumentsRefused,
            ):  # no terms for that month: not asked
                continue
            if charge is None:
                continue
            code = charge.price.currency.code
            services.setdefault(code, set()).add(row.service_reference)
            totals[code] = totals.get(code, Decimal(0)) + charge.price.amount
            oldest[code] = min(month, oldest.get(code, month))
        worked = [
            WouldAsk(
                "Extra use worked out",
                len(services[code]),
                currency=code,
                total=totals[code],
                oldest=oldest[code],
            )
            for code in sorted(services)
        ]
        rest = WouldAsk("Bought data and use not yet worked out", 0, counted=False)
        return (*worked, rest)


PREVIEW: Final = _Preview()

__all__ = [
    "BOUGHT_KIND",
    "BOUGHT_SOURCE",
    "CHARGE_SOURCE",
    "PREVIEW",
    "SOURCE_KIND",
    "bought_charge",
    "bought_key",
    "charge_of",
    "key_of",
    "read_bought",
    "read_charge",
]

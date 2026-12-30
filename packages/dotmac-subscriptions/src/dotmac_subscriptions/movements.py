"""Customers gained, lost and returned, how long they stayed, and why they left.

The meaning is the services' own:

* gained: a customer's first service starts;
* lost: nothing has run for ``subscriptions.leaving.lost_after_days``, or a
  prepaid service has not been paid for ``subscriptions.leaving.unpaid_days``
  ("Stopped paying", dated the last paid day);
* returned: a service starts after a loss.

A hold, a move and a change of plan keep the same subscription, so they are
none of these. A service sold and still waiting to start holds a loss off for
at most ``subscriptions.leaving.waiting_days`` from when it was made; after that
the loss is written with its own last day, and a later start is a return.

A service moved to another customer is written for both as it happens to each,
marked ``handed over``, so that gained + returned - lost over all lines is the
number of customers. The headline figures leave the marked lines out.

The rows are only added, numbered per customer. A line counts in the month it
became one (the day itself; for stopped paying, the day the limit was reached)
until ``lost_after_days`` + 1 days after that month. From then the month stands:
a line found later is counted in the month it is found. What lies before the
history began goes in its own month.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_customers import main_area
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    day,
    described,
    existing,
    flag,
    kept,
    kind,
    link,
    link_outside,
    none,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import FilterSpec
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.places import Place
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import ForeignKey, ForeignKeyConstraint, String, Uuid, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_subscriptions.definitions import WRITE
from dotmac_subscriptions.spans import Span, services_of

__all__ = [
    "LOST_AFTER_DAYS",
    "READ",
    "SEE",
    "REPORTS",
    "RESOURCES",
    "UNPAID_DAYS",
    "WAITING_DAYS",
    "SubscriptionMovement",
    "job",
    "refresh",
]

#: Opens the list. A list's data is its own module's by name, so who left and
#: why, one right for every place, is asked row by row: ``SEE``.
READ: Final = "subscriptions.movement.read"
SEE: Final = "customers.leaving.read"
SCHEMA: Final = module_schema("subscriptions")

LOST_AFTER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="leaving.lost_after_days",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=0,
    label="A customer counts as lost after nothing has run for (days)",
    description="So that a late renewal is not counted as a loss.",
)
WAITING_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="leaving.waiting_days",
    value_type=SettingValueType("integer"),
    default=90,
    min_value=0,
    label="A sold service that has not started holds a loss off for (days)",
    description="Counted from the day it was sold.",
)
UNPAID_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("subscriptions"),
    key="leaving.unpaid_days",
    value_type=SettingValueType("integer"),
    default=90,
    min_value=0,
    label="A prepaid customer counts as lost after nothing is paid for (days)",
    description="Counted from the last paid day. 0: never.",
)
register_specs([LOST_AFTER_DAYS, WAITING_DAYS, UNPAID_DAYS])


_SHOWN = Use.LIST | Use.PAGE | Use.FILE


class Happened(StrEnum):
    gained = "gained"
    lost = "lost"
    returned = "returned"


@described()
@audited(record=False)
class SubscriptionMovement(Base, TimestampMixin):
    """One gain, loss or return. Added by the daily run, never typed."""

    __tablename__ = "subscription_movements"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_subscription_movements_tenant_id_id"
        ),
        sa.Index("ix_subscription_movements_customer", "tenant_id", "customer_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "customer_id",
            "number",
            name="uq_subscription_movements_number",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            ondelete="CASCADE",
            name="fk_subscription_movements_customer_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "plan_id"],
            [f"{SCHEMA}.offers.tenant_id", f"{SCHEMA}.offers.id"],
            name="fk_subscription_movements_plan_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "area_id"],
            [Place.__table__.c.tenant_id, Place.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_subscription_movements_area_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_subscription_movements_tenant",
        ),
        nullable=False,
    )
    customer_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: 1, 2, 3 per customer: the highest is the last thing that happened.
    number: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    happened: Mapped[str] = mapped_column(String(8), nullable=False)
    #: The service moved between customers; left out of the headline figures.
    handed_over: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False
    )
    happened_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    #: The month it is counted in; later than ``happened_on`` when found late.
    counted_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    #: "2027-01", for the monthly reports.
    month: Mapped[str] = mapped_column(String(7), nullable=False)
    lapsed: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, default=False)
    #: As the module that ends services says it; "Not known" where it does not.
    reason: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    plan_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    area_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    days_stayed: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)
    months_stayed: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)
    #: The day of the first run: earlier losses and returns are not rebuilt.
    history_from: Mapped[date] = mapped_column(sa.Date(), nullable=False)


existing(
    SubscriptionMovement,
    kind(
        "movement",
        "Customer gained or lost",
        plural="Customers gained and lost",
        read=READ,
        change=WRITE,
        sees=EVERYONE_WITH_THE_RIGHT,
        lifecycle=none("a fact, kept as it was"),
        ends=kept("the daily run adds it and nothing takes it back"),
        title="happened",
        no_import="It is worked out, never typed.",
    ),
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite="customer_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    ),
    number=whole("Line", uses=Use.FILE),
    happened=choice("What happened", Happened, uses=_SHOWN | Use.FILTER),
    handed_over=flag("Handed over", False, uses=_SHOWN | Use.FILTER),
    happened_on=day("Happened on", uses=_SHOWN | Use.SORT),
    counted_on=day("Counted in the month of", uses=_SHOWN | Use.SORT),
    lapsed=flag("Not renewed", False, uses=_SHOWN | Use.FILTER),
    reason=text("Why they left", 200, uses=_SHOWN | Use.FILTER),
    plan_id=link("plan", "Plan", uses=_SHOWN | Use.FILTER),
    area_id=link_outside(
        "kernel",
        "place",
        "Area",
        prerequisite="places.v1",
        uses=_SHOWN | Use.FILTER,
    ),
    days_stayed=whole("Days stayed", uses=_SHOWN | Use.SORT),
    months_stayed=whole("Months stayed", uses=_SHOWN | Use.SORT),
    month=text("Month", 7, uses=_SHOWN | Use.FILTER),
    history_from=day("History complete from", uses=_SHOWN),
)


# ---------------------------------------------------------------- the run


_UNKNOWN: Final = "Not known"
_STOPPED: Final = "Stopped paying"


def _month_end(on: date) -> date:
    return (on.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _months(since: date, until: date) -> int:
    """Whole calendar months."""
    months = (until.year - since.year) * 12 + until.month - since.month
    return max(months - (until.day < since.day), 0)


def refresh(
    db: Session,
    tenant_id: UUID,
    now: datetime,
    notes: dict[str, int] | None = None,
) -> int:
    """Add what has happened since the last run. How many rows were added;
    ``notes`` is told what could not be judged."""
    services = services_of(db, tenant_id)
    today = company_day(db, tenant_id, now)
    grace = timedelta(
        days=max(int(resolve(db, LOST_AFTER_DAYS, tenant_id=tenant_id)), 0)
    )
    waits = timedelta(days=max(int(resolve(db, WAITING_DAYS, tenant_id=tenant_id)), 0))
    unpaid = max(int(resolve(db, UNPAID_DAYS, tenant_id=tenant_id)), 0)
    last: dict[UUID, SubscriptionMovement] = {}
    #: The day each customer was last gained or returned.
    came: dict[UUID, date] = {}
    history_from = today
    for row in db.scalars(
        select(SubscriptionMovement)
        .where(SubscriptionMovement.tenant_id == tenant_id)
        .order_by(SubscriptionMovement.number)
    ).all():
        last[row.customer_id] = row
        if row.happened != "lost":
            came[row.customer_id] = row.happened_on
        history_from = min(history_from, row.history_from)
    added = 0

    def add(
        customer_id: UUID,
        happened: str,
        on: date,
        span: Span,
        handed_over: bool,
        became: date | None = None,
    ) -> None:
        nonlocal added
        became = became or on
        # found late: the month stands; only within the history, so that an
        # import of old customers is not counted as this month's
        late = became >= history_from and (
            today - _month_end(became)
        ) > grace + timedelta(days=1)
        counted = today if late else became
        before = last.get(customer_id)
        since = came.get(customer_id) if happened == "lost" else None
        row = SubscriptionMovement(
            tenant_id=tenant_id,
            customer_id=customer_id,
            number=1 if before is None else before.number + 1,
            happened=happened,
            handed_over=handed_over,
            happened_on=on,
            counted_on=counted,
            month=f"{counted:%Y-%m}",
            lapsed=happened == "lost" and span.lapsed,
            reason=(span.reason or _UNKNOWN)[:200] if happened == "lost" else "",
            plan_id=span.plan_id,
            area_id=main_area(db, tenant_id, customer_id),
            days_stayed=None if since is None else (on - since).days,
            months_stayed=None if since is None else _months(since, on),
            history_from=history_from,
        )
        db.add(row)
        last[customer_id] = row
        if happened != "lost":
            came[customer_id] = on
        added += 1

    for customer_id, own in services.items():
        if notes is not None:
            notes["no_last_day"] = notes.get("no_last_day", 0) + sum(
                x.over and x.ended_on is None for x in own.spans
            )
        #: service -> the day it had gone unpaid too long
        stopped = {
            x.ref: x.paid_to + timedelta(days=unpaid)
            for x in own.spans
            if unpaid and x.paid_to and x.paid_to + timedelta(days=unpaid) <= today
        }
        spans = [
            replace(x, ended_on=x.paid_to, lapsed=True, reason=_STOPPED)
            if x.ref in stopped
            else x
            for x in own.spans
        ]
        before = last.get(customer_id)
        if before is None:
            first = min(spans, key=lambda x: (x.started_on, x.taken_over))
            if first.started_on <= today:
                add(customer_id, "gained", first.started_on, first, first.taken_over)
        elif before.happened == "lost":
            # after the loss's own day: what ran that day is what was lost
            since = [
                (x.started_on, x.taken_over, x)
                for x in spans
                if before.happened_on < x.started_on <= today
            ]
            if before.reason == _STOPPED:  # the same service, paid for again
                since += [
                    (x.paid_from, False, x)
                    for x in spans
                    if x.paid_from and before.happened_on < x.paid_from <= today
                ]
            # After "Stopped paying" only a payment or a later start is a
            # return: a withdrawn ask or a hold leaves the service looking run.
            if not since and before.reason != _STOPPED:
                # entered late, with a first day on or before the loss's day
                since = [
                    (max(x.started_on, before.happened_on), x.taken_over, x)
                    for x in spans
                    if x.started_on <= today and x.runs(today)
                ]
            if since:
                on, taken_over, first = min(since, key=lambda x: (x[0], x[1]))
                add(customer_id, "returned", on, first, taken_over)
        state = last.get(customer_id)
        if state is None or state.happened == "lost":
            continue
        if any(x.runs(today) for x in spans):
            continue
        ended = [x for x in spans if x.ended_on is not None]
        if not ended:
            continue
        # of those that ended last, one that was not handed over decides
        final = max(ended, key=lambda x: (x.ended_on, not x.handed_over))
        assert final.ended_on is not None
        limit = stopped.get(final.ref)
        out = limit or final.ended_on + grace
        if limit is None and out >= today:
            continue
        if any(made <= out and today <= made + waits for made in own.waiting):
            continue
        add(customer_id, "lost", final.ended_on, final, final.handed_over, limit)
    db.flush()
    return added


def job(db: Session, scope: Any, run_context: Any) -> Any:
    notes: dict[str, int] = {}
    added = refresh(db, scope.tenant_id, datetime.now(UTC), notes)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(counters={"added": added, **notes})


def _words(key: str, default: str) -> T:
    return T(f"subscriptions.movement.{key}", default)


RESOURCES: Final = (
    resource(
        cast(Any, SubscriptionMovement),
        sees_all=SEE,
        own=lambda viewer: sa.false(),
        filter_words=(
            FilterSpec(
                "customer_id",
                _words("filter.customer", "Customer"),
                common=False,
                record="customer",
            ),
        ),
    ),
)


def _report(code: str, label: str, **shape: Any) -> ReportDefinition:
    return ReportDefinition(
        f"subscriptions.{code}", label, ReportShape("subscriptions.movement", **shape)
    )


REPORTS: Final = (
    _report(
        "gained_and_lost",
        "Customers gained and lost each month",
        group_by=("month", "happened", "handed_over"),
    ),
    _report(
        "why_they_left",
        "Why customers left",
        filters={"happened": "lost", "handed_over": "false"},
        group_by=("reason", "lapsed"),
        by_date="counted_on",
    ),
    _report(
        "how_long_they_stayed",
        "How long customers stayed (months)",
        filters={"happened": "lost"},
        group_by=("months_stayed",),
        by_date="counted_on",
    ),
    _report(
        "gained_and_lost_by_plan_and_area",
        "Gained and lost by plan and area",
        group_by=("plan_id", "area_id", "happened"),
        by_date="counted_on",
    ),
)

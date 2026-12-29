"""Customers who went offline, and the message to them that starts off.

A module that knows what should be connected contributes to
``customers.offline_services``, without importing this module:

    Partner(code, target)  where target has
      found(db, tenant_id, now) -> [{customer_id, service_id, service_name,
          since, address_id, subscription_id, outage}]
      It raises where it cannot know; then the list stays and nobody is told.
      It may have unknown() -> bool: what it would ask is switched off. Then
      no list is shown, the page says why, and nobody is told.

The message is off until an administrator switches it on. It goes at most once
per customer per period, never during a known outage, never to a customer who is
not active or wants no account messages; stopping and the choice of channel are
the message road's own.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import Use, Viewer
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    described,
    existing,
    kind,
    link,
    link_outside,
    moment,
    none,
    reference,
    removed_only,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, FilterSpec, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.places import Place
from dotmac_kernel.point_calls import say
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

from dotmac_customers import risk
from dotmac_customers.models import CustomerAccount, CustomerAddress

__all__ = [
    "MESSAGE_EVERY_DAYS",
    "MESSAGE_HOURS",
    "MESSAGE_MOST",
    "MESSAGE_NOT_AFTER_DAYS",
    "MESSAGE_ON",
    "NOTICE",
    "OFFLINE_FACT",
    "OFFLINE_POINT",
    "READ",
    "REPORTS",
    "RESOURCES",
    "TEXT",
    "CustomerOffline",
    "OfflineMessage",
    "job",
    "refresh",
    "tell",
]

OFFLINE_POINT: Final = "customers.offline_services"
#: ``Partner`` of ``plans(db, tenant_id) -> {subscription_id: (plan, name)}``.
PLANS_POINT: Final = "customers.service_plans"
READ: Final = "customers.offline.read"
SCHEMA: Final = module_schema("customers")
_LOG = logging.getLogger(__name__)


def _spec(key: str, kind_: str, default: Any, label: str, description: str) -> Any:
    return SettingSpec(
        domain=SettingDomain("customers"),
        key=f"offline_{key}",
        value_type=SettingValueType(kind_),
        default=default,
        label=label,
        description=description,
    )


MESSAGE_ON: Final[SettingSpec[bool]] = _spec(
    "message_on",
    "boolean",
    False,
    "Tell a customer who is offline",
    "Off: nothing is sent.",
)
MESSAGE_HOURS: Final[SettingSpec[int]] = _spec(
    "message_hours",
    "integer",
    24,
    "Tell them after being offline for (hours)",
    "",
)
MESSAGE_EVERY_DAYS: Final[SettingSpec[int]] = _spec(
    "message_every_days",
    "integer",
    7,
    "Tell one customer at most once in (days)",
    "At least 1.",
)
MESSAGE_NOT_AFTER_DAYS: Final[SettingSpec[int]] = _spec(
    "message_not_after_days",
    "integer",
    7,
    "Don't tell who has been offline for longer than (days)",
    "So that nobody long gone is told on the first day.",
)
MESSAGE_MOST: Final[SettingSpec[int]] = _spec(
    "message_most",
    "integer",
    50,
    "Send none when more than this many are due at once",
    "So many at once points to a fault of ours, for staff to look at.",
)
register_specs(
    [
        MESSAGE_ON,
        MESSAGE_HOURS,
        MESSAGE_EVERY_DAYS,
        MESSAGE_NOT_AFTER_DAYS,
        MESSAGE_MOST,
    ]
)

NOTICE: Final = "customers.offline"


def _still_offline(db: Session, tenant_id: UUID, key: str, now: datetime) -> str | None:
    """Asked just before sending: a reason withdraws the message."""
    if not resolve(db, MESSAGE_ON, tenant_id=tenant_id):
        return "switched off"
    account_id = UUID(key.split(":")[1])
    row = db.scalar(
        select(CustomerOffline.id)
        .where(
            CustomerOffline.tenant_id == tenant_id,
            CustomerOffline.account_id == account_id,
            CustomerOffline.outage.is_(False),
        )
        .limit(1)
    )
    return None if row is not None else "no longer offline"


DECLARATION: Final = NoticeDeclaration(
    code=NOTICE,
    label="Your connection is down",
    variables=("service", "since"),
    audiences=("customer",),
    outside=("customer",),
    sample={"service": "Service", "since": "1 January 2027"},
    must_check=True,
    still_valid=_still_offline,
)
TEXT: Final = MessageText(
    NOTICE,
    "{service} has been offline",
    "We have not seen {service} connected since {since}. If you need help, "
    "reply to this message or contact us.",
)


@described()
@audited(record=False)
class CustomerOffline(Base, TimestampMixin):
    """A running service with no connection now. Worked out, never typed."""

    __tablename__ = "customer_offline"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_customer_offline_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "service_id", name="uq_customer_offline_service"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.customer_accounts.tenant_id", f"{SCHEMA}.customer_accounts.id"],
            ondelete="CASCADE",
            name="fk_customer_offline_account_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "area_id"],
            [Place.__table__.c.tenant_id, Place.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_customer_offline_area_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_customer_offline_tenant",
        ),
        nullable=False,
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    service_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    service_name: Mapped[str] = mapped_column(String(200), nullable=False)
    since: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    area_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    plan_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    plan_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    #: A known outage covers it: listed, not messaged.
    outage: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, default=False)


@described()
@audited(record=False)
class OfflineMessage(Base, TimestampMixin):
    """That a customer was told, kept so that the period holds even when the
    connection comes and goes."""

    __tablename__ = "customer_offline_messages"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_customer_offline_messages_tenant_id_id"
        ),
        sa.Index("ix_customer_offline_messages_account", "tenant_id", "account_id"),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.customer_accounts.tenant_id", f"{SCHEMA}.customer_accounts.id"],
            ondelete="CASCADE",
            name="fk_customer_offline_messages_account_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_customer_offline_messages_tenant",
        ),
        nullable=False,
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )


# Kept so that the job doesn't tell twice; no page shows it.
table_words.say(OfflineMessage, written_by=("customers.offline",), shown=False)


_SHOWN = Use.LIST | Use.PAGE | Use.FILE

existing(
    CustomerOffline,
    kind(
        "customer_offline",
        "Offline customer",
        plural="Offline customers",
        read=READ,
        change="customers.offline.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        lifecycle=none("listed while it is offline"),
        title="service_name",
        no_import="It is worked out, never typed.",
        ends=removed_only("when it is no longer true"),
    ),
    account_id=link("customer", "Customer", uses=_SHOWN | Use.FILTER),
    service_id=reference(
        "Service",
        why="a service, where services are installed",
        of="services.service",
        uses=_SHOWN,
    ),
    service_name=text("Service name", 200, uses=_SHOWN | Use.SEARCH),
    since=moment("Offline since", uses=_SHOWN | Use.SORT),
    area_id=link_outside(
        "kernel",
        "place",
        "Area",
        prerequisite="places.v1",
        uses=_SHOWN | Use.FILTER,
    ),
    plan_id=reference(
        "Plan",
        why="a plan, where subscriptions are installed",
        of="subscriptions.plan",
        kept="plan_name",
        uses=_SHOWN | Use.FILTER,
    ),
    plan_name=text("Plan name", 200, uses=Use.FILE),
)


# ---------------------------------------------------------------- the list


def _sources(point: str = OFFLINE_POINT) -> list[Any]:
    try:
        found: Any = active_contributions(point)
    except ContributionError:
        return []
    return [x.target for x in found]


def _area(db: Session, tenant_id: UUID, account_id: UUID, address: Any) -> Any:
    """The area of the service's address, else of the customer's main one."""
    statement = select(CustomerAddress.area_id).where(
        CustomerAddress.tenant_id == tenant_id,
        CustomerAddress.account_id == account_id,
    )
    if address is not None:
        statement = statement.where(CustomerAddress.id == address)
    else:
        statement = statement.where(CustomerAddress.in_use.is_(True)).order_by(
            CustomerAddress.main.desc(), CustomerAddress.created_at
        )
    return db.scalar(statement.limit(1))


NO_LIST: Final = "Network monitoring is switched off: no list"


def _unknown() -> bool:
    return any(getattr(source, "unknown", bool)() for source in _sources())


def _no_list(viewer: Viewer) -> Any:
    """No row of the list is shown while who is offline is not known; the rows
    are kept."""
    if not _unknown():
        return sa.false()
    say(NO_LIST)
    return sa.true()


def refresh(db: Session, tenant_id: UUID, now: datetime) -> bool:
    """Make the list say who is offline now. ``False``: it could not be known,
    and the list is as it was."""
    if _unknown():
        return False
    found: list[dict[str, Any]] = []
    try:
        with db.begin_nested():
            for source in _sources():
                found.extend(source.found(db, tenant_id, now))
            # the plan is what whoever sold the service says
            plans = {
                key: held
                for source in _sources(PLANS_POINT)
                for key, held in source.plans(db, tenant_id).items()
            }
    except Exception:
        _LOG.exception("customers.offline: who is offline is not known")
        return False
    accounts = set(
        db.scalars(
            select(CustomerAccount.id).where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.status != "closed",
            )
        )
    )
    held = {
        row.service_id: row
        for row in db.scalars(
            select(CustomerOffline).where(CustomerOffline.tenant_id == tenant_id)
        )
    }
    for one in found:
        if one["customer_id"] not in accounts:
            continue
        row = held.pop(one["service_id"], None)
        if row is None:
            row = CustomerOffline(tenant_id=tenant_id, service_id=one["service_id"])
            db.add(row)
        row.account_id = one["customer_id"]
        row.service_name = one["service_name"][:200]
        row.since = one["since"]
        row.area_id = _area(db, tenant_id, one["customer_id"], one["address_id"])
        plan_id, plan_name = plans.get(one["subscription_id"], (None, ""))
        row.plan_id = plan_id
        row.plan_name = plan_name[:200]
        row.outage = bool(one["outage"])
    for row in held.values():  # connected again, or not running
        db.delete(row)
    db.flush()
    return True


class TooMany(RuntimeError):
    """More customers are due than one run may tell: none was told."""


def tell(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Send the message to those due one. How many customers were told."""
    if not resolve(db, MESSAGE_ON, tenant_id=tenant_id):
        return 0
    hours = max(int(resolve(db, MESSAGE_HOURS, tenant_id=tenant_id)), 0)
    every = max(int(resolve(db, MESSAGE_EVERY_DAYS, tenant_id=tenant_id)), 1)
    longest = max(int(resolve(db, MESSAGE_NOT_AFTER_DAYS, tenant_id=tenant_id)), 0)
    most = max(int(resolve(db, MESSAGE_MOST, tenant_id=tenant_id)), 0)
    recently = select(OfflineMessage.account_id).where(
        OfflineMessage.tenant_id == tenant_id,
        OfflineMessage.sent_at > now - timedelta(days=every),
    )
    # a customer with any service under a known outage is not told at all
    in_outage = select(CustomerOffline.account_id).where(
        CustomerOffline.tenant_id == tenant_id, CustomerOffline.outage.is_(True)
    )
    rows = db.execute(
        select(CustomerOffline, CustomerAccount)
        .join(
            CustomerAccount,
            (CustomerAccount.tenant_id == CustomerOffline.tenant_id)
            & (CustomerAccount.id == CustomerOffline.account_id),
        )
        .where(
            CustomerOffline.tenant_id == tenant_id,
            CustomerOffline.since <= now - timedelta(hours=hours),
            CustomerOffline.since >= now - timedelta(days=longest),
            CustomerOffline.account_id.not_in(recently),
            CustomerOffline.account_id.not_in(in_outage),
            CustomerAccount.status == "active",
            CustomerAccount.account_messages.is_(True),
            CustomerAccount.party_id.is_not(None),
        )
        .order_by(CustomerOffline.since)
    ).all()
    due = len({account.id for _, account in rows})
    if due > most:
        raise TooMany(f"{due} due, more than {most}: none told")
    told: set[UUID] = set()
    for row, account in rows:
        if account.id in told:
            continue
        day: date = company_day(db, tenant_id, row.since)
        made = raise_notice(
            db,
            tenant_id,
            NOTICE,
            key=f"offline:{account.id}:{company_day(db, tenant_id, now).isoformat()}",
            values={"service": row.service_name, "since": f"{day:%d %B %Y}"},
            audiences={"customer": [cast(UUID, account.party_id)]},
            now=now,
        )
        if made:
            told.add(account.id)
            db.add(
                OfflineMessage(tenant_id=tenant_id, account_id=account.id, sent_at=now)
            )
    db.flush()
    return len(told)


def job(db: Session, scope: Any, run_context: Any) -> Any:
    now = datetime.now(UTC)
    known = refresh(db, scope.tenant_id, now)
    detail, told = "read" if known else "not known", 0
    if known:
        try:
            told = tell(db, scope.tenant_id, now)
        except TooMany as held:  # raised before anything is sent
            _LOG.warning("customers.offline: %s", held)
            detail = str(held)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail=detail, counters={"told": told})


class _OfflineLong:
    """The at-risk fact: offline for days."""

    label = "Offline for a long time"
    right = READ
    numbers = ("offline_days",)

    def found(
        self, db: Session, tenant_id: UUID, numbers: Sequence[int], now: datetime
    ) -> dict[UUID, tuple[str, date | None]]:
        rows = db.execute(
            select(CustomerOffline.account_id, CustomerOffline.since)
            .where(
                CustomerOffline.tenant_id == tenant_id,
                CustomerOffline.since <= now - timedelta(days=numbers[0]),
            )
            .order_by(CustomerOffline.since.desc())
        )
        found = {}
        for account_id, since in rows:  # the longest is read last
            day = company_day(db, tenant_id, since)
            found[account_id] = (f"Offline since {day:%d %b %Y}", day)
        return found


OFFLINE_FACT: Final = _OfflineLong()


def _words(key: str, default: str) -> T:
    return T(f"customers.offline.{key}", default)


_STALE: Final = _words("stale", "This customer is no longer offline")


def _account_of(ctx: ListContext, record_id: UUID) -> UUID:
    row = ctx.db.get(CustomerOffline, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_STALE)
    return row.account_id


RESOURCES: Final = (
    resource(
        cast(Any, CustomerOffline),
        barred=_no_list,
        actions=(risk.open_case_action(_account_of),),
        refusals=(_STALE,),
        filter_words=(
            FilterSpec(
                "account_id",
                _words("filter.customer", "Customer"),
                common=False,
                record="customer",
            ),
        ),
    ),
)

REPORTS: Final = (
    ReportDefinition(
        "customers.offline_by_area",
        "Offline customers by area and plan",
        ReportShape("customers.offline", group_by=("area_id", "plan_id")),
    ),
)

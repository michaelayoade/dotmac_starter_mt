"""Customers at risk: which facts are true for which customer.

There is no score. Each row says one fact about one customer, and is seen only
by whoever also holds the right of the module the fact comes from. A module
supplies a fact only while it is loaded, by contributing to
``customers.risk_facts``, without importing this module:

    Partner(code, target)  where target has
      label: str            the fact, in words
      right: str            who may see it
      numbers: tuple[str]   the settings it reads, by name (below); the first
                            one at 0 means the fact is not counted
      found(db, tenant_id, numbers, now)
          -> {customer_id: (words, since or None)}
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from typing import Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    day,
    described,
    existing,
    kind,
    link,
    none,
    removed_only,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, FilterSpec, ListContext
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.records import Entry, EntryLink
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

from dotmac_customers import retention
from dotmac_customers.models import CustomerAccount

__all__ = [
    "NUMBERS",
    "READ",
    "REPORTS",
    "RESOURCES",
    "RISK_POINT",
    "CustomerRisk",
    "refresh",
    "refresh_job",
    "section",
]

RISK_POINT: Final = "customers.risk_facts"
READ: Final = "customers.risk.read"
_LOG = logging.getLogger(__name__)
SCHEMA: Final = module_schema("customers")


def _number(name: str, default: int, label: str, description: str) -> Any:
    return SettingSpec(
        domain=SettingDomain("customers"),
        key=f"risk_{name}",
        value_type=SettingValueType("integer"),
        default=default,
        min_value=0,
        label=label,
        description=description,
    )


#: Each fact's number. The first number of a fact at 0: it is not counted.
NUMBERS: Final[Mapping[str, SettingSpec[int]]] = {
    "ending_days": _number(
        "ending_days", 14, "Service ending within (days)", "0: not counted."
    ),
    "overdue_days": _number(
        "overdue_days", 7, "Invoice overdue for more than (days)", "0: not counted."
    ),
    "paused_days": _number(
        "paused_days", 1, "Service paused or stopped for (days)", "0: not counted."
    ),
    "tickets_count": _number(
        "tickets_count", 3, "Tickets or faults, from", "0: not counted."
    ),
    "tickets_days": _number(
        "tickets_days", 30, "Tickets are counted over (days)", "At least 1."
    ),
    "rating_at_most": _number(
        "rating_at_most", 2, "A rating of at most", "0: not counted."
    ),
    "rating_days": _number(
        "rating_days", 90, "Ratings are counted over (days)", "At least 1."
    ),
    "offline_days": _number(
        "offline_days", 3, "Offline for at least (days)", "0: not counted."
    ),
}
register_specs(list(NUMBERS.values()))


@described()
@audited(record=False)
class CustomerRisk(Base, TimestampMixin):
    """One fact that is true for one customer now. Worked out, never typed."""

    __tablename__ = "customer_risks"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_customer_risks_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "account_id", "fact", name="uq_customer_risks_fact"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.customer_accounts.tenant_id", f"{SCHEMA}.customer_accounts.id"],
            ondelete="CASCADE",
            name="fk_customer_risks_account_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_customer_risks_tenant",
        ),
        nullable=False,
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    fact: Mapped[str] = mapped_column(String(80), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    detail: Mapped[str] = mapped_column(String(300), nullable=False)
    #: The right of the module the fact comes from.
    right_code: Mapped[str] = mapped_column(String(120), nullable=False)
    since: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    found_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)


_SHOWN = Use.LIST | Use.PAGE | Use.FILE

existing(
    CustomerRisk,
    kind(
        "customer_risk",
        "Customer at risk",
        plural="Customers at risk",
        read=READ,
        change="customers.risk.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        lifecycle=none("worked out from what is true now"),
        title="label",
        row_right="right_code",
        row_right_from=RISK_POINT,
        no_import="It is worked out, never typed.",
        ends=removed_only("when it is no longer true"),
    ),
    account_id=link("customer", "Customer", uses=_SHOWN | Use.FILTER),
    label=text("Fact", 120, uses=_SHOWN | Use.FILTER | Use.SORT),
    detail=text("What is true", 300, uses=_SHOWN),
    since=day("Since", uses=_SHOWN | Use.SORT | Use.FILTER),
    found_on=day("First noticed", uses=_SHOWN | Use.SORT),
)


# ---------------------------------------------------------------- the facts


def _sources() -> list[tuple[str, Any]]:
    try:
        found: Any = active_contributions(RISK_POINT)
    except ContributionError:
        return []
    return [(x.code, x.target) for x in found]


def _rights() -> set[str]:
    """The rights of the facts. A row carries its own, so the pages have to
    answer each one: a right they do not ask reads as not held."""
    return {source.right for _, source in _sources()}


def refresh(db: Session, tenant_id: UUID, now: datetime) -> tuple[int, list[str]]:
    """Make the rows say what is true now: ``(rows standing, facts that could
    not be read)``. A fact that could not be read keeps its rows."""
    standing, failed = 0, []
    accounts = set(
        db.scalars(
            select(CustomerAccount.id).where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.status != "closed",
            )
        )
    )
    for code, source in _sources():
        numbers = tuple(
            int(resolve(db, NUMBERS[name], tenant_id=tenant_id))
            for name in source.numbers
        )
        try:
            with db.begin_nested():
                found = (
                    source.found(db, tenant_id, numbers, now) if numbers[0] > 0 else {}
                )
        except Exception:
            _LOG.exception("customers.risk: %s could not be read", code)
            failed.append(code)
            continue
        held = {
            row.account_id: row
            for row in db.scalars(
                select(CustomerRisk).where(
                    CustomerRisk.tenant_id == tenant_id, CustomerRisk.fact == code
                )
            )
        }
        for account_id, (words, since) in found.items():
            if account_id not in accounts:
                continue
            row = held.pop(account_id, None)
            if row is None:
                row = CustomerRisk(
                    tenant_id=tenant_id,
                    account_id=account_id,
                    fact=code,
                    found_on=company_day(db, tenant_id, now),
                )
                db.add(row)
            row.label = source.label[:120]
            row.right_code = source.right
            row.detail = words[:300]
            row.since = since
            standing += 1
        for row in held.values():  # no longer true
            db.delete(row)
        db.flush()
    return standing, failed


def refresh_job(db: Session, scope: Any, run_context: Any) -> Any:
    standing, failed = refresh(db, scope.tenant_id, datetime.now(UTC))
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(
        detail=", ".join(failed) or "read",
        counters={"facts": standing, "not_read": len(failed)},
    )


# ---------------------------------------------------------------- actions


def _words(key: str, default: str) -> T:
    return T(f"customers.risk.{key}", default)


_GONE: Final = _words("stale", "This is no longer true of the customer")
_ALREADY: Final = _words("already", "This customer already has an open case")


def account_of(ctx: ListContext, record_id: UUID) -> UUID:
    """The customer of a row the person may see."""
    row = ctx.db.get(CustomerRisk, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not ctx.can(row.right_code):
        raise ActionRefused(_GONE)
    return row.account_id


def open_case_action(account: Callable[[ListContext, UUID], UUID]) -> Any:
    """ "Open a case" for ticked rows of a list about customers; ``account``
    gives a row's customer."""

    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        reason = values.get("risk_reason")
        made = retention.open_case(
            ctx,
            account(ctx, record_id),
            reason_id=UUID(str(reason)) if reason else None,
            owner_id=ctx.actor.id if values.get("mine") else None,
        )
        if made is None:
            raise ActionRefused(_ALREADY)

    return record_action(
        "open_case",
        _words("open_case", "Open a case"),
        retention.WORK,
        run,
        ask=(
            retention.ask(
                "risk_reason",
                "Risk reason",
                "record",
                record="customers.retention_reason",
            ),
            retention.ask("mine", "I take it", "checkbox"),
        ),
        bulk=True,
        confirm=_words("open_case.confirm", "Open a case for each chosen customer?"),
        refusals=(_GONE, _ALREADY),
    )


_OPEN_CASE: Final = open_case_action(account_of)


# ---------------------------------------------------------------- on a case


def section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """On a case's page: what is true for this customer now."""
    case = ctx.db.get(retention.RetentionCase, UUID(str(record_id)))
    if case is None or case.tenant_id != ctx.tenant_id or not ctx.can(READ):
        return []
    rows = ctx.db.scalars(
        select(CustomerRisk)
        .where(
            CustomerRisk.tenant_id == ctx.tenant_id,
            CustomerRisk.account_id == case.account_id,
        )
        .order_by(CustomerRisk.label)
    )
    shown = [row for row in rows if ctx.can(row.right_code)]
    return [
        Entry(
            id=str(row.id),
            when=row.created_at,
            who="",
            text=row.detail,
            badge=row.label,
            link=EntryLink(kind="customer", id=str(row.account_id)),
        )
        for row in shown[offset : offset + limit]
    ]


retention.bind_facts(section, _rights)

RESOURCES: Final = (
    resource(
        cast(Any, CustomerRisk),
        asks_rights=_rights,
        actions=(_OPEN_CASE,),
        refusals=(_GONE, _ALREADY),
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
        "customers.at_risk_by_fact",
        "Customers at risk by fact",
        ReportShape("customers.risk", group_by=("label",)),
    ),
)

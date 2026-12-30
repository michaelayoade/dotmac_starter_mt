"""Two made-up record kinds shaped like Payees and Plans, for tests only."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from dotmac_kernel.dataset_query import QueryFilter, asc, field, query_dataset
from dotmac_kernel.datasets import (
    CHANGE,
    CREATE,
    FILE,
    FILTER,
    FORM,
    LIST,
    PAGE,
    PICK,
    SEARCH,
    SORT,
    TABS,
    ColumnType,
)
from dotmac_kernel.lists import ActionField, TabSpec
from dotmac_kernel.record_kind import form, record_kind
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import (
    JSON,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    Uuid,
)
from sqlalchemy import (
    Enum as SqlEnum,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

ACCOUNTS = "probe.accounts"
READ, WRITE, PRICE, BILLING = (
    "probe.read",
    "probe.change",
    "probe.price",
    "probe.billing",
)


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "probe_account"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(40))
    is_active: Mapped[bool] = mapped_column(default=True)


class Payee(Base):
    __tablename__ = "probe_payee"
    __table_args__ = (Index("ix_probe_payee_name", "tenant_id", "name"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(40))
    payee_type: Mapped[str] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(default=True)
    matches: Mapped[int] = mapped_column(default=0)
    credit_limit: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 2), default=Decimal("500")
    )
    since: Mapped[date | None] = mapped_column(Date)
    rank: Mapped[int | None]
    extra: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    account_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("probe_account.id"))


class Term(Enum):
    MONTHLY = "month"
    YEARLY = "year"


class Plan(Base):
    __tablename__ = "probe_plan"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(60))
    speed: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    term: Mapped[Term | None] = mapped_column(SqlEnum(Term))
    # columns no form may write, for the start checks
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("probe_payee.id"))
    created_by: Mapped[str | None] = mapped_column(String(40))
    twice: Mapped[int | None] = mapped_column(Computed("speed * 2"))


TYPES = (("VENDOR", T("probe.vendor", "Vendor")), ("STAFF", T("probe.staff", "Staff")))


def _field(name: str, model: Any, label: str, **options: Any) -> Any:
    return field(
        name,
        getattr(model, name),
        label,
        label_id=f"{model.__tablename__}.{name}",
        **options,
    )


def payee_fields(**changed: Any) -> tuple[Any, ...]:
    """The fields of the payee data; ``changed`` replaces or drops (``None``) one."""
    fields = {
        "id": field("id", Payee.id),
        "name": _field(
            "name",
            Payee,
            "Payee name",
            private=False,
            uses=LIST | FORM | FILE | SEARCH | SORT,
        ),
        "payee_type": _field(
            "payee_type",
            Payee,
            "Type",
            type=ColumnType.CHOICE,
            choices=TYPES,
            uses=LIST | FORM | FILE | FILTER | TABS,
        ),
        "notes": _field("notes", Payee, "Notes", uses=PICK | FORM | FILE),
        "is_active": _field(
            "is_active",
            Payee,
            "Active",
            type=ColumnType.BOOLEAN,
            choices=(("true", T("probe.yes", "Yes")), ("false", T("probe.no", "No"))),
            uses=LIST | FORM | FILTER | TABS,
        ),
        "matches": _field(
            "matches", Payee, "Matches", type=ColumnType.INTEGER, uses=LIST
        ),
        "credit_limit": _field(
            "credit_limit",
            Payee,
            "Credit limit",
            type=ColumnType.DECIMAL,
            least=0,
            change_permission=PRICE,
            uses=PICK | FORM,
        ),
        "since": _field(
            "since", Payee, "Since", type=ColumnType.DATE, uses=PICK | FORM
        ),
        "rank": _field(
            "rank",
            Payee,
            "Rank",
            type=ColumnType.INTEGER,
            permission=BILLING,
            uses=PICK | FORM,
        ),
        "account_id": _field(
            "account_id",
            Payee,
            "Account",
            record="probe.accounts",
            uses=PICK | FORM,
        ),
    }
    fields.update(changed)
    return tuple(item for item in fields.values() if item is not None)


def account_data() -> Any:
    """What a payee's account is picked from; only an active one anew."""
    return query_dataset(
        code="probe.accounts",
        label="Accounts",
        model=Account,
        organisation=Account.tenant_id,
        key="id",
        permission=ACCOUNTS,
        every_reader_sees_all=True,
        order=(asc("name"),),
        title="name",
        offered=Account.is_active,
        fields=(
            field("id", Account.id),
            _field("name", Account, "Account name", private=False, uses=LIST),
        ),
    )


def payee_data_filters() -> tuple[Any, ...]:
    return (
        QueryFilter("q", "search", fields=("name",)),
        QueryFilter("payee_type", "equals", fields=("payee_type",)),
        QueryFilter("is_active", "equals", fields=("is_active",)),
    )


def payee_data(**changed: Any) -> Any:
    options: dict[str, Any] = {
        "code": "probe.payees",
        "label": "Payees",
        "model": Payee,
        "organisation": Payee.tenant_id,
        "key": "id",
        "permission": READ,
        "every_reader_sees_all": True,
        "order": (asc("name"),),
        "title": "name",
        "filters": payee_data_filters(),
    }
    options.update(changed)
    options.setdefault("fields", payee_fields())
    return query_dataset(**options)


def _refuse_save(*args: Any) -> None:
    raise AssertionError("no command is expected")


def payee_kind(data: Any = None, **changed: Any) -> Any:
    options: dict[str, Any] = {
        "name": T("probe.payee", "Payee"),
        "heading": T("probe.payees", "Payees"),
        "address": "/finance/payees",
        "tabs": (
            TabSpec(
                "active",
                T("probe.active", "Active"),
                {"is_active": "true"},
                opens=True,
            ),
            TabSpec("all", T("probe.all", "All")),
        ),
        "create": form(WRITE, _refuse_save),
        "change": form(WRITE, _refuse_save),
        "unindexed_rows": 10_000,
    }
    options.update(changed)
    return record_kind(data if data is not None else payee_data(), **options)


def plan_data(*extra: Any, **changed: Any) -> Any:
    options: dict[str, Any] = {"currencies": {"price": "currency"}, **changed}
    return query_dataset(
        code="probe.plans",
        label="Plans",
        model=Plan,
        organisation=Plan.tenant_id,
        key="id",
        permission=READ,
        every_reader_sees_all=True,
        order=(asc("name"),),
        title="name",
        **options,
        fields=(
            field("id", Plan.id),
            _field("name", Plan, "Name", private=False, uses=LIST | FORM | FILE),
            _field(
                "speed",
                Plan,
                "Speed",
                type=ColumnType.INTEGER,
                least=1,
                uses=LIST | FORM,
            ),
            _field("currency", Plan, "Currency", uses=LIST | FORM),
            _field(
                "price",
                Plan,
                "Price",
                type=ColumnType.MONEY,
                uses=LIST | CREATE,
            ),
            *extra,
        ),
    )


def plan_kind(data: Any = None, **changed: Any) -> Any:
    options: dict[str, Any] = {
        "name": T("probe.plan", "Plan"),
        "heading": T("probe.plans", "Plans"),
        "address": "/catalog/plans",
        "create": form((WRITE, BILLING), _refuse_save),
        "change": form(
            (WRITE, BILLING),
            _refuse_save,
            ask=(ActionField("radius", T("probe.radius", "RADIUS profile")),),
            now=lambda ctx, record_id: {"radius": None},
        ),
        "unindexed_rows": 10_000,
    }
    options.update(changed)
    return record_kind(data if data is not None else plan_data(), **options)


__all__ = [
    "BILLING",
    "CHANGE",
    "PAGE",
    "PRICE",
    "READ",
    "WRITE",
    "Payee",
    "Plan",
    "payee_data",
    "payee_fields",
    "payee_kind",
    "plan_data",
    "plan_kind",
]

"""A made-up list for the ``query_dataset`` tests: suppliers and their groups."""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar

from dotmac_kernel.dataset_query import (
    asc,
    desc,
    equals,
    field,
    join,
    one_of,
    protect,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import ColumnType, Dataset
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import DateTime, Enum, ForeignKey, Numeric, Uuid, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

READ = "demo.read"
ALL = "demo.all"
TAX = "demo.tax"
TAKE = "demo.export"


class Kind(enum.Enum):
    VENDOR = "vendor"
    AGENT = "agent"


class Base(DeclarativeBase):
    pass


class Group(Base):
    __tablename__ = "grp"
    __table_args__: ClassVar = {"schema": "demo"}
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    title: Mapped[str]


class Supplier(Base):
    __tablename__ = "supplier"
    __table_args__: ClassVar = {"schema": "demo"}
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    code: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str | None]
    tax: Mapped[str | None]
    state: Mapped[str]
    kind: Mapped[Kind] = mapped_column(Enum(Kind, name="kind", schema="demo"))
    owner_id: Mapped[uuid.UUID | None]
    group_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("demo.grp.id"))
    joined: Mapped[date | None]
    seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    contact: Mapped[dict | None] = mapped_column(JSONB)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    active: Mapped[bool | None]
    groups: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(Uuid))


FIELDS = (
    field("id", Supplier.id, private=True),
    field("code", Supplier.code, "Code"),
    field("name", Supplier.name, "Name"),
    field("tax", Supplier.tax, "Tax ID", permission=TAX, private=True),
    field("state", Supplier.state, "State"),
    field(
        "kind",
        Supplier.kind,
        "Kind",
        ColumnType.CHOICE,
        choices=tuple(
            (item.value, LocalizedText(f"demo.{item.value}", item.name.title()))
            for item in Kind
        ),
    ),
    field("amount", Supplier.amount, "Amount", ColumnType.DECIMAL),
    field("active", Supplier.active, "Active", ColumnType.BOOLEAN),
    field("group_name", Group.title, "Group"),
    field("joined", Supplier.joined, "Joined", ColumnType.DATE),
    field("seen", Supplier.seen, "Seen", ColumnType.DATETIME),
    field("email", Supplier.contact["email"].astext, "Email", private=True),
    field(
        "namesakes",
        # A computed figure, read only when asked for.
        func.char_length(func.coalesce(Supplier.name, "")),
        "Name length",
        ColumnType.INTEGER,
    ),
)


def declaration(**changes: object) -> dict[str, object]:
    given: dict[str, object] = {
        "code": "demo.suppliers",
        "label": "Suppliers",
        "permission": READ,
        "export_permission": TAKE,
        "model": Supplier,
        "organisation": Supplier.tenant_id,
        "key": "id",
        "order": (asc("name"),),
        "joins": (join(Group, Group.id == Supplier.group_id),),
        "fields": FIELDS,
        # ``email`` reads a column no field shows: it is protected as email is.
        "protections": (protect(Supplier.contact, private=True),),
        "filters": (
            search("search", "code", "name"),
            search("tax_search", "name", "tax"),
            equals("kind"),
            equals("group", "group_name"),
            one_of(
                "status",
                open=Supplier.state == "open",
                closed=Supplier.state == "closed",
                joined_before_today=lambda today: Supplier.joined < today,
            ),
            one_of("taxed", yes=Supplier.tax.is_not(None)),
        ),
        "period": Supplier.seen,
        "every_reader_sees_all": True,
    }
    given.update(changes)
    return given


def dataset(**changes: object) -> Dataset:
    return query_dataset(**declaration(**changes))  # type: ignore[arg-type]


BY_NAME = dataset()
BY_NAME_BACKWARDS = dataset(order=(desc("name"),))
OWNED = dataset(
    every_reader_sees_all=False,
    sees_all=ALL,
    own=lambda viewer: Supplier.owner_id == viewer.person_id,
)

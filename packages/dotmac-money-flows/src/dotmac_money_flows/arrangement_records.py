"""The tables and settings of ``arrangement_portal``. Nothing here reads money."""

from __future__ import annotations

import enum
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_money_flows._offered import offered
from dotmac_money_flows.models import SCHEMA


def _spec(key: str, kind: str, default: Any, label: str, **more: Any) -> Any:
    return SettingSpec(
        domain=SettingDomain("money_flows"),
        key=key,
        value_type=SettingValueType(kind),
        default=default,
        label=label,
        **more,
    )


PORTAL = _spec(
    "arrangement_portal",
    "boolean",
    False,
    "Customers ask for and see payment arrangements in their portal",
)
MAX_PARTS = _spec(
    "arrangement_portal_max_parts",
    "integer",
    3,
    "Most parts a customer may ask for",
    min_value=1,
    max_value=24,
)
PART_DAYS = _spec(
    "arrangement_portal_part_days",
    "integer",
    30,
    "Days between the parts a customer asks for",
    min_value=1,
    max_value=92,
)
FIRST_DAYS = _spec(
    "arrangement_portal_first_days",
    "integer",
    14,
    "The first part a customer asks for is due within this many days",
    min_value=0,
    max_value=92,
)
SPECS: Final = (PORTAL, MAX_PARTS, PART_DAYS, FIRST_DAYS)


def offer_settings() -> None:
    """Register them, by the variant that has their page (`with_accounts`); every
    application with money flows imports this file."""
    register_specs(list(SPECS))


#: The right to agree or refuse a customer's request.
DECIDE: Final = "money_flows.arrangement_ask.decide"


class AskState(str, enum.Enum):
    asked = "asked"
    agreed = "agreed"
    refused = "refused"
    withdrawn = "withdrawn"


def _tenant() -> Mapped[UUID]:
    return mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )


@audited()
class ArrangementAsk(Base):
    __tablename__ = "arrangement_asks"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_arrangement_asks_id"),
        sa.Index(
            "uq_arrangement_asks_open",
            "tenant_id",
            "billing_account_id",
            unique=True,
            postgresql_where=sa.text("status = 'asked'"),
            sqlite_where=sa.text("status = 'asked'"),
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = _tenant()
    customer_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    # empty only in form: a reference to another module's record may be; ask()
    # refuses a request without one
    billing_account_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    number_of_parts: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    first_day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    #: The parts as they were shown to the customer.
    asked_said: Mapped[str] = mapped_column(sa.String(1000), nullable=False)
    status: Mapped[AskState] = mapped_column(
        sa.Enum(AskState, name="arrangement_ask_status", native_enum=False),
        nullable=False,
    )
    reason: Mapped[str | None] = mapped_column(sa.String(200))
    asked_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )


@audited()
class CustomerArrangement(Base):
    """What a customer sees of an agreed arrangement; Collections keeps it."""

    __tablename__ = "customer_arrangements"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_customer_arrangements_id"),
        {"schema": SCHEMA},
    )

    #: The arrangement's own id.
    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = _tenant()
    customer_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    parts_said: Mapped[str] = mapped_column(sa.String(1000), nullable=False)
    standing: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    agreed_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )


TABLES: Final = ("arrangement_asks", "customer_arrangements")


def portal_open(db: Session, tenant_id: UUID) -> bool:
    return offered(PORTAL) and resolve(db, PORTAL, tenant_id=tenant_id) is True


#: Who says a customer's name and number in the portal's account choice.
CUSTOMER_NAMES_POINT: Final = "money_flows.customer_names"

__all__ = [
    "CUSTOMER_NAMES_POINT",
    "FIRST_DAYS",
    "MAX_PARTS",
    "PART_DAYS",
    "PORTAL",
    "SPECS",
    "TABLES",
    "ArrangementAsk",
    "AskState",
    "CustomerArrangement",
    "offer_settings",
    "portal_open",
]

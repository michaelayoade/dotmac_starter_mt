"""Tenant-scoped persistence for inventory stock, traceability, and valuation."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import other_work, table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    asked,
    choice,
    currency,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    moment,
    must,
    none,
    quantity,
    reference,
    removed_only,
    restricted,
    reverse,
    steps,
    whole,
)
from dotmac_kernel.doctype import (
    text as text_field,
)
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.other_work import OtherWorkState
from dotmac_kernel.record_numbers import numbered
from dotmac_kernel.suggestions import suggested
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ColumnDefault,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
    inspect,
    select,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from dotmac_inventory.contracts import (
    CostingMethod,
    DocumentKind,
    DocumentStatus,
    ItemType,
    TakenBackAt,
)

SCHEMA = module_schema("inventory")
_SHOWN = Use.LIST | Use.FORM | Use.FILE
_QUANTITY = Numeric(20, 6)
_MONEY = Numeric(24, 6)


def _tenant_id() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class Item(Base, TimestampMixin):
    __tablename__ = "items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_inventory_items_tenant_id_id"),
        UniqueConstraint("tenant_id", "sku", name="uq_inventory_items_tenant_sku"),
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [f"{SCHEMA}.item_categories.tenant_id", f"{SCHEMA}.item_categories.id"],
            name="fk_inventory_items_category",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "standard_cost IS NULL OR standard_cost >= 0",
            name="ck_inventory_items_standard_cost_nonnegative",
        ),
        Index("ix_inventory_items_tenant_active", "tenant_id", "is_active"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    sku: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    base_uom: Mapped[str] = mapped_column(String(32), nullable=False)
    costing_method: Mapped[CostingMethod] = mapped_column(
        SAEnum(
            CostingMethod,
            native_enum=False,
            values_callable=lambda members: [m.value for m in members],
            length=32,
        ),
        nullable=False,
        default=CostingMethod.WEIGHTED_AVERAGE,
    )
    standard_cost: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    track_lots: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    track_serials: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    category_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    item_type: Mapped[ItemType] = mapped_column(
        SAEnum(
            ItemType,
            native_enum=False,
            values_callable=lambda members: [m.value for m in members],
            length=16,
        ),
        nullable=False,
        default=ItemType.STOCK,
        server_default=ItemType.STOCK.value,
    )
    is_purchased: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    is_sold: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    reorder_at: Mapped[Decimal | None] = mapped_column(_QUANTITY, nullable=True)
    lowest_stock: Mapped[Decimal | None] = mapped_column(_QUANTITY, nullable=True)
    #: Accounts of this item alone; empty uses the company's stock accounts.
    stock_account: Mapped[str | None] = mapped_column(String(36), nullable=True)
    cost_account: Mapped[str | None] = mapped_column(String(36), nullable=True)


class Warehouse(Base, TimestampMixin):
    __tablename__ = "warehouses"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_inventory_warehouses_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "code", name="uq_inventory_warehouses_tenant_code"
        ),
        CheckConstraint(
            "(CASE WHEN holder_employee IS NULL THEN 0 ELSE 1 END)"
            " + (CASE WHEN holder_installer IS NULL THEN 0 ELSE 1 END)"
            " + (CASE WHEN holder_vehicle IS NULL THEN 0 ELSE 1 END) <= 1",
            name="ck_inventory_warehouses_one_holder",
        ),
        # one place per holder
        Index(
            "uq_inventory_warehouses_employee",
            "tenant_id",
            "holder_employee",
            unique=True,
        ),
        Index(
            "uq_inventory_warehouses_installer",
            "tenant_id",
            "holder_installer",
            unique=True,
        ),
        Index(
            "uq_inventory_warehouses_vehicle",
            "tenant_id",
            "holder_vehicle",
            unique=True,
        ),
        Index(
            "uq_inventory_warehouses_transit",
            "tenant_id",
            unique=True,
            postgresql_where=text("holds_transit"),
            sqlite_where=text("holds_transit"),
        ),
        Index(
            "uq_inventory_warehouses_default",
            "tenant_id",
            unique=True,
            postgresql_where=text("is_default"),
            sqlite_where=text("is_default"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    allows_receipts: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    allows_issues: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    #: Off: stock here never goes below zero.
    allow_negative: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: The one a new request and a sold line start from.
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: Transfers sent in two steps are held here until they arrive.
    holds_transit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: Whose stock it is, where it is somebody's: at most one of the three.
    holder_employee: Mapped[UUID | None] = mapped_column(nullable=True)
    holder_installer: Mapped[UUID | None] = mapped_column(nullable=True)
    holder_vehicle: Mapped[UUID | None] = mapped_column(nullable=True)


@audited(private=("total_value",))
class StockBalance(Base, TimestampMixin):
    __tablename__ = "stock_balances"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "item_id"],
            [f"{SCHEMA}.items.tenant_id", f"{SCHEMA}.items.id"],
            name="fk_inventory_stock_balances_item",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "warehouse_id"],
            [f"{SCHEMA}.warehouses.tenant_id", f"{SCHEMA}.warehouses.id"],
            name="fk_inventory_stock_balances_warehouse",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "item_id", "warehouse_id", name="uq_inventory_stock_balance"
        ),
        CheckConstraint(
            "quantity_on_hand >= 0 OR negative_allowed",
            name="ck_inventory_stock_on_hand_nonnegative",
        ),
        CheckConstraint(
            "quantity_reserved >= 0",
            name="ck_inventory_stock_reserved_nonnegative",
        ),
        CheckConstraint(
            "quantity_reserved <= quantity_on_hand OR negative_allowed",
            name="ck_inventory_stock_reserved_lte_on_hand",
        ),
        CheckConstraint(
            "total_value >= 0 OR negative_allowed",
            name="ck_inventory_stock_value_nonnegative",
        ),
        CheckConstraint(
            "current_unit_cost >= 0", name="ck_inventory_stock_cost_nonnegative"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    item_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    warehouse_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    quantity_on_hand: Mapped[Decimal] = mapped_column(
        _QUANTITY, nullable=False, default=Decimal("0")
    )
    quantity_reserved: Mapped[Decimal] = mapped_column(
        _QUANTITY, nullable=False, default=Decimal("0")
    )
    total_value: Mapped[Decimal] = mapped_column(
        _MONEY, nullable=False, default=Decimal("0")
    )
    current_unit_cost: Mapped[Decimal] = mapped_column(
        _MONEY, nullable=False, default=Decimal("0")
    )

    #: Copied from the warehouse by the road, for the database's own refusal.
    negative_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    @property
    def quantity_available(self) -> Decimal:
        return self.quantity_on_hand - self.quantity_reserved


class Lot(Base, TimestampMixin):
    __tablename__ = "lots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "item_id"],
            [f"{SCHEMA}.items.tenant_id", f"{SCHEMA}.items.id"],
            name="fk_inventory_lots_item",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_inventory_lots_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "item_id", "code", name="uq_inventory_lots_item_code"
        ),
        CheckConstraint("unit_cost >= 0", name="ck_inventory_lots_cost_nonnegative"),
        Index("ix_inventory_lots_fifo", "tenant_id", "item_id", "received_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    item_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    code: Mapped[str] = mapped_column(String(100), nullable=False)
    supplier_lot_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    manufacture_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    unit_cost: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    quarantine_reason: Mapped[str | None] = mapped_column(String(240), nullable=True)


@audited()
class LotBalance(Base, TimestampMixin):
    __tablename__ = "lot_balances"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "lot_id"],
            [f"{SCHEMA}.lots.tenant_id", f"{SCHEMA}.lots.id"],
            name="fk_inventory_lot_balances_lot",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "warehouse_id"],
            [f"{SCHEMA}.warehouses.tenant_id", f"{SCHEMA}.warehouses.id"],
            name="fk_inventory_lot_balances_warehouse",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "lot_id", "warehouse_id", name="uq_inventory_lot_balance"
        ),
        CheckConstraint(
            "quantity_on_hand >= 0", name="ck_inventory_lot_on_hand_nonnegative"
        ),
        CheckConstraint(
            "quantity_reserved >= 0", name="ck_inventory_lot_reserved_nonnegative"
        ),
        CheckConstraint(
            "quantity_reserved <= quantity_on_hand",
            name="ck_inventory_lot_reserved_lte_on_hand",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    lot_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    warehouse_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    quantity_on_hand: Mapped[Decimal] = mapped_column(
        _QUANTITY, nullable=False, default=Decimal("0")
    )
    quantity_reserved: Mapped[Decimal] = mapped_column(
        _QUANTITY, nullable=False, default=Decimal("0")
    )

    @property
    def quantity_available(self) -> Decimal:
        return self.quantity_on_hand - self.quantity_reserved


class Serial(Base, TimestampMixin):
    __tablename__ = "serials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "item_id"],
            [f"{SCHEMA}.items.tenant_id", f"{SCHEMA}.items.id"],
            name="fk_inventory_serials_item",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "warehouse_id"],
            [f"{SCHEMA}.warehouses.tenant_id", f"{SCHEMA}.warehouses.id"],
            name="fk_inventory_serials_warehouse",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "lot_id"],
            [f"{SCHEMA}.lots.tenant_id", f"{SCHEMA}.lots.id"],
            name="fk_inventory_serials_lot",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "condition"],
            [
                f"{SCHEMA}.return_conditions.tenant_id",
                f"{SCHEMA}.return_conditions.id",
            ],
            name="fk_inventory_serials_condition",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_inventory_serials_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "item_id",
            "serial_number",
            name="uq_inventory_serials_item_number",
        ),
        Index("ix_inventory_serials_warehouse", "tenant_id", "warehouse_id", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    item_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    serial_number: Mapped[str] = mapped_column(String(160), nullable=False)
    warehouse_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    lot_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    last_movement_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: How it last came back.
    condition: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


@audited()
class StockMovement(Base, TimestampMixin):
    __tablename__ = "stock_movements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "item_id"],
            [f"{SCHEMA}.items.tenant_id", f"{SCHEMA}.items.id"],
            name="fk_inventory_movements_item",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "warehouse_id"],
            [f"{SCHEMA}.warehouses.tenant_id", f"{SCHEMA}.warehouses.id"],
            name="fk_inventory_movements_warehouse",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "lot_id"],
            [f"{SCHEMA}.lots.tenant_id", f"{SCHEMA}.lots.id"],
            name="fk_inventory_movements_lot",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_inventory_movements_tenant_id_id"),
        CheckConstraint(
            "quantity_delta <> 0 OR value_delta <> 0",
            name="ck_inventory_movement_quantity_nonzero",
        ),
        CheckConstraint(
            "unit_cost >= 0", name="ck_inventory_movement_cost_nonnegative"
        ),
        CheckConstraint(
            "quantity_after >= 0 OR negative_allowed",
            name="ck_inventory_movement_after_nonnegative",
        ),
        CheckConstraint(
            "value_after >= 0 OR negative_allowed",
            name="ck_inventory_movement_value_after_nonnegative",
        ),
        # A movement is undone once.
        Index(
            "uq_inventory_movement_reversal",
            "tenant_id",
            "reversal_of",
            unique=True,
            postgresql_where=text("reversal_of IS NOT NULL"),
            sqlite_where=text("reversal_of IS NOT NULL"),
        ),
        Index(
            "ix_inventory_movements_balance",
            "tenant_id",
            "item_id",
            "warehouse_id",
            "occurred_at",
        ),
        Index("ix_inventory_movements_group", "tenant_id", "movement_group_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    movement_group_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    item_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    warehouse_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    lot_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    quantity_delta: Mapped[Decimal] = mapped_column(_QUANTITY, nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    value_delta: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    cost_variance: Mapped[Decimal] = mapped_column(
        _MONEY, nullable=False, default=Decimal("0")
    )
    quantity_after: Mapped[Decimal] = mapped_column(_QUANTITY, nullable=False)
    value_after: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    actor_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    reversal_of: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Why, where a movement says more than its document: a reversal's reason.
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    negative_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    serials: Mapped[list[MovementSerial]] = relationship(cascade="all, delete")


class SaleCancellation(Base, TimestampMixin):
    """An order or order line that was cancelled, kept so that a sold line which
    arrives afterwards reserves nothing."""

    __tablename__ = "sale_cancellations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "ref_id", name="uq_sale_cancellations_ref"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    ref_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


@audited()
class MovementSerial(Base, TimestampMixin):
    __tablename__ = "movement_serials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "movement_id"],
            [f"{SCHEMA}.stock_movements.tenant_id", f"{SCHEMA}.stock_movements.id"],
            name="fk_inventory_movement_serials_movement",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "serial_id"],
            [f"{SCHEMA}.serials.tenant_id", f"{SCHEMA}.serials.id"],
            name="fk_inventory_movement_serials_serial",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "movement_id", "serial_id", name="uq_inventory_movement_serial"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    movement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    serial_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


@audited()
class StockReservation(Base, TimestampMixin):
    __tablename__ = "stock_reservations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "item_id"],
            [f"{SCHEMA}.items.tenant_id", f"{SCHEMA}.items.id"],
            name="fk_inventory_reservations_item",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "warehouse_id"],
            [f"{SCHEMA}.warehouses.tenant_id", f"{SCHEMA}.warehouses.id"],
            name="fk_inventory_reservations_warehouse",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "lot_id"],
            [f"{SCHEMA}.lots.tenant_id", f"{SCHEMA}.lots.id"],
            name="fk_inventory_reservations_lot",
            ondelete="RESTRICT",
        ),
        # One live reservation for each demand line; `iv_0002`.
        Index(
            "uq_inventory_reservation_live",
            "tenant_id",
            "demand_source",
            "reservation_ref",
            unique=True,
            postgresql_where=text(
                "status IN ('reserved', 'partially_fulfilled', 'fulfilled', 'short')"
            ),
            sqlite_where=text(
                "status IN ('reserved', 'partially_fulfilled', 'fulfilled', 'short')"
            ),
        ),
        CheckConstraint(
            "quantity_reserved > 0", name="ck_inventory_reservation_quantity_positive"
        ),
        CheckConstraint(
            "quantity_fulfilled >= 0",
            name="ck_inventory_reservation_fulfilled_nonnegative",
        ),
        CheckConstraint(
            "quantity_released >= 0",
            name="ck_inventory_reservation_released_nonnegative",
        ),
        CheckConstraint(
            "quantity_fulfilled + quantity_released <= quantity_reserved",
            name="ck_inventory_reservation_consumed_lte_reserved",
        ),
        Index(
            "ix_inventory_reservations_active",
            "tenant_id",
            "item_id",
            "warehouse_id",
            "status",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    item_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    warehouse_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    lot_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    reservation_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    #: Whose line the reference names: this module, or another app's connection.
    demand_source: Mapped[str] = mapped_column(
        String(120), nullable=False, default="inventory", server_default="inventory"
    )
    #: Who cancelled or expired it.
    ended_by: Mapped[str | None] = mapped_column(String(240), nullable=True)
    quantity_reserved: Mapped[Decimal] = mapped_column(_QUANTITY, nullable=False)
    quantity_fulfilled: Mapped[Decimal] = mapped_column(
        _QUANTITY, nullable=False, default=Decimal("0")
    )
    quantity_released: Mapped[Decimal] = mapped_column(
        _QUANTITY, nullable=False, default=Decimal("0")
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    fulfilled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancellation_reason: Mapped[str | None] = mapped_column(String(240), nullable=True)

    @property
    def quantity_remaining(self) -> Decimal:
        return self.quantity_reserved - self.quantity_fulfilled - self.quantity_released


class ValuationSnapshot(Base, TimestampMixin):
    __tablename__ = "valuation_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "item_id"],
            [f"{SCHEMA}.items.tenant_id", f"{SCHEMA}.items.id"],
            name="fk_inventory_valuations_item",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "warehouse_id"],
            [f"{SCHEMA}.warehouses.tenant_id", f"{SCHEMA}.warehouses.id"],
            name="fk_inventory_valuations_warehouse",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "lot_id"],
            [f"{SCHEMA}.lots.tenant_id", f"{SCHEMA}.lots.id"],
            name="fk_inventory_valuations_lot",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "valuation_ref", name="uq_inventory_valuation_ref"
        ),
        CheckConstraint(
            "quantity_on_hand >= 0", name="ck_inventory_valuation_quantity_nonnegative"
        ),
        CheckConstraint(
            "total_cost >= 0", name="ck_inventory_valuation_cost_nonnegative"
        ),
        CheckConstraint(
            "carrying_amount >= 0", name="ck_inventory_valuation_carrying_nonnegative"
        ),
        CheckConstraint(
            "write_down >= 0", name="ck_inventory_valuation_write_down_nonnegative"
        ),
        Index("ix_inventory_valuations_as_of", "tenant_id", "as_of_date"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    valuation_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    item_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    warehouse_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    lot_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    quantity_on_hand: Mapped[Decimal] = mapped_column(_QUANTITY, nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    total_cost: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    costing_method: Mapped[str] = mapped_column(String(32), nullable=False)
    net_realizable_value: Mapped[Decimal | None] = mapped_column(_MONEY, nullable=True)
    carrying_amount: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    write_down: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)


class ItemCategory(Record):
    """A group of items, itself in a group or at the top."""

    __tablename__ = "item_categories"
    __kind__ = kind(
        "item_category",
        "Item category",
        read="inventory.item_category.read",
        change="inventory.item_category.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        no_circle=("parent",),
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_item_categories_code"),
        {"schema": SCHEMA},
    )

    code: Mapped[str] = text_field("Code", 40, uses=_SHOWN | Use.SEARCH, fixed=True)
    name: Mapped[str] = text_field("Name", 160, uses=_SHOWN | Use.SEARCH)
    description: Mapped[str | None] = text_field("Description", uses=Use.FORM)
    parent: Mapped[UUID | None] = link("item_category", "Belongs to", uses=Use.FORM)
    reorder_at: Mapped[Decimal | None] = quantity("Reorder at", uses=_SHOWN)
    lowest_stock: Mapped[Decimal | None] = quantity("Lowest stock", uses=_SHOWN)
    #: Accounts for the items of this group; empty asks the group above, then
    #: the company (`accounts.applied`).
    stock_account: Mapped[UUID | None] = reference(
        "Stock account",
        why="accounts are optional",
        of="accounting.account",
        kept="stock_account_name",
        uses=Use.PAGE | Use.FILE,
    )
    stock_account_name: Mapped[str | None] = text_field(
        "Stock account name", 200, uses=Use.FILE
    )
    cost_account: Mapped[UUID | None] = reference(
        "Cost account",
        why="accounts are optional",
        of="accounting.account",
        kept="cost_account_name",
        uses=Use.PAGE | Use.FILE,
    )
    cost_account_name: Mapped[str | None] = text_field(
        "Cost account name", 200, uses=Use.FILE
    )
    adjustment_account: Mapped[UUID | None] = reference(
        "Count and correction account",
        why="accounts are optional",
        of="accounting.account",
        kept="adjustment_account_name",
        uses=Use.PAGE | Use.FILE,
    )
    adjustment_account_name: Mapped[str | None] = text_field(
        "Count and correction account name", 200, uses=Use.FILE
    )
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN | Use.FILTER, switches=True)


class ReturnCondition(Record):
    """The company's words for how a piece comes back, and what each means."""

    __tablename__ = "return_conditions"
    __kind__ = kind(
        "return_condition",
        "Return condition",
        read="inventory.return_condition.read",
        change="inventory.return_condition.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_return_conditions_code"),
        {"schema": SCHEMA},
    )

    code: Mapped[str] = text_field("Code", 40, uses=_SHOWN | Use.SEARCH, fixed=True)
    name: Mapped[str] = text_field("Name", 160, uses=_SHOWN | Use.SEARCH)
    free: Mapped[bool] = flag("Goes into free stock", False, uses=_SHOWN)
    valued: Mapped[TakenBackAt] = choice(
        "Taken back at", TakenBackAt, default=TakenBackAt.COST, uses=_SHOWN
    )
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN | Use.FILTER, switches=True)


class Unit(Record):
    __tablename__ = "stock_units"
    __kind__ = kind(
        "stock_unit",
        "Unit",
        read="inventory.unit.read",
        change="inventory.unit.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_stock_units_code"),
        {"schema": SCHEMA},
    )

    code: Mapped[str] = text_field("Code", 32, uses=_SHOWN | Use.SEARCH, fixed=True)
    name: Mapped[str] = text_field("Name", 80, uses=_SHOWN | Use.SEARCH)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN, switches=True)


existing(
    Item,
    kind(
        "item",
        "Item",
        read="inventory.item.read",
        change="inventory.item.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="is_active",
        must=(
            must("standard_cost", when=(("costing_method", "is", "standard_cost"),)),
        ),
    ),
    forms=True,
    sku=text_field("Code", 80, uses=_SHOWN | Use.SEARCH, fixed=True),
    name=text_field("Name", 200, uses=_SHOWN | Use.SEARCH),
    description=text_field("Description", uses=Use.FORM),
    base_uom=text_field("Unit", 32, uses=_SHOWN, fixed=True),
    item_type=choice("Kind", ItemType, default=ItemType.STOCK, uses=_SHOWN),
    category_id=link("item_category", "Category", uses=_SHOWN | Use.FILTER),
    costing_method=choice(
        "Value method",
        CostingMethod,
        default=CostingMethod.WEIGHTED_AVERAGE,
        uses=Use.FORM | Use.FILE,
    ),
    currency_code=currency("Currency", uses=Use.FORM | Use.FILE),
    standard_cost=restricted(
        amount("Fixed price", currency="currency_code", uses=Use.FORM),
        "inventory.cost.read",
    ),
    track_lots=flag("By lot", False, uses=Use.FORM),
    track_serials=flag("By serial number", False, uses=Use.FORM),
    is_purchased=flag("Bought", True, uses=Use.FORM),
    is_sold=flag("Sold", True, uses=Use.FORM),
    reorder_at=quantity("Reorder at", uses=Use.FORM),
    lowest_stock=quantity("Lowest stock", uses=Use.FORM),
    stock_account=text_field("Stock account", 36, uses=Use.FORM),
    cost_account=text_field("Cost account", 36, uses=Use.FORM),
    is_active=flag("Active", True, uses=_SHOWN | Use.FILTER, switches=True),
)

existing(
    Warehouse,
    kind(
        "warehouse",
        "Warehouse",
        read="inventory.warehouse.read",
        change="inventory.warehouse.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="is_active",
        same_record=("code",),
    ),
    forms=True,
    code=text_field("Code", 64, uses=_SHOWN | Use.SEARCH, fixed=True),
    name=text_field("Name", 160, uses=_SHOWN | Use.SEARCH),
    description=text_field("Description", uses=Use.FORM),
    allows_receipts=flag("Receives", True, uses=Use.FORM),
    allows_issues=flag("Sends out", True, uses=Use.FORM),
    allow_negative=flag("May go below zero", False, uses=Use.FORM),
    is_active=flag("Active", True, uses=_SHOWN | Use.FILTER, switches=True),
    is_default=flag("Default", False, uses=Use.LIST | Use.FILE),
    holds_transit=flag("Goods on the way", False, uses=Use.LIST | Use.FILE),
    holder_employee=reference(
        "Held by (staff)",
        why="people may be absent: whose stock this place is",
        of="people.employee",
        uses=Use.FORM | Use.PAGE | Use.FILTER,
    ),
    holder_installer=reference(
        "Held by (installer)",
        why="buying may be absent: whose stock this place is",
        of="procurement.vendor_person",
        uses=Use.FORM | Use.PAGE | Use.FILTER,
    ),
    holder_vehicle=reference(
        "Held in vehicle",
        why="assets may be absent: whose stock this place is",
        of="assets.vehicle",
        uses=Use.FORM | Use.PAGE | Use.FILTER,
    ),
)


class WarehousePlace(Record):
    """A bin or place in a warehouse; it names where, it counts nothing."""

    __tablename__ = "warehouse_places"
    __kind__ = kind(
        "warehouse_place",
        "Place in warehouse",
        read="inventory.warehouse_place.read",
        change="inventory.warehouse_place.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        plural="Places in warehouses",
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "warehouse", "code", name="uq_warehouse_places_code"
        ),
        {"schema": SCHEMA},
    )

    warehouse: Mapped[UUID] = link("warehouse", "Warehouse", uses=_SHOWN | Use.FILTER)
    code: Mapped[str] = text_field("Code", 40, uses=_SHOWN | Use.SEARCH)
    name: Mapped[str] = text_field("Name", 160, uses=_SHOWN)
    zone: Mapped[str | None] = text_field("Zone", 80, uses=Use.FORM)
    no_picking: Mapped[bool] = flag("Closed for picking", False, uses=Use.FORM)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN, switches=True)


existing(
    Serial,
    kind(
        "serial_number",
        "Serial number",
        read="inventory.serial_number.read",
        change="inventory.serial_number.change",
        lifecycle=none("moved only by stock movements"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="serial_number",
        ends=kept("stock history, written by stock movements"),
    ),
    serial_number=text_field("Number", 160, uses=_SHOWN | Use.SEARCH),
    item_id=link("item", "Item", uses=_SHOWN | Use.FILTER),
    warehouse_id=link("warehouse", "Warehouse", uses=_SHOWN | Use.FILTER),
    status=text_field("Status", 24, uses=_SHOWN | Use.FILTER),
    condition=link("return_condition", "Condition", uses=_SHOWN | Use.FILTER),
)


existing(
    Lot,
    kind(
        "lot",
        "Lot",
        read="inventory.lot.read",
        change="inventory.lot.change",
        lifecycle=none("made and moved only by stock movements"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="code",
        ends=kept("stock history, written by stock movements"),
    ),
    code=text_field("Lot", 100, uses=_SHOWN | Use.SEARCH),
    item_id=link("item", "Item", uses=_SHOWN | Use.FILTER),
    status=text_field("Status", 24, uses=_SHOWN | Use.FILTER),
)


class StockPostingAccounts(Record):
    """Where stock is booked: one row per company. ``books`` off: stock keeps
    its value and nothing goes to a ledger."""

    __tablename__ = "stock_posting_accounts"
    __kind__ = kind(
        "stock_posting",
        "Stock account set",
        read="inventory.stock_posting.read",
        change="inventory.stock_posting.change",
        lifecycle=none("one per company"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("one for the company: where stock is booked"),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_stock_posting_accounts_company"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text_field("Name", 80, uses=_SHOWN)
    books: Mapped[bool] = flag("Book stock in the ledger", True, uses=Use.FORM)
    stock_account: Mapped[str | None] = text_field("Stock", 36, uses=Use.FORM)
    cost_account: Mapped[str | None] = text_field("Cost of goods", 36, uses=Use.FORM)
    intake_account: Mapped[str | None] = text_field(
        "Received, not yet billed", 36, uses=Use.FORM
    )
    adjustment_account: Mapped[str | None] = text_field(
        "Count and correction", 36, uses=Use.FORM
    )
    difference_account: Mapped[str | None] = text_field(
        "Stock difference", 36, uses=Use.FORM
    )


class StockDocument(Record):
    """The one road that changes a quantity: a receipt, issue, transfer, count or
    correction with lines, booked once and undone by reversing."""

    __tablename__ = "stock_documents"
    __kind__ = kind(
        "stock_movement",
        "Stock movement",
        read="inventory.stock_movement.read",
        change="inventory.stock_movement.change",
        lifecycle=steps(
            "status",
            start=DocumentStatus.DRAFT.value,
            running=(DocumentStatus.DRAFT.value,),
            actions=(
                action(
                    "approve",
                    "Approve the count",
                    right="inventory.stock_movement.approve",
                    from_states=(DocumentStatus.DRAFT.value,),
                    sets=("approved_on",),
                    optional=("approved_on",),
                    undone_by="cancel",
                ),
                action(
                    "confirm",
                    "Confirm for issue",
                    right="inventory.stock_movement.book",
                    from_states=(DocumentStatus.DRAFT.value,),
                    sets=("approved_on",),
                    optional=("approved_on",),
                    undone_by="cancel",
                ),
                action(
                    "book",
                    "Book",
                    right="inventory.stock_movement.book",
                    from_states=(DocumentStatus.DRAFT.value,),
                    to=DocumentStatus.BOOKED.value,
                    undone_by="reverse",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="inventory.stock_movement.cancel",
                        from_states=(DocumentStatus.DRAFT.value,),
                        to=DocumentStatus.CANCELLED.value,
                        undone_by="can't be undone: nothing was booked; make a new one",
                    )
                ),
                reverse(
                    right="inventory.stock_movement.reverse",
                    from_states=(DocumentStatus.BOOKED.value,),
                    to=DocumentStatus.REVERSED.value,
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        must=(
            must("lines:stock_movement_line", at="book", checked_in_code=True),
            must(
                "explanation",
                at="book",
                when=(("movement", "is", "correction"),),
                checked_in_code=True,
            ),
        ),
        ends=kept("A movement is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_stock_documents_number"),
        # One standing movement for one causing record (D-55).
        Index(
            "uq_stock_documents_cause",
            "tenant_id",
            "caused_by_kind",
            "caused_by",
            unique=True,
            postgresql_where=text(
                "caused_by IS NOT NULL AND status IN ('draft', 'booked')"
            ),
            sqlite_where=text(
                "caused_by IS NOT NULL AND status IN ('draft', 'booked')"
            ),
        ),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="stock_movement", prefix="SM", length=40
    )
    movement: Mapped[DocumentKind] = choice(
        "Kind", DocumentKind, uses=_SHOWN | Use.FILTER
    )
    happened_on: Mapped[date] = day("Date", uses=_SHOWN | Use.FILTER)
    from_warehouse: Mapped[UUID | None] = link("warehouse", "From", uses=_SHOWN)
    to_warehouse: Mapped[UUID | None] = link("warehouse", "To", uses=_SHOWN)
    explanation: Mapped[str | None] = text_field("Explanation", uses=Use.FORM)
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="projects are optional; what was handed out for one is its cost",
        uses=Use.FILE | Use.FILTER,
    )
    reference: Mapped[str | None] = text_field("Reference", 120, uses=Use.FORM)
    caused_by_kind: Mapped[str | None] = text_field("Caused by", 60, uses=Use.FILE)
    caused_by: Mapped[str | None] = text_field("Cause", 36, uses=Use.FILE)
    approved_on: Mapped[date | None] = day("Approved on", uses=Use.LIST)
    #: The count as it was approved, or the issue as it was confirmed, and by whom.
    approved_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_by_ref: Mapped[str | None] = mapped_column(String(36), nullable=True)
    #: Everyone who made or changed the count, set by the server.
    counted_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Why the books refused to book this draft by itself; cleared on confirming.
    refused_why: Mapped[str | None] = text_field(
        "Why it couldn't be booked", 500, uses=Use.LIST
    )
    status: Mapped[DocumentStatus] = choice(
        "Status",
        DocumentStatus,
        default=DocumentStatus.DRAFT,
        uses=_SHOWN | Use.FILTER,
    )


#: The line's own column is named ``quantity``; the helper needs another name.
_figure = quantity


class StockDocumentLine(Record):
    """``quantity``: the amount moved; for a count what was counted; for a
    correction a signed difference."""

    __tablename__ = "stock_document_lines"
    __kind__ = kind(
        "stock_movement_line",
        "Movement line",
        read="inventory.stock_movement_line.read",
        change="inventory.stock_movement_line.change",
        lifecycle=none("moves with its document"),
        sees=THROUGH_PARENT,
        parent="document",
        numbered=True,
        title="line",
        ends=removed_only("when its movement is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    document: Mapped[UUID] = link("stock_movement", "Stock movement", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    item: Mapped[UUID] = link("item", "Item", uses=_SHOWN)
    quantity: Mapped[Decimal] = _figure("Quantity", minimum=None, uses=_SHOWN)
    currency_code: Mapped[str | None] = currency("Currency", uses=Use.FORM)
    unit_cost: Mapped[Decimal | None] = restricted(
        amount("Cost per unit", currency="currency_code", uses=Use.FORM),
        "inventory.cost.read",
    )
    #: Pieces that are already there are chosen from their list; only a lot
    #: coming in for the first time is typed.
    lot: Mapped[UUID | None] = link("lot", "Lot", uses=Use.FORM)
    lot_code: Mapped[str | None] = text_field("New lot", 100, uses=Use.FORM)
    serial: Mapped[UUID | None] = link("serial_number", "Serial number", uses=Use.FORM)
    serial_numbers: Mapped[str | None] = text_field("Serial numbers", uses=Use.FORM)
    #: Said of pieces that come back; a condition that is not free holds them.
    condition: Mapped[UUID | None] = link("return_condition", "Condition", uses=_SHOWN)
    place: Mapped[UUID | None] = link("warehouse_place", "Place", uses=Use.FORM)
    reservation: Mapped[str | None] = text_field("Reservation", 36, uses=Use.FORM)
    cause_line: Mapped[str | None] = text_field("Caused by line", 36, uses=Use.FILE)
    #: An issue of goods used for a line somebody sold, from whatever stock.
    sold_line: Mapped[UUID | None] = reference(
        "Sold line", why="the line is the sales module's"
    )
    #: "Received, not yet billed" of the delivery this line brings in, sends back
    #: or reprices; the server's. Empty: the account set today.
    intake_account: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Worked out when booked; no form writes them.
    expected: Mapped[Decimal | None] = _figure("Should be", minimum=None, uses=Use.LIST)
    value: Mapped[Decimal | None] = restricted(
        _figure("Value", minimum=None, uses=Use.LIST), "inventory.cost.read"
    )
    #: Stock value in two decimals, and what the price differs from it.
    booked_value: Mapped[Decimal | None] = restricted(
        _figure("Booked value", minimum=None, uses=Use.LIST), "inventory.cost.read"
    )
    difference: Mapped[Decimal | None] = restricted(
        _figure("Difference", minimum=None, uses=Use.LIST), "inventory.cost.read"
    )
    #: Value a reversal could not leave on the stock; booked to the difference.
    remainder: Mapped[Decimal | None] = restricted(
        _figure("Reversal remainder", minimum=None, uses=Use.LIST),
        "inventory.cost.read",
    )


existing(
    StockBalance,
    kind(
        "stock_balance",
        "Stock in a warehouse",
        read="inventory.stock_balance.read",
        change="inventory.stock_balance.change",
        lifecycle=none("the stored sum of the movements"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="item_id",
        plural="Stock on hand",
        ends=kept("stock history, written by stock movements"),
    ),
    forms=False,
    item_id=link("item", "Item", uses=_SHOWN | Use.FILTER),
    warehouse_id=link("warehouse", "Warehouse", uses=_SHOWN | Use.FILTER),
    quantity_on_hand=quantity("On hand", uses=_SHOWN, minimum=None),
    quantity_reserved=quantity("Held", uses=_SHOWN),
    total_value=restricted(
        quantity("Value", uses=_SHOWN, minimum=None), "inventory.cost.read"
    ),
)


existing(
    StockReservation,
    kind(
        "stock_reservation",
        "Stock reservation",
        read="inventory.stock_reservation.read",
        change="inventory.stock_reservation.change",
        lifecycle=none("moved by reserving, handing out and release"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="item_id",
        plural="Stock held for orders",
        ends=kept("stock history, written by stock movements"),
    ),
    forms=False,
    item_id=link("item", "Item", uses=_SHOWN | Use.FILTER),
    warehouse_id=link("warehouse", "Warehouse", uses=_SHOWN | Use.FILTER),
    lot_id=link("lot", "Lot", uses=_SHOWN),
    demand_source=text_field("For", 120, uses=_SHOWN | Use.FILTER),
    quantity_reserved=quantity("Reserved", uses=_SHOWN),
    quantity_fulfilled=quantity("Handed out", uses=_SHOWN),
    quantity_released=quantity("Let go", uses=_SHOWN),
    expires_at=moment("Holds until", uses=_SHOWN),
    status=text_field("Status", 32, uses=_SHOWN | Use.FILTER),
)


class StockLevel(Record):
    """Below ``reorder_at`` an item is low in a warehouse, or in all of them
    together when none is named. ``low`` is kept by the level check."""

    __tablename__ = "stock_levels"
    __kind__ = kind(
        "stock_level",
        "Stock level",
        read="inventory.stock_level.read",
        change="inventory.stock_level.change",
        ends=kept("Empty its reorder point and nothing watches it."),
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="item",
        same_record=("item", "warehouse"),
    )
    __table_args__ = (
        Index(
            "uq_stock_levels_warehouse",
            "tenant_id",
            "item",
            "warehouse",
            unique=True,
            postgresql_where=text("warehouse IS NOT NULL"),
            sqlite_where=text("warehouse IS NOT NULL"),
        ),
        Index(
            "uq_stock_levels_all",
            "tenant_id",
            "item",
            unique=True,
            postgresql_where=text("warehouse IS NULL"),
            sqlite_where=text("warehouse IS NULL"),
        ),
        {"schema": SCHEMA},
    )

    item: Mapped[UUID] = link("item", "Item", uses=_SHOWN | Use.FILTER)
    warehouse: Mapped[UUID | None] = link(
        "warehouse", "Warehouse", uses=_SHOWN | Use.FILTER
    )
    reorder_at: Mapped[Decimal] = quantity("Low at or below", uses=_SHOWN)
    low: Mapped[bool] = flag("Low", False, uses=Use.LIST | Use.FILTER)
    low_since: Mapped[date | None] = day("Low since", uses=Use.LIST | Use.FILE)


class RequestStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    ISSUED = "issued"
    CANCELLED = "cancelled"


def _asked_of(ctx: Any, record_id: UUID) -> Any:
    """The applications that answer requests, to choose where there are two."""
    from dotmac_inventory.store_request import asked_of

    return asked_of(ctx, record_id)


def _request_right(word: str) -> str:
    return f"inventory.material_request.{word}"


class MaterialRequest(Record):
    """Somebody asks the store for material. The store's issue movements are
    what takes it out; this record follows them."""

    __tablename__ = "material_requests"
    __kind__ = kind(
        "material_request",
        "Material request",
        read="inventory.material_request.read",
        change="inventory.material_request.change",
        lifecycle=steps(
            "status",
            start=RequestStatus.DRAFT.value,
            running=("draft", "submitted", "approved"),
            actions=(
                action(
                    "submit",
                    "Submit",
                    right=_request_right("submit"),
                    from_states=("draft",),
                    to="submitted",
                    undone_by="send_back",
                ),
                action(
                    "approve",
                    "Approve",
                    right=_request_right("approve"),
                    from_states=("submitted",),
                    to="approved",
                    decides=True,
                    undone_by="cancel",
                ),
                lets_go(
                    action(
                        "send_back",
                        "Send back",
                        right=_request_right("approve"),
                        from_states=("submitted",),
                        to="draft",
                        reason=True,
                        decides=True,
                        undone_by="submit",
                    )
                ),
                action(
                    "ask_to_buy",
                    "What's short: ask to buy",
                    right=_request_right("ask_to_buy"),
                    from_states=("approved",),
                    asks={
                        "procurement.purchase_request.create": asked(
                            fill={"material_request_id": "id"}
                        )
                    },
                    needs=True,
                    undone_by="can't be undone here: cancel the purchase request",
                ),
                action(
                    "fulfil",
                    "Mark issued",
                    right="inventory.stock_movement.book",
                    from_states=("approved",),
                    to="issued",
                    undone_by="reopen",
                ),
                action(
                    "reopen",
                    "Open again",
                    right="inventory.stock_movement.reverse",
                    from_states=("issued",),
                    to="approved",
                    undone_by="fulfil",
                ),
                # who asked, until it is approved (requests.py says who)
                lets_go(
                    action(
                        "take_back",
                        "Take back",
                        right="inventory.material_request.change",
                        from_states=("draft", "submitted"),
                        to="cancelled",
                        undone_by="can't be undone: make a new one",
                    )
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right=_request_right("cancel"),
                        from_states=("draft", "submitted", "approved"),
                        to="cancelled",
                        reason=True,
                        undone_by=(
                            "can't be undone: what was issued stays issued; make a new one"
                        ),
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        from_file="A draft only: nothing is submitted or decided by it.",
        must=(
            must("lines:material_request_line", at="submit", checked_in_code=True),
            must(
                "to_warehouse",
                at="submit",
                when=(("visit_id", "not_empty", ""),),
                checked_in_code=True,
            ),
        ),
        ends=kept("A request is fulfilled or cancelled; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_material_requests_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="material_request", prefix="MR", length=40
    )
    warehouse: Mapped[UUID] = link("warehouse", "From store", uses=_SHOWN | Use.FILTER)
    #: Given: the material is moved there and used from there, not issued here.
    to_warehouse: Mapped[UUID | None] = link("warehouse", "Deliver to", uses=_SHOWN)
    needed_by: Mapped[date | None] = day("Needed by", uses=_SHOWN)
    #: The person who made it, set by the server: who is told how it went.
    asked_by_ref: Mapped[str | None] = text_field("Asked by", 36, uses=Use.FILE)
    explanation: Mapped[str | None] = text_field("What for", uses=Use.FORM)
    visit_id: Mapped[UUID | None] = reference(
        "Visit",
        why="work orders are optional; the visit that asked",
        of="work_orders.visit",
        kept="visit_name",
        uses=Use.CREATE | Use.LIST | Use.FILTER,
    )
    #: The visit's number, as it was when named: the store reads it here and
    #: need not see the visit.
    visit_name: Mapped[str | None] = text_field(
        "Visit number", 200, uses=Use.LIST | Use.PAGE | Use.FILE
    )
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="projects are optional; the project that asked",
        of="projects.project",
        kept="project_name",
        uses=Use.CREATE | Use.LIST | Use.FILTER,
    )
    project_name: Mapped[str | None] = text_field("Project name", 200, uses=Use.FILE)
    #: A job of the other application the material is for
    #: (``dotmac_kernel.other_work``).
    other_work_name: Mapped[str | None] = text_field(
        "Job in the other system", 200, uses=_SHOWN
    )
    other_work_state: Mapped[OtherWorkState | None] = choice(
        "Job checked", OtherWorkState, uses=Use.PAGE
    )
    other_work_connection: Mapped[UUID | None] = reference(
        "Connection", why="the integrator's connection, kept as it was"
    )
    other_work_kind: Mapped[str | None] = text_field("Job kind", 20)
    other_work_id: Mapped[str | None] = text_field("Job there", 64)
    other_work_number: Mapped[str | None] = text_field("Job number", 60)
    status: Mapped[RequestStatus] = choice(
        "Status",
        RequestStatus,
        default=RequestStatus.DRAFT,
        uses=_SHOWN | Use.FILTER,
    )


other_work.boxed(MaterialRequest)


class MaterialRequestLine(Record):
    __tablename__ = "material_request_lines"
    __kind__ = kind(
        "material_request_line",
        "Request line",
        read="inventory.material_request_line.read",
        change="inventory.material_request_line.change",
        lifecycle=none("moves with its request"),
        sees=THROUGH_PARENT,
        parent="request",
        numbered=True,
        title="line",
        ends=removed_only("when its request is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    request: Mapped[UUID] = link("material_request", "Material request", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    item: Mapped[UUID] = link("item", "Item", uses=_SHOWN)
    quantity: Mapped[Decimal] = _figure("Quantity", uses=_SHOWN)


class StockDemand(Record):
    """A line somebody else sold that the store is to hand out."""

    __tablename__ = "stock_demands"
    __kind__ = kind(
        "stock_demand",
        "Ordered line",
        read="inventory.stock_demand.read",
        change="inventory.stock_demand.change",
        lifecycle=none("cancelled or not; delivery is read from the movements"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="item",
        plural="Ordered from stock",
        ends=kept("somebody else's order, ended by cancelling it"),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "line_id", name="uq_stock_demands_line"),
        {"schema": SCHEMA},
    )

    item: Mapped[UUID] = link("item", "Item", uses=Use.LIST | Use.FILE | Use.FILTER)
    order_id: Mapped[UUID] = reference(
        "Order", why="the order is the sales module's", uses=Use.FILE | Use.FILTER
    )
    line_id: Mapped[UUID] = reference(
        "Order line", why="the line is the sales module's", uses=Use.FILE
    )
    quantity: Mapped[Decimal] = _figure("Ordered", uses=Use.LIST | Use.FILE)
    cancelled: Mapped[bool] = flag("Cancelled", False, uses=Use.LIST | Use.FILTER)


# So a page offers its form: the number is given by the server.
MaterialRequest.__table__.c.number.default = ColumnDefault("")


# So a page offers its form: the number is given by the server.
StockDocument.__table__.c.number.default = ColumnDefault("")


@event.listens_for(Session, "before_flush")
def _default_warehouse(
    session: Session, flush_context: object, instances: object
) -> None:
    """A request that names no warehouse asks the default one."""
    for row in list(session.new):
        if isinstance(row, MaterialRequest) and not row.warehouse:
            with session.no_autoflush:
                found = session.scalar(
                    select(Warehouse.id).where(
                        Warehouse.tenant_id == row.tenant_id,
                        Warehouse.is_default,
                        Warehouse.is_active,
                    )
                )
            if found is None:
                raise BadRequestError("Say which warehouse is asked.")
            row.warehouse = found


# Left empty on a form, it is filled above.
MaterialRequest.__table__.c.warehouse.default = ColumnDefault(None)


@event.listens_for(Session, "before_flush")
def _value_method(session: Session, flush_context: object, instances: object) -> None:
    """A new item can be issued later: a lot cost needs lots, a fixed price
    needs the price."""
    for item in session.new:
        if not isinstance(item, Item):
            continue
        if item.costing_method in (
            CostingMethod.FIFO,
            CostingMethod.SPECIFIC_IDENTIFICATION,
        ):
            item.track_lots = True
        if (
            item.costing_method == CostingMethod.STANDARD_COST
            and item.standard_cost is None
        ):
            raise BadRequestError("A fixed-price item needs its price.")


@event.listens_for(Session, "before_flush")
def _listed_unit(session: Session, flush_context: object, instances: object) -> None:
    """An item counts in a unit from the list, once the company has a list."""
    for item in (*session.new, *session.dirty):
        if not isinstance(item, Item) or not (
            item in session.new or inspect(item).attrs.base_uom.history.has_changes()
        ):
            continue
        with session.no_autoflush:
            units = select(Unit.id).where(Unit.tenant_id == item.tenant_id)
            listed = units.where(Unit.code == item.base_uom, Unit.active.is_(True))
            if session.scalar(units.limit(1)) and not session.scalar(listed):
                raise BadRequestError(f"{item.base_uom} is not a unit in use.")


class StoreRequestShare(Base):
    """A sent request as the application that is asked reads it; ``id`` is the
    request's own. No price, supplier, customer, name of a person or job title.
    Kept by ``store_request_share``."""

    __tablename__ = "store_request_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_store_request_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = _tenant_id()
    #: The only application that reads it; not sent.
    application: Mapped[str] = mapped_column(String(120), nullable=False)
    number: Mapped[str] = mapped_column(String(40), nullable=False)
    asks_for: Mapped[str] = mapped_column(String(8), nullable=False)
    job_kind: Mapped[str | None] = mapped_column(String(8))
    job_id: Mapped[str | None] = mapped_column(String(36))
    job_number: Mapped[str | None] = mapped_column(String(60))
    project: Mapped[str | None] = mapped_column(String(36))
    store_code: Mapped[str | None] = mapped_column(String(64))
    needed_by: Mapped[date | None] = mapped_column(Date())
    priority: Mapped[str] = mapped_column(String(6), nullable=False)
    what_for: Mapped[str | None] = mapped_column(Text())
    #: The asker as the asked application knows its own staff; else nothing.
    asker: Mapped[str | None] = mapped_column(String(80))
    lines: Mapped[list[Any]] = mapped_column(JSON(), nullable=False)
    #: What was last heard of it, so that a restored reader does nothing twice.
    answered: Mapped[str | None] = mapped_column(String(12))
    #: Why it is asked to be withdrawn; none: it isn't.
    withdraw: Mapped[str | None] = mapped_column(String(300))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class StoreRequestAnswerShare(Base):
    """What became of a received request, as the application that asked reads
    it; ``id`` is the received row's. Kept by ``store_request_answer_share``."""

    __tablename__ = "store_request_answer_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_store_request_answer_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = _tenant_id()
    #: The only application that reads it; not sent.
    application: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Their id of the request.
    request: Mapped[str] = mapped_column(String(80), nullable=False)
    number: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(300))
    expected_on: Mapped[date | None] = mapped_column(Date())
    lines: Mapped[list[Any]] = mapped_column(JSON(), nullable=False)
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class StoreRequestTaken(Base, TimestampMixin):
    """Another application's request as it was received here, and the record of
    ours that was made of it."""

    __tablename__ = "store_requests_taken"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_store_requests_taken_id"),
        UniqueConstraint(
            "tenant_id",
            "application",
            "other_id",
            name="uq_store_requests_taken_sender",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    application: Mapped[str] = mapped_column(String(120), nullable=False)
    other_id: Mapped[str] = mapped_column(String(80), nullable=False)
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    number: Mapped[str] = mapped_column(String(40), nullable=False)
    #: The request as first received; a later, other one changes nothing.
    sent: Mapped[dict[str, Any]] = mapped_column(JSON(), nullable=False)
    answered: Mapped[str | None] = mapped_column(String(12))
    #: Heard as issued or further already: made as a draft, for a person.
    held: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    made_kind: Mapped[str | None] = mapped_column(String(8))
    made_id: Mapped[UUID | None] = mapped_column(Uuid())
    made_number: Mapped[str | None] = mapped_column(String(80))
    #: Why nothing was made; said to them and never tried again.
    refused_why: Mapped[str | None] = mapped_column(String(300))
    #: Why it waits here, or what a person should compare.
    note: Mapped[str | None] = mapped_column(String(300))


# The three tables a request between two applications passes through. No page
# shows them: each is read through its list with a key, or by the job.
existing(
    StoreRequestShare,
    kind(
        "store_request_share",
        "Request told to another application",
        read="inventory.store_request.share",
        change="inventory.store_request.share",
        lifecycle=none("kept by a job from the sent requests"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("A row stays and says what the request says now."),
        no_import="only the program writes these",
        screen_only="the other application reads these through its own list",
        made_by=("inventory.store_request_share",),
    ),
    number=text_field("Number", 40, uses=Use.LIST),
)
existing(
    StoreRequestAnswerShare,
    kind(
        "store_request_answer_share",
        "Answer told to another application",
        read="inventory.store_request_answer.share",
        change="inventory.store_request_answer.share",
        lifecycle=none("kept by a job from what became of their request"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="request",
        ends=kept("A row stays and says the latest answer."),
        no_import="only the program writes these",
        screen_only="the other application reads these through its own list",
        made_by=("inventory.store_requests_taken",),
    ),
    request=text_field("Their request", 80, uses=Use.LIST),
)
existing(
    StoreRequestTaken,
    kind(
        "store_request_taken",
        "Request received from another application",
        # the key right of the list that answers it: no page shows these
        read="inventory.store_request_answer.share",
        change="inventory.store_request_answer.share",
        lifecycle=none("as it arrived, with what was made of it here"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("What another application sent is kept."),
        no_import="only the other application sends these",
        no_export="the other application's records are taken out there",
        made_by=("dotmac_inventory.store_request_taken:take",),
    ),
    number=text_field("Number", 40, uses=Use.LIST),
)


class StoreRequestSort(StrEnum):
    MATERIAL = "material"
    BUY = "buy"


class StoreRequestPriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class StoreRequestStatus(StrEnum):
    """Sub's own steps end at "sent"; what follows is the other application's
    answer or a withdrawal."""

    DRAFT = "draft"
    WAITING = "waiting"
    SENT = "sent"
    WITHDRAWING = "withdrawing"
    FINISHED = "finished"
    REFUSED = "refused"
    WITHDRAWN = "withdrawn"


#: Held by nobody: only the job that follows an answer.
STORE_FOLLOW: Final = "inventory.store_request.follow"


def _heard(
    code: str,
    label: str,
    before: str | tuple[str, ...],
    after: str,
    undone: str,
    reason: bool = False,
) -> Any:
    return action(
        code,
        label,
        right=STORE_FOLLOW,
        from_states=(before,) if isinstance(before, str) else before,
        to=after,
        reason=reason,
        job_only=True,
        undone_by=undone,
    )


#: Sees and withdraws one's own, and asks. Sees all. Approves before sending.
STORE_ASK: Final = "inventory.store_request.ask"
STORE_READ_ALL: Final = "inventory.store_request.read_all"
STORE_APPROVE: Final = "inventory.store_request.approve"


class StoreRequest(Record):
    """Material asked of another application's store, or something it is asked
    to buy. It only says what was asked: nothing here is issued, bought or
    reserved, and what became of it is the other application's."""

    __tablename__ = "store_requests"
    __kind__ = kind(
        "store_request",
        "Request to the store",
        plural="Requests to the store",
        read="inventory.store_request.read",
        change=STORE_ASK,
        lifecycle=steps(
            "status",
            start=StoreRequestStatus.DRAFT.value,
            running=("draft", "waiting", "sent", "withdrawing"),
            actions=(
                action(
                    "submit",
                    "Send for approval",
                    right=STORE_ASK,
                    from_states=("draft",),
                    to="waiting",
                    ask={"ask_of": suggested("Ask", of=_asked_of)},
                    optional=("ask_of",),
                    undone_by="send_back",
                ),
                action(
                    "send",
                    "Send",
                    right=STORE_ASK,
                    from_states=("draft",),
                    to="sent",
                    ask={"ask_of": suggested("Ask", of=_asked_of)},
                    optional=("ask_of",),
                    undone_by="can't be taken back: ask to withdraw it",
                ),
                action(
                    "approve",
                    "Approve and send",
                    right=STORE_APPROVE,
                    from_states=("waiting",),
                    to="sent",
                    decides=True,
                    undone_by="can't be taken back: ask to withdraw it",
                ),
                lets_go(
                    action(
                        "send_back",
                        "Send back",
                        right=STORE_APPROVE,
                        from_states=("waiting",),
                        to="draft",
                        reason=True,
                        decides=True,
                        undone_by="submit",
                    )
                ),
                lets_go(
                    action(
                        "withdraw",
                        "Withdraw",
                        right=STORE_ASK,
                        from_states=("draft", "waiting"),
                        to="withdrawn",
                        reason=True,
                        undone_by="can't be undone: make a new one",
                    )
                ),
                lets_go(
                    action(
                        "ask_withdraw",
                        "Ask to withdraw",
                        right=STORE_ASK,
                        from_states=("sent",),
                        to="withdrawing",
                        reason=True,
                        undone_by="can't be taken back: the other side decides",
                    )
                ),
                # what the asked application answered; a job presses these
                _heard(
                    "finish",
                    "Finished there",
                    ("sent", "withdrawing"),
                    "finished",
                    "reopen",
                ),
                lets_go(
                    _heard(
                        "withdrawn_there",
                        "Withdrawn there",
                        # "sent": it went on, and was ended after all
                        ("sent", "withdrawing"),
                        "withdrawn",
                        "can't be undone: make a new one",
                    )
                ),
                _heard(
                    "goes_on",
                    "Not withdrawn there: it goes on",
                    "withdrawing",
                    "sent",
                    "can't be undone: it was not withdrawn there",
                ),
                _heard("reopen", "Open again there", "finished", "sent", "finish"),
                lets_go(
                    _heard(
                        "refuse",
                        "Refused there",
                        "sent",
                        "refused",
                        "can't be undone: make a new one",
                        reason=True,
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        no_import="asked one at a time, by the person who needs it",
        must=(must("lines:store_request_line", at="send", checked_in_code=True),),
        ends=kept("A request is finished, refused or withdrawn; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_store_requests_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="store_request", prefix="SR", length=40
    )
    asks_for: Mapped[StoreRequestSort] = choice(
        "Asks for",
        StoreRequestSort,
        default=StoreRequestSort.MATERIAL,
        uses=_SHOWN | Use.FILTER,
    )
    visit_id: Mapped[UUID | None] = reference(
        "Visit",
        why="work orders are optional; the visit that asks",
        of="work_orders.visit",
        kept="visit_name",
        uses=Use.CREATE | Use.CHANGE | Use.LIST | Use.FILTER,
    )
    visit_name: Mapped[str | None] = text_field("Visit name", 200, uses=Use.FILE)
    ticket_id: Mapped[UUID | None] = reference(
        "Ticket",
        why="ticketing is optional; the ticket that asks",
        of="ticketing.ticket",
        of_variant=True,
        kept="ticket_name",
        uses=Use.CREATE | Use.CHANGE | Use.LIST | Use.FILTER,
    )
    ticket_name: Mapped[str | None] = text_field("Ticket name", 200, uses=Use.FILE)
    task_id: Mapped[UUID | None] = reference(
        "Task",
        why="projects are optional; the task that asks",
        of="projects.task",
        kept="task_name",
        uses=Use.CREATE | Use.CHANGE | Use.LIST | Use.FILTER,
    )
    task_name: Mapped[str | None] = text_field("Task name", 200, uses=Use.FILE)
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="projects are optional; the project that asks",
        of="projects.project",
        kept="project_name",
        uses=Use.CREATE | Use.CHANGE | Use.LIST | Use.FILTER,
    )
    project_name: Mapped[str | None] = text_field("Project name", 200, uses=Use.FILE)
    #: Chosen from their stock list (the form and "Choose the store"); empty at
    #: the making: the usual store.
    store_code: Mapped[str | None] = text_field("Store", 64, uses=Use.PAGE)
    needed_by: Mapped[date | None] = day("Needed by", uses=_SHOWN)
    priority: Mapped[StoreRequestPriority] = choice(
        "Priority",
        StoreRequestPriority,
        default=StoreRequestPriority.NORMAL,
        uses=_SHOWN | Use.FILTER,
    )
    what_for: Mapped[str | None] = text_field(
        "What for (the store reads this)", uses=Use.FORM
    )
    #: The application asked; said when it is sent and fixed from then on.
    application: Mapped[str | None] = text_field("Asked of", 120, uses=Use.LIST)
    #: The person who made it, set by the server.
    asked_by_ref: Mapped[str | None] = text_field("Asked by", 36, uses=Use.FILE)
    sent_at: Mapped[datetime | None] = moment("Sent at", uses=Use.LIST)
    #: Why it was asked to be withdrawn; set once.
    withdraw_reason: Mapped[str | None] = text_field("Withdrawal", 300, uses=Use.PAGE)
    #: What the asked application last answered; written by its flow only.
    #: The code heard; a page says it in words ("Their answer", computed).
    answer_state: Mapped[str | None] = text_field(
        "Their answer (code)", 12, uses=Use.FILE
    )
    answer_number: Mapped[str | None] = text_field("Their number", 80, uses=Use.LIST)
    answer_reason: Mapped[str | None] = text_field("They say", 300, uses=Use.LIST)
    answer_expected_on: Mapped[date | None] = day("Expected", uses=Use.LIST)
    #: When that was heard: it stands while nothing newer is said.
    answer_heard_at: Mapped[datetime | None] = moment("Answer of", uses=Use.LIST)
    status: Mapped[StoreRequestStatus] = choice(
        "Status",
        StoreRequestStatus,
        default=StoreRequestStatus.DRAFT,
        uses=_SHOWN | Use.FILTER,
    )


class StoreRequestLine(Record):
    """An item of the other application's list, or, to buy, one's own words."""

    __tablename__ = "store_request_lines"
    __kind__ = kind(
        "store_request_line",
        "Line asked of the store",
        plural="Lines asked of the store",
        read="inventory.store_request_line.read",
        change="inventory.store_request_line.change",
        lifecycle=none("moves with its request"),
        sees=THROUGH_PARENT,
        parent="request",
        numbered=True,
        title="line",
        no_import="asked with its request",
        ends=removed_only("when its request is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    request: Mapped[UUID] = link("store_request", "Request to the store", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    item_row: Mapped[UUID | None] = link(
        "other_stock", "Item in their list", uses=_SHOWN, only={"what": "item"}
    )
    words: Mapped[str | None] = text_field("In own words (only to buy)", 200)
    code: Mapped[str | None] = text_field("Code", 80, uses=Use.PAGE)
    item_name: Mapped[str | None] = text_field("Item", 200, uses=Use.LIST)
    unit: Mapped[str | None] = text_field("Unit", 32, uses=_SHOWN)
    quantity: Mapped[Decimal] = _figure("Quantity", uses=_SHOWN)
    note: Mapped[str | None] = text_field("Note (the store reads this)", 500)
    #: As the asked application last counted them.
    issued: Mapped[Decimal | None] = _figure(
        "Issued there", minimum=None, uses=Use.LIST
    )
    to_come: Mapped[Decimal | None] = _figure(
        "Still to come", minimum=None, uses=Use.LIST
    )
    serials: Mapped[str | None] = text_field("Serial numbers", uses=Use.LIST)


# So a page offers its form: the number is given by the server.
StoreRequest.__table__.c.number.default = ColumnDefault("")


class StockShare(Base):
    """One row of the stock list another application reads: an item, the free
    quantity of an item in a place, a serial number, or when the list was last
    brought up to date (``kind``). Kept by ``stock_share``; no cost or value."""

    __tablename__ = "stock_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_stock_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = _tenant_id()
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    sku: Mapped[str | None] = mapped_column(String(80))
    name: Mapped[str | None] = mapped_column(String(200))
    unit: Mapped[str | None] = mapped_column(String(32))
    category: Mapped[str | None] = mapped_column(String(160))
    stocked: Mapped[bool | None] = mapped_column(Boolean)
    serial_tracked: Mapped[bool | None] = mapped_column(Boolean)
    place_code: Mapped[str | None] = mapped_column(String(64))
    place_name: Mapped[str | None] = mapped_column(String(160))
    quantity: Mapped[Decimal | None] = mapped_column(_QUANTITY)
    serial_number: Mapped[str | None] = mapped_column(String(160))
    free: Mapped[bool | None] = mapped_column(Boolean)
    active: Mapped[bool | None] = mapped_column(Boolean)
    as_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class OtherStockRow(StrEnum):
    ITEM = "item"
    LEVEL = "level"
    SERIAL = "serial"
    AS_AT = "as_at"


class OtherStock(Record):
    """What another application holds in stock, as it last said. Read only:
    it is never this application's own item, balance or piece."""

    __tablename__ = "other_stock"
    __kind__ = kind(
        "other_stock",
        "Stock of another application",
        read="inventory.other_stock.read",
        change="inventory.other_stock.change",
        lifecycle=none("as the other application last said it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("what another application sent is kept"),
        no_import="only the other application adds these",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_other_stock_sender",
        ),
        {"schema": SCHEMA},
    )

    installation_id: Mapped[UUID] = mapped_column(Uuid())
    other_id: Mapped[str] = mapped_column(String(80))
    source: Mapped[str] = text_field("From", 80, uses=Use.LIST | Use.FILTER)
    what: Mapped[OtherStockRow] = choice(
        "What",
        OtherStockRow,
        default=OtherStockRow.ITEM,
        uses=Use.LIST | Use.FILTER,
    )
    sku: Mapped[str | None] = text_field("Code", 80, uses=Use.LIST | Use.SEARCH)
    name: Mapped[str | None] = text_field("Item", 200, uses=Use.LIST | Use.SEARCH)
    unit: Mapped[str | None] = text_field("Unit", 32, uses=Use.LIST)
    category: Mapped[str | None] = text_field("Category", 160, uses=Use.LIST)
    stocked: Mapped[bool] = flag("Stocked", False, uses=Use.LIST)
    serial_tracked: Mapped[bool] = flag("Has serials", False, uses=Use.LIST)
    place_code: Mapped[str | None] = text_field("Place code", 64, uses=Use.LIST)
    place_name: Mapped[str | None] = text_field(
        "Place", 160, uses=Use.LIST | Use.SEARCH
    )
    quantity: Mapped[Decimal | None] = quantity(
        "Free quantity", minimum=None, uses=Use.LIST
    )
    serial_number: Mapped[str | None] = text_field(
        "Serial", 160, uses=Use.LIST | Use.SEARCH
    )
    free: Mapped[bool] = flag("Free", False, uses=Use.LIST | Use.FILTER)
    active: Mapped[bool] = flag("In use", True, uses=Use.LIST | Use.FILTER)
    #: This application's own mark on an item, kept when the list is read again.
    usable: Mapped[bool] = flag("For field work", False, uses=Use.LIST | Use.FILTER)
    #: When the other application last brought its list up to date.
    as_at: Mapped[datetime | None] = moment("As at", uses=Use.LIST)
    read_at: Mapped[datetime | None] = moment("Read at", uses=Use.LIST)
    #: Set while the connection that sent it is off or replaced: the row is then
    #: only what was last known, on that day, and no stock to count on.
    last_known_on: Mapped[date | None] = day(
        "Last known (not current)", uses=Use.LIST | Use.FILTER
    )


TENANT_MODELS = (
    Item,
    Warehouse,
    StockBalance,
    Lot,
    LotBalance,
    Serial,
    StockMovement,
    MovementSerial,
    SaleCancellation,
    StockReservation,
    ValuationSnapshot,
    ItemCategory,
    ReturnCondition,
    Unit,
    WarehousePlace,
    StockPostingAccounts,
    StockDocument,
    StockDocumentLine,
    StockLevel,
    MaterialRequest,
    MaterialRequestLine,
    StockDemand,
    StockShare,
    OtherStock,
    StoreRequest,
    StoreRequestLine,
    StoreRequestShare,
    StoreRequestAnswerShare,
    StoreRequestTaken,
)


TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)


#: What each id of this module is, where its column does not say it: a link to a
#: record, or an id that is no link, with why.
for _model, _column, _word in (
    (LotBalance, "lot_id", link("lot", "Lot")),
    (LotBalance, "warehouse_id", link("warehouse", "Warehouse")),
    (Serial, "lot_id", link("lot", "Lot")),
    (
        Serial,
        "last_movement_id",
        reference("Last movement", why="history of the piece"),
    ),
    (
        StockMovement,
        "movement_group_id",
        reference("Movement group", why="names the movements made together"),
    ),
    (StockMovement, "item_id", link("item", "Item")),
    (StockMovement, "warehouse_id", link("warehouse", "Warehouse")),
    (StockMovement, "lot_id", link("lot", "Lot")),
    (
        SaleCancellation,
        "ref_id",
        reference("Cancelled", why="an order or line of the sales module"),
    ),
    (StockMovement, "reversal_of", reference("Reversal of", why="the movement undone")),
    (ValuationSnapshot, "item_id", link("item", "Item")),
    (ValuationSnapshot, "warehouse_id", link("warehouse", "Warehouse")),
    (ValuationSnapshot, "lot_id", link("lot", "Lot")),
    (
        MovementSerial,
        "movement_id",
        reference(
            "Movement", why="a database key to stock movements, no record of its own"
        ),
    ),
    (MovementSerial, "serial_id", link("serial_number", "Serial")),
):
    _model.__table__.c[_column].info.update(_word.column.info)

# What the register cannot read of the tables that are no record
# (docs/RELATIONSHIP_WORDS.md). Only a booking and its reversal move stock.
_BOOKINGS = ("inventory.stock_movement.book", "inventory.stock_movement.reverse")

# The movement report, holdings and stock on a day.
# Kept since the first schema step: no code writes or reads it.
table_words.say(ValuationSnapshot, written_by=(table_words.NOTHING,), shown=False)
table_words.say(
    StockMovement,
    # also the stock total and checks on the money exceptions page, and a
    # count line's "Count difference"
    read=(
        "inventory.stock_movement.read",
        "inventory.stock_balance.read",
        "accounting.exception.read",
        "inventory.stock_movement_line.read",
    ),
    written_by=_BOOKINGS,
    sees=table_words.STAFF,
)
# The movement list's filter by serial number.
table_words.say(
    MovementSerial,
    read=("inventory.stock_movement.read",),
    written_by=_BOOKINGS,
    sees=table_words.STAFF,
)
# Shown as a total on the money exceptions page, where the figures disagree.
table_words.say(
    LotBalance,
    # and a count line's "Count difference"
    read=("accounting.exception.read", "inventory.stock_movement_line.read"),
    written_by=(
        *_BOOKINGS,
        "inventory.reservation.reserve",
        "inventory.reservation.cancel",
        "inventory.reservation.expire",
    ),
    sees=table_words.STAFF,
)

__all__ = [
    "SCHEMA",
    "STORE_APPROVE",
    "STORE_ASK",
    "STORE_FOLLOW",
    "STORE_READ_ALL",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "Item",
    "ItemCategory",
    "Lot",
    "LotBalance",
    "MaterialRequest",
    "MaterialRequestLine",
    "MovementSerial",
    "RequestStatus",
    "ReturnCondition",
    "SaleCancellation",
    "Serial",
    "StockBalance",
    "StockDemand",
    "StockDocument",
    "StockDocumentLine",
    "StockLevel",
    "StockMovement",
    "StockPostingAccounts",
    "StockReservation",
    "StoreRequest",
    "StoreRequestAnswerShare",
    "StoreRequestLine",
    "StoreRequestPriority",
    "StoreRequestShare",
    "StoreRequestSort",
    "StoreRequestStatus",
    "StoreRequestTaken",
    "Unit",
    "ValuationSnapshot",
    "Warehouse",
    "WarehousePlace",
]


@event.listens_for(Session, "before_flush")
def _who_asked(session: Session, flush_context: object, instances: object) -> None:
    person: Any = signed_in_person(session)
    if person is None:
        return
    for row in session.new:
        if isinstance(row, MaterialRequest):
            row.asked_by_ref = str(person.id)


#: What a change of makes somebody one of those who counted.
_COUNTED: Final = (
    "item",
    "quantity",
    "lot",
    "lot_code",
    "serial",
    "serial_numbers",
    "unit_cost",
)


@event.listens_for(Session, "before_flush")
def _who_counted(session: Session, flush_context: object, instances: object) -> None:
    person: Any = signed_in_person(session)
    if person is None:
        return
    counts: list[Any] = [row for row in session.new if isinstance(row, StockDocument)]
    counts += [
        row
        for row in session.dirty
        if isinstance(row, StockDocument)
        and inspect(row).attrs.from_warehouse.history.has_changes()
    ]
    changed = [
        row
        for row in session.dirty
        if isinstance(row, StockDocumentLine)
        and any(inspect(row).attrs[x].history.has_changes() for x in _COUNTED)
    ]
    for line in [*session.new, *session.deleted, *changed]:
        if isinstance(line, StockDocumentLine):
            # a count made in this same save is among the new ones already
            found = session.get(StockDocument, line.document)
            if found is not None:
                counts.append(found)
    for document in counts:
        if document.movement != DocumentKind.COUNT:
            continue
        known = (document.counted_by or "").split()
        if str(person.id) not in known:
            document.counted_by = " ".join([*known, str(person.id)])


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        OtherStock,
        "installation_id",
        reference(
            "Sent from",
            why=(
                "The connected application the figure came from, as the "
                "integrator names it."
            ),
        ),
    ),
    (
        StockDocumentLine,
        "intake_account",
        reference(
            "Intake account",
            why=(
                "The account the delivery was booked to as received and not billed; a "
                "return or price change of it is booked against the same one."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

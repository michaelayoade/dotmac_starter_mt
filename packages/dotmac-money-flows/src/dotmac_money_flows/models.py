"""Tenant-only instance state for money flows.

Instance state only: a state, the policy and definition versions it was decided
under, an optional deadline instant, a reason code, and opaque references to the
owners' records. No amount, currency or balance is stored here; the owners
(Billing, Payments) remain the only source of money facts.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    inspect,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("mflows")
_TENANT_ID = inspect(Tenant).local_table.c.id

#: An array of opaque references on PostgreSQL (the migration creates varchar(160)[]);
#: JSON elsewhere, so the shared metadata still creates on SQLite in unit tests.
_DISCHARGE_REFS = JSON().with_variant(postgresql.ARRAY(String(160)), "postgresql")

SETTLE_TABLE = "settle_instances"
SETTLE_STATES = ("settled", "refused", "unapplied", "resolved")
SETTLE_TERMINAL_STATES = ("settled", "resolved")

FUNDED_CHARGE_TABLE = "funded_charge_instances"
FUNDED_CHARGE_STATES = ("pending", "discharged", "attention_required", "withdrawn")
FUNDED_CHARGE_TERMINAL_STATES = ("discharged", "withdrawn")

#: Columns every instance table carries (ST-1: instance state only).
COMMON_COLUMNS = (
    "id",
    "tenant_id",
    "state",
    "reason_code",
    "policy_version",
    "definition_version",
    "deadline_at",
    "version",
    "actor_ref",
    "resolution_ref",
    "created_at",
    "updated_at",
)


def _states(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


class SettleInstance(Base):
    __tablename__ = SETTLE_TABLE
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_settle_instances_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "confirmation_id", name="uq_settle_instances_confirmation"
        ),
        CheckConstraint(
            f"state IN ({_states(SETTLE_STATES)})", name="ck_settle_instances_state"
        ),
        CheckConstraint(
            "(reason_code IS NOT NULL) = "
            "(state IN ('refused', 'unapplied', 'resolved'))",
            name="ck_settle_instances_reason_unless_settled",
        ),
        CheckConstraint(
            "(state = 'refused' AND settlement_id IS NULL) "
            "OR (state IN ('settled', 'unapplied') AND settlement_id IS NOT NULL) "
            "OR state = 'resolved'",
            name="ck_settle_instances_settlement_kept",
        ),
        CheckConstraint(
            "(resolution_ref IS NOT NULL) = (state = 'resolved')",
            name="ck_settle_instances_resolution_iff_resolved",
        ),
        CheckConstraint("version >= 0", name="ck_settle_instances_version"),
        Index("ix_settle_instances_tenant_state", "tenant_id", "state"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(_TENANT_ID, ondelete="CASCADE"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    policy_version: Mapped[str] = mapped_column(String(80), nullable=False)
    definition_version: Mapped[str] = mapped_column(String(80), nullable=False)
    deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actor_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    resolution_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    confirmation_id: Mapped[UUID] = reference(
        "Confirmation",
        why="Payments' confirmation; no key into payments.",
    )
    intent_id: Mapped[UUID] = reference(
        "Intent",
        why="Payments' intent; no key into payments.",
    )
    billing_account_id: Mapped[UUID | None] = reference(
        "Billing account",
        why="Billing's account; money-flows holds no key into billing.",
    )
    settlement_id: Mapped[UUID | None] = reference(
        "Settlement",
        why="Billing's payment; money-flows holds no key into billing.",
    )
    withholding_discharge_ref: Mapped[str | None] = mapped_column(
        String(160), nullable=True
    )
    #: Array of discharge references in acceptance order (mf_0003). The
    #: legacy column above keeps the first one.
    withholding_discharge_list_ref: Mapped[list[str] | None] = mapped_column(
        _DISCHARGE_REFS, nullable=True
    )


class FundedChargeInstance(Base):
    __tablename__ = FUNDED_CHARGE_TABLE
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_funded_charge_instances_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "charge_ref", name="uq_funded_charge_instances_charge"
        ),
        CheckConstraint(
            f"state IN ({_states(FUNDED_CHARGE_STATES)})",
            name="ck_funded_charge_instances_state",
        ),
        CheckConstraint(
            "(reason_code IS NOT NULL) = "
            "(state IN ('attention_required', 'withdrawn'))",
            name="ck_funded_charge_instances_reason_iff_attention_or_withdrawn",
        ),
        CheckConstraint(
            "deadline_at IS NULL", name="ck_funded_charge_instances_no_deadline"
        ),
        CheckConstraint(
            "resolution_ref IS NULL", name="ck_funded_charge_instances_no_resolution"
        ),
        CheckConstraint(
            "(state = 'discharged' AND obligation_id IS NOT NULL "
            "AND document_id IS NOT NULL "
            "AND (credit_draw_id IS NOT NULL OR goodwill_effect_id IS NOT NULL)) "
            "OR (state <> 'discharged' AND obligation_id IS NULL "
            "AND document_id IS NULL AND credit_draw_id IS NULL "
            "AND goodwill_effect_id IS NULL)",
            name="ck_funded_charge_instances_discharge_refs",
        ),
        CheckConstraint(
            "octet_length(charge_ref) <= 1024",
            name="ck_funded_charge_instances_charge_ref_bytes",
        ),
        CheckConstraint("version >= 0", name="ck_funded_charge_instances_version"),
        CheckConstraint(
            "(paid_from IS NULL) = (hold_id IS NULL AND goodwill_hold_id IS NULL)",
            name="ck_funded_charge_instances_paid_both",
        ),
        CheckConstraint(
            "paid_from IS NULL OR state IN "
            "('pending', 'discharged', 'attention_required')",
            name="ck_funded_charge_instances_paid_states",
        ),
        Index(
            "ix_funded_charge_instances_account_order",
            "tenant_id",
            "billing_account_id",
            "state",
            "created_at",
            "id",
        ),
        Index("ix_funded_charge_instances_service", "tenant_id", "service_ref"),
        Index(
            "ix_funded_charge_instances_state_order",
            "tenant_id",
            "state",
            "created_at",
            "id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(_TENANT_ID, ondelete="CASCADE"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    policy_version: Mapped[str] = mapped_column(String(80), nullable=False)
    definition_version: Mapped[str] = mapped_column(String(80), nullable=False)
    deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actor_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    resolution_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    charge_ref: Mapped[str] = mapped_column(String(700), nullable=False)
    billing_account_id: Mapped[UUID] = reference(
        "Billing account",
        why="Billing's account; money-flows holds no key into billing.",
    )
    service_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    obligation_id: Mapped[UUID | None] = reference(
        "Obligation",
        why="Billing's charge; money-flows holds no key into billing.",
    )
    document_id: Mapped[UUID | None] = reference(
        "Document",
        why="Billing's invoice; money-flows holds no key into billing.",
    )
    credit_draw_id: Mapped[UUID | None] = reference(
        "Credit draw",
        why="Billing's draw on the account; no key into billing.",
    )
    goodwill_effect_id: Mapped[UUID | None] = reference(
        "Goodwill used",
        why="Billing's use of goodwill; no key into billing.",
    )
    funding_settlement_id: Mapped[UUID | None] = reference(
        "Funding settlement",
        why="Billing's payment that funded it; no key into billing.",
    )
    #: Paid, and no invoice can be made yet: when the money was there, and
    #: billing's hold on it. Always both or neither.
    paid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hold_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Billing's kept goodwill of a paid charge; with or instead of ``hold_id``.
    goodwill_hold_id: Mapped[UUID | None] = mapped_column(Uuid())


TENANT_MODELS = (SettleInstance, FundedChargeInstance)
TENANT_TABLES = (SETTLE_TABLE, FUNDED_CHARGE_TABLE)

__all__ = [
    "COMMON_COLUMNS",
    "FUNDED_CHARGE_STATES",
    "FUNDED_CHARGE_TABLE",
    "FUNDED_CHARGE_TERMINAL_STATES",
    "SCHEMA",
    "SETTLE_TABLE",
    "SETTLE_STATES",
    "SETTLE_TERMINAL_STATES",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "FundedChargeInstance",
    "SettleInstance",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        FundedChargeInstance,
        "hold_id",
        reference(
            "Hold",
            why=(
                "Billing's hold on the money that paid the charge; no key into billing."
            ),
        ),
    ),
    (
        FundedChargeInstance,
        "goodwill_hold_id",
        reference(
            "Goodwill hold",
            why=("Billing's kept goodwill of the paid charge; no key into billing."),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

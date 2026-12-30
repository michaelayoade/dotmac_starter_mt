"""Provider-neutral OLT/ONT/PON persistence in ``mod_pon``."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("pon")


class Olt(Base):
    __tablename__ = "olts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pon_olts_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_pon_olts_tenant_code"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    management_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    vendor_family: Mapped[str] = mapped_column(String(120), nullable=False)
    capability_codes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    node_ref: Mapped[str | None] = mapped_column(String(200))
    asset_ref: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The day it stopped being there; it stays for its history.
    retired_on: Mapped[date | None] = mapped_column(Date)


class PonPort(Base):
    __tablename__ = "pon_ports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pon_ports_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "olt_id", "slot", "port", name="uq_pon_port_position"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "olt_id"],
            [f"{SCHEMA}.olts.tenant_id", f"{SCHEMA}.olts.id"],
            name="fk_pon_ports_olt",
            ondelete="CASCADE",
        ),
        CheckConstraint("slot >= 0 AND port >= 0", name="ck_pon_port_position"),
        CheckConstraint("capacity > 0", name="ck_pon_port_capacity"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    olt_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    slot: Mapped[int] = mapped_column(Integer, nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    fiber_endpoint_ref: Mapped[str | None] = mapped_column(String(200))
    #: The same end by id, once chosen; empty where the text was only typed.
    fibre_end_id: Mapped[uuid.UUID | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The day it stopped being there; it stays for its history.
    retired_on: Mapped[date | None] = mapped_column(Date)


class Ont(Base):
    __tablename__ = "onts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pon_onts_tenant_id_id"),
        UniqueConstraint("tenant_id", "serial_number", name="uq_pon_ont_serial_number"),
        # a retired record no longer holds its number on the OLT
        Index(
            "uq_pon_ont_registration_ref",
            "tenant_id",
            "registration_ref",
            unique=True,
            postgresql_where=text("state <> 'retired'"),
            sqlite_where=text("state <> 'retired'"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "pon_port_id"],
            [f"{SCHEMA}.pon_ports.tenant_id", f"{SCHEMA}.pon_ports.id"],
            name="fk_pon_onts_port",
            ondelete="RESTRICT",
        ),
        Index("ix_pon_onts_port_state", "tenant_id", "pon_port_id", "state"),
        CheckConstraint(
            "device_kind <> 'ont' OR "
            "(pon_port_id IS NOT NULL AND registration_ref IS NOT NULL)",
            name="ck_pon_onts_ont_has_port",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    serial_number: Mapped[str] = mapped_column(String(160), nullable=False)
    vendor_family: Mapped[str] = mapped_column(String(120), nullable=False)
    #: ``ont``, ``router``, ``radio`` or ``other``; only an ONT hangs on a PON port.
    device_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ont", server_default="ont"
    )
    pon_port_id: Mapped[uuid.UUID | None] = mapped_column()
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    service_subject_ref: Mapped[str | None] = mapped_column(String(200))
    assignment_ref: Mapped[str | None] = mapped_column(String(240))
    registration_ref: Mapped[str | None] = mapped_column(String(240))
    asset_ref: Mapped[str | None] = mapped_column(String(200))
    admitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    commissioned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    commissioned_profile_code: Mapped[str | None] = mapped_column(String(120))
    desired_config_ref: Mapped[str | None] = mapped_column(String(240))
    operation_ref: Mapped[str | None] = mapped_column(String(240))
    #: The visit or order it was given to the customer on, and its name then.
    visit_id: Mapped[uuid.UUID | None] = mapped_column()
    visit_name: Mapped[str | None] = mapped_column(String(200))
    order_id: Mapped[uuid.UUID | None] = mapped_column()
    order_name: Mapped[str | None] = mapped_column(String(80))
    #: When the service ended while the customer still had the device; gone
    #: once it is received back.
    service_ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Whose it is, where said: ``lent`` (ours), ``sold`` or ``own``. Empty:
    #: the stock says whether it was sold, else it is ours.
    owner: Mapped[str | None] = mapped_column(String(8))
    #: Since when a device of ours has to come back, and from which service.
    due_back_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_back_from: Mapped[str | None] = mapped_column(String(200))
    #: What a visit said became of it.
    old_device_said: Mapped[str | None] = mapped_column(String(16))
    #: The charge for one that stayed away, as raised.
    charge_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    charge_currency: Mapped[str | None] = mapped_column(String(3))
    charge_tax: Mapped[str | None] = mapped_column(String(80))
    charge_includes_tax: Mapped[bool | None] = mapped_column(Boolean)
    charge_account: Mapped[uuid.UUID | None] = mapped_column()
    charge_ref: Mapped[str | None] = mapped_column(String(120))
    charged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    charge_taken_back_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    #: It will not come back and the customer is to be charged for it.
    to_charge: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: The day it stopped being a device we keep: retired, or written off. The
    #: same serial coming back is the same record again.
    retired_on: Mapped[date | None] = mapped_column(Date)


class FoundOnt(Base):
    """What an OLT sees on a port and has not registered, as last read."""

    __tablename__ = "found_onts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pon_found_onts_tenant_id_id"),
        UniqueConstraint("tenant_id", "serial_number", name="uq_pon_found_serial"),
        ForeignKeyConstraint(
            ["tenant_id", "olt_id"],
            [f"{SCHEMA}.olts.tenant_id", f"{SCHEMA}.olts.id"],
            name="fk_pon_found_olt",
            ondelete="CASCADE",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    olt_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    serial_number: Mapped[str] = mapped_column(String(160), nullable=False)
    #: The port as the OLT names it.
    port: Mapped[str] = mapped_column(String(40), nullable=False)
    maker: Mapped[str] = mapped_column(String(120), nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: ``found`` or ``admitted``.
    state: Mapped[str] = mapped_column(String(16), nullable=False)


class DesiredService(Base):
    __tablename__ = "desired_services"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_pon_desired_services_tenant_id_id"
        ),
        # one live wish per service; ended ones stay as the customer's record
        Index(
            "uq_pon_desired_service",
            "tenant_id",
            "ont_id",
            "service_ref",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "ont_id"],
            [f"{SCHEMA}.onts.tenant_id", f"{SCHEMA}.onts.id"],
            name="fk_pon_desired_services_ont",
            ondelete="CASCADE",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    ont_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    service_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    profile_code: Mapped[str] = mapped_column(String(120), nullable=False)
    vlan_ref: Mapped[str | None] = mapped_column(String(200))
    ip_assignment_ref: Mapped[str | None] = mapped_column(String(200))
    desired_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    observed_fingerprint: Mapped[str | None] = mapped_column(String(128))
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    decision_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: When the device left that customer's service, and whose it was then.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    service_subject_ref: Mapped[str | None] = mapped_column(String(200))


class PonObservation(Base):
    __tablename__ = "pon_observations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pon_observations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "fingerprint",
            name="uq_pon_observation_fingerprint",
        ),
        Index(
            "ix_pon_observations_subject",
            "tenant_id",
            "subject_ref",
            "observed_at",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    observation_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    value: Mapped[str] = mapped_column(String(240), nullable=False)
    unit: Mapped[str | None] = mapped_column(String(40))
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)


class PonReconciliation(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pon_reconciliation_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "desired_service_id"],
            [f"{SCHEMA}.desired_services.tenant_id", f"{SCHEMA}.desired_services.id"],
            name="fk_pon_reconciliation_desired_service",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_pon_reconciliation_desired",
            "tenant_id",
            "desired_service_id",
            "reconciled_at",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    desired_service_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    observed_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    drifted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(120))
    reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class BackupEvidenceRow(Base):
    __tablename__ = "backup_evidence"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pon_backup_evidence_tenant_id_id"),
        UniqueConstraint("tenant_id", "backup_ref", name="uq_pon_backup_evidence_ref"),
        ForeignKeyConstraint(
            ["tenant_id", "olt_id"],
            [f"{SCHEMA}.olts.tenant_id", f"{SCHEMA}.olts.id"],
            name="fk_pon_backup_evidence_olt",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    olt_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    backup_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    configuration_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)


class PonEvent(Base):
    __tablename__ = "pon_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pon_events_tenant_id_id"),
        Index(
            "ix_pon_events_aggregate",
            "tenant_id",
            "aggregate_ref",
            "occurred_at",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    aggregate_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    payload: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


ALL_MODELS = (
    Olt,
    PonPort,
    Ont,
    FoundOnt,
    DesiredService,
    PonObservation,
    PonReconciliation,
    BackupEvidenceRow,
    PonEvent,
)
TENANT_TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    BackupEvidenceRow,
    written_by=("dotmac_pon_access.service:record_backup_evidence",),
    shown=False,
)

table_words.say(
    DesiredService,
    written_by=(
        "dotmac_pon_access.service:set_desired_service",
        "dotmac_pon_access.service:_end_service",
        "dotmac_pon_access.service:reconcile_pon",
    ),
    shown=False,
)

table_words.say(
    PonReconciliation,
    written_by=("dotmac_pon_access.service:reconcile_pon",),
    shown=False,
)

__all__ = [
    "ALL_MODELS",
    "SCHEMA",
    "TENANT_TABLES",
    "BackupEvidenceRow",
    "DesiredService",
    "FoundOnt",
    "Olt",
    "Ont",
    "PonEvent",
    "PonObservation",
    "PonPort",
    "PonReconciliation",
]


# what a merge and a retiring do with each column that may name a person
says(PonObservation.subject_ref, ignored("a service or a device, not a person"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        Ont,
        "charge_account",
        reference(
            "Billing account",
            why=(
                "The billing account the device was charged to, where billing is on; no"
                " database key."
            ),
        ),
    ),
    (
        PonPort,
        "fibre_end_id",
        reference(
            "Fibre end",
            why=(
                "The fibre end the port is on, a record of the fibre plant where that "
                "is on; no database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

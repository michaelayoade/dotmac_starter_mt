"""Collector-neutral network observation persistence in ``mod_netobs``."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from dotmac_kernel import table_words
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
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

SCHEMA = module_schema("netobs")


class Observation(Base):
    __tablename__ = "observations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_observations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "fingerprint",
            name="uq_netobs_observation_fingerprint",
        ),
        Index(
            "ix_netobs_observations_subject", "tenant_id", "subject_ref", "observed_at"
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    attributes: Mapped[list[list[str]]] = mapped_column(JSON, nullable=False)


class Measurement(Base):
    __tablename__ = "measurements"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_measurements_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "fingerprint",
            name="uq_netobs_measurement_fingerprint",
        ),
        Index(
            "ix_netobs_measurements_subject_metric",
            "tenant_id",
            "subject_ref",
            "metric_code",
            "observed_at",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    metric_code: Mapped[str] = mapped_column(String(120), nullable=False)
    value: Mapped[Decimal] = mapped_column(Numeric(24, 6), nullable=False)
    unit: Mapped[str] = mapped_column(String(40), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    dimensions: Mapped[list[list[str]]] = mapped_column(JSON, nullable=False)


class AvailabilityFact(Base):
    __tablename__ = "availability_facts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_availability_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "subject_ref",
            "source_ref",
            "observed_at",
            name="uq_netobs_availability_observation",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    reason_code: Mapped[str | None] = mapped_column(String(120))


class AvailabilityPeriod(Base):
    """A stretch in which a device was read again and again and said the same.
    Time outside every period was not measured, and is never counted as good."""

    __tablename__ = "availability_periods"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_period_tenant_id_id"),
        Index("ix_netobs_periods_subject", "tenant_id", "subject_ref", "from_at"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    from_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    until_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HealthProjection(Base):
    __tablename__ = "health_projections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_health_tenant_id_id"),
        UniqueConstraint("tenant_id", "subject_ref", name="uq_netobs_health_subject"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(120))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_observation_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    rebuilt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_alerts_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "under_id"],
            [f"{SCHEMA}.alerts.tenant_id", f"{SCHEMA}.alerts.id"],
            name="fk_netobs_alerts_under",
            ondelete="RESTRICT",
        ),
        Index("ix_netobs_alerts_subject_state", "tenant_id", "subject_ref", "state"),
        Index(
            "uq_netobs_open_alert",
            "tenant_id",
            "subject_ref",
            "rule_ref",
            unique=True,
            postgresql_where=text("state = 'open'"),
            sqlite_where=text("state = 'open'"),
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    rule_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    severity: Mapped[str] = mapped_column(String(40), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latest_evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    #: The alarm of the only device this one is reached through, while it is down.
    under_id: Mapped[uuid.UUID | None] = mapped_column()
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    over_told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Who said "I have it", and when.
    taken_by: Mapped[uuid.UUID | None] = mapped_column()
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AlertEvidence(Base):
    __tablename__ = "alert_evidence"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_netobs_alert_evidence_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "alert_id",
            "evidence_ref",
            "event_type",
            name="uq_netobs_alert_evidence_identity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "alert_id"],
            [f"{SCHEMA}.alerts.tenant_id", f"{SCHEMA}.alerts.id"],
            name="fk_netobs_alert_evidence_alert",
            ondelete="CASCADE",
        ),
        Index("ix_netobs_alert_evidence_alert", "tenant_id", "alert_id", "observed_at"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    alert_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class WatchedDevice(Base):
    """A device whose readings are collected, once somebody switches it on."""

    __tablename__ = "watched_devices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_watched_tenant_id_id"),
        UniqueConstraint("tenant_id", "device_ref", name="uq_netobs_watched_device"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    device_ref: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Interfaces whose traffic is read, separated by commas.
    interfaces: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    watched: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reachable: Mapped[str | None] = mapped_column(String(8))
    trouble: Mapped[str | None] = mapped_column(String(80))
    never_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MeasurementHour(Base):
    """One hour of one reading of one device, kept after the readings go."""

    __tablename__ = "measurement_hours"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_hours_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "subject_ref",
            "metric_code",
            "hour",
            name="uq_netobs_hour",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    metric_code: Mapped[str] = mapped_column(String(120), nullable=False)
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lowest: Mapped[Decimal] = mapped_column(Numeric(24, 6), nullable=False)
    highest: Mapped[Decimal] = mapped_column(Numeric(24, 6), nullable=False)
    average: Mapped[Decimal] = mapped_column(Numeric(24, 6), nullable=False)
    readings: Mapped[int] = mapped_column(Integer, nullable=False)


class AlarmRule(Base):
    """When a reading is bad enough for one alert on the device."""

    __tablename__ = "alarm_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netobs_rules_tenant_id_id"),
        UniqueConstraint("tenant_id", "name", name="uq_netobs_rule_name"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    metric_code: Mapped[str] = mapped_column(String(120), nullable=False)
    #: ``above`` or ``below``.
    compare: Mapped[str] = mapped_column(String(8), nullable=False)
    threshold: Mapped[int] = mapped_column(BigInteger, nullable=False)
    for_readings: Mapped[int] = mapped_column(Integer, nullable=False)
    severity: Mapped[str] = mapped_column(String(40), nullable=False)
    #: Off at the start: a new rule tells nobody.
    tell: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    told_role: Mapped[str | None] = mapped_column(String(80))
    #: ``<kind>:<id>`` of a team, or of who is on duty in one.
    told_group: Mapped[str | None] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


ALL_MODELS = (
    Observation,
    Measurement,
    AvailabilityFact,
    AvailabilityPeriod,
    HealthProjection,
    Alert,
    AlertEvidence,
    WatchedDevice,
    MeasurementHour,
    AlarmRule,
)
TENANT_TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    AlertEvidence,
    written_by=(
        "dotmac_network_observability.service:open_alert_evidence",
        "dotmac_network_observability.service:resolve_alert_evidence",
    ),
    shown=False,
)

__all__ = [
    "ALL_MODELS",
    "AlarmRule",
    "MeasurementHour",
    "WatchedDevice",
    "Alert",
    "AlertEvidence",
    "AvailabilityFact",
    "AvailabilityPeriod",
    "HealthProjection",
    "Measurement",
    "Observation",
    "SCHEMA",
    "TENANT_TABLES",
]


# what a merge and a retiring do with each column that may name a person
says(Alert.subject_ref, ignored("a service or a device, not a person"))
says(AvailabilityFact.subject_ref, ignored("a service or a device, not a person"))
says(AvailabilityPeriod.subject_ref, ignored("a service or a device, not a person"))
says(HealthProjection.subject_ref, ignored("a service or a device, not a person"))
says(MeasurementHour.subject_ref, ignored("a service or a device, not a person"))
says(Measurement.subject_ref, ignored("a service or a device, not a person"))
says(Observation.subject_ref, ignored("a service or a device, not a person"))

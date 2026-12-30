"""Service lifecycle persistence contract."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_customers import module as _customers  # noqa: F401  (declares "customers")
from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.write_rules import never_deleted
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_services.contracts import Acceptance, CauseKind, CauseSource, ServiceStatus

SCHEMA = module_schema("services")

#: The keys to customers' tables below are by this prerequisite.
CUSTOMER_CATALOG = "customer_catalog.v1"


def _status(name: str) -> sa.Enum:
    return sa.Enum(
        ServiceStatus,
        name=name,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
        create_constraint=True,
    )


class ServiceInstance(Base, TimestampMixin):
    __tablename__ = "service_instances"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_service_instances_customer",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "address_id"],
            [
                "mod_customers.customer_addresses.tenant_id",
                "mod_customers.customer_addresses.id",
            ],
            name="fk_service_instances_address",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_service_instances_tenant_id_id"),
        Index(
            "ix_service_instances_tenant_customer", "tenant_id", "customer_reference"
        ),
        Index("ix_service_instances_put_back", "tenant_id", "put_back_due"),
        Index("ix_service_instances_stop_due", "tenant_id", "stop_due"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    customer_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    specification_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    qualification_reference: Mapped[str | None] = mapped_column(
        String(160), nullable=True
    )
    status: Mapped[ServiceStatus] = mapped_column(
        _status("service_instance_status"), nullable=False
    )
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    terminated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Customer care's acceptance; it holds nothing up.
    acceptance: Mapped[Acceptance | None] = mapped_column(
        sa.Enum(
            Acceptance,
            native_enum=False,
            values_callable=lambda cls: [member.value for member in cls],
            length=15,
        ),
        nullable=True,
    )
    acceptance_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    acceptance_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    acceptance_words: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: The customer, by ``customer_catalog.v1``; the key is added by se_0002.
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The subscription it follows from. One running service each.
    subscription_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    label: Mapped[str] = mapped_column(
        String(160), nullable=False, default="", server_default=""
    )
    #: Where it is installed and where it is served from; other modules' records.
    address_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    served_from_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    device_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    vlan: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    #: A copy to show; whoever allocates addresses holds the fact.
    fixed_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    delegated_range: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The installation is finished, by the ready event or a person.
    installed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The latest one, so that a move knows its visit happened.
    #: The speed last wished to the network, in words the customer reads.
    speed_said: Mapped[str | None] = mapped_column(String(80))
    #: How the device comes back at the end, as staff said: visit, brings, keep.
    device_return: Mapped[str | None] = mapped_column(String(10))
    #: The device it had when it ended: followed up until it is back, also
    #: after it was taken off the service.
    end_device_ref: Mapped[str | None] = mapped_column(String(120))
    last_installed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    off_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Why it is not on, in words for a list; the causes are the fact.
    #: What the customer is told. Never says more than was decided about them.
    shown_why: Mapped[str | None] = mapped_column(String(255), nullable=True)
    why_off: Mapped[str | None] = mapped_column(String(255), nullable=True)
    override_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    override_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    override_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    #: What the network was last told, and how it differs from it.
    network_on: Mapped[bool | None] = mapped_column(Boolean(), nullable=True)
    network_problem: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: While the network isn't told: it should be on, and we left it off.
    put_back_due: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    #: While the network isn't told: it should be off, and nobody has said so.
    stop_due: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    #: To stop by hand, and ended longer ago than the setting says.
    stop_old: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    #: Why it stands on "To stop by hand" although it is on: somebody else's
    #: connection on it is to be ended.
    stop_why: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: Who checked that it is off.
    stopped_by_hand_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    #: A person said they stopped it.
    stopped_by_hand_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: A person said they put it back.
    put_back_done_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ServiceCause(Base, TimestampMixin):
    """One reason a service is not on: who, when and the planned end. Kept
    after it is lifted."""

    __tablename__ = "service_causes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_service_causes_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            [
                f"{SCHEMA}.service_instances.tenant_id",
                f"{SCHEMA}.service_instances.id",
            ],
            ondelete="RESTRICT",
            name="fk_service_causes_tenant_service",
        ),
        Index(
            "uq_service_causes_open",
            "tenant_id",
            "service_id",
            "source",
            "source_ref",
            unique=True,
            postgresql_where=sa.text("lifted_at IS NULL"),
            sqlite_where=sa.text("lifted_at IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    kind: Mapped[CauseKind] = mapped_column(
        sa.Enum(
            CauseKind,
            native_enum=False,
            values_callable=lambda cls: [m.value for m in cls],
            length=12,
        ),
        nullable=False,
    )
    source: Mapped[CauseSource] = mapped_column(
        sa.Enum(
            CauseSource,
            native_enum=False,
            values_callable=lambda cls: [m.value for m in cls],
            length=16,
        ),
        nullable=False,
    )
    source_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    #: The source's own order, so a late older report changes nothing.
    source_version: Mapped[int | None] = mapped_column(BigInteger(), nullable=True)
    raised_by: Mapped[str] = mapped_column(String(160), nullable=False)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    planned_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    lifted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lifted_by: Mapped[str | None] = mapped_column(String(160), nullable=True)


class ServiceLifecycleEvent(Base, TimestampMixin):
    __tablename__ = "service_lifecycle_events"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_service_lifecycle_events_tenant_id_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            [
                f"{SCHEMA}.service_instances.tenant_id",
                f"{SCHEMA}.service_instances.id",
            ],
            ondelete="CASCADE",
            name="fk_service_lifecycle_events_tenant_service",
        ),
        Index(
            "ix_service_lifecycle_events_tenant_service_time",
            "tenant_id",
            "service_id",
            "occurred_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    from_status: Mapped[ServiceStatus] = mapped_column(
        _status("service_event_from_status"), nullable=False
    )
    to_status: Mapped[ServiceStatus] = mapped_column(
        _status("service_event_to_status"), nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)


# No page shows these rows.
table_words.say(
    ServiceLifecycleEvent,
    written_by=(
        "dotmac_services.service:transition_service",
        "dotmac_services.running:device_changed",
        "dotmac_services.running:settle",
    ),
    shown=False,
)


class ServiceOutage(Base, TimestampMixin):
    """A service an outage hits. The outage is named by reference: whoever keeps
    outages need not be here, and nothing is credited because of one."""

    __tablename__ = "service_outages"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_service_outages_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "incident_id",
            "service_id",
            name="uq_service_outages_service",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            [
                f"{SCHEMA}.service_instances.tenant_id",
                f"{SCHEMA}.service_instances.id",
            ],
            ondelete="RESTRICT",
            name="fk_service_outages_tenant_service",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_service_outages_customer",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    incident_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    summary: Mapped[str] = mapped_column(String(240), nullable=False)
    #: What the customer reads: the words set, never what staff wrote.
    said: Mapped[str] = mapped_column(String(240), nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ServiceFormerHolder(Base):
    """Whose a service was before, and until when: what happened then is theirs,
    whenever it is read. Never changed."""

    __tablename__ = "service_former_holders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_services_former_holders_id"),
        Index("ix_services_former_holders", "tenant_id", "service_id", "until"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    customer_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


never_deleted("service_former_holders", "whose a service was, and until when")

TENANT_TABLES = (
    "service_instances",
    "service_lifecycle_events",
    "service_causes",
    "service_outages",
    "service_former_holders",
)
_TABLES: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        ServiceInstance,
        ServiceCause,
        ServiceLifecycleEvent,
        ServiceOutage,
    )
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "ServiceCause",
    "ServiceFormerHolder",
    "ServiceInstance",
    "ServiceLifecycleEvent",
    "ServiceOutage",
    "metadata_table",
]


# what a merge and a retiring do with each column that may name a person
says(
    ServiceFormerHolder.customer_id,
    ignored("a customer account, which a merge never changes"),
)
says(
    ServiceInstance.customer_reference,
    ignored("a customer account, which a merge never changes"),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ServiceFormerHolder,
        "service_id",
        reference(
            "Service",
            why=(
                "The service that went to another customer: what happened to it "
                "before then is the former holder's. No database key."
            ),
        ),
    ),
    (
        ServiceFormerHolder,
        "customer_id",
        reference(
            "Customer",
            why=(
                "The customer account that held the service until then: what happened"
                " to it before is theirs. No database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

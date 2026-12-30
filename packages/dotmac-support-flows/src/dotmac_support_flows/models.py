"""The one table of the wiring: what failed and waits to be tried again.

The clocks tell what is late in the same save that marks it told, so what could
not be sent has to be kept beside them until it is."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("supportflows")
TENANT_TABLES = ("flow_faults",)


class FlowFault(Base):
    __tablename__ = "flow_faults"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_flow_faults_tenant_id_id"),
        UniqueConstraint("tenant_id", "key", name="uq_flow_faults_tenant_key"),
        Index("ix_flow_faults_due", "tenant_id", "given_up", "next_try_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    subject_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    next_try_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    given_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    busy_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        FlowFault,
        "subject_id",
        reference(
            "Record",
            why="The record whose step failed.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = ["SCHEMA", "TENANT_TABLES", "FlowFault"]


# what a merge and a retiring do with each column that may name a person
says(FlowFault.subject_id, ignored("another record, not a person"))

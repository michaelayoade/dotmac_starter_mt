"""Service-access policy persistence contract."""

from __future__ import annotations

from typing import cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from sqlalchemy import (
    ForeignKey,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("serviceaccess")


class PlanPolicyLink(Base, TimestampMixin):
    """Which shared network policy a plan points to. Nothing acts on it yet:
    fair use is built later, as its own rules."""

    __tablename__ = "plan_policy_links"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_plan_policy_links_tenant_id_id"),
        UniqueConstraint("tenant_id", "plan_id", name="uq_plan_policy_links_plan"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    policy_ref: Mapped[str] = mapped_column(String(160), nullable=False)


TENANT_TABLES = ("plan_policy_links",)
_TABLES: dict[str, sa.Table] = {
    PlanPolicyLink.__tablename__: cast(sa.Table, PlanPolicyLink.__table__)
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        PlanPolicyLink,
        "plan_id",
        reference(
            "Plan",
            why="The plan the access policy is set for.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = ["SCHEMA", "TENANT_TABLES", "PlanPolicyLink", "metadata_table"]

"""Staff portal preferences owned by the authenticated user feature."""

from __future__ import annotations

from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.models import Base, TimestampMixin, uuid_pk
from sqlalchemy import ForeignKey, ForeignKeyConstraint, String, UniqueConstraint, Uuid
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column


class TableColumnPreference(Base, TimestampMixin):
    """One visible-column selection per tenant, Party and stable table key."""

    __tablename__ = "table_column_preferences"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "party_id",
            "table_key",
            name="uq_table_column_preferences_owner_table",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_table_column_preferences_tenant_party",
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    table_key: Mapped[str] = mapped_column(String(120), nullable=False)
    visible_columns: Mapped[list[str]] = mapped_column(
        sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False
    )


__all__ = ["TableColumnPreference"]

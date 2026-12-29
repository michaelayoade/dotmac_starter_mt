"""A rate says who entered it.

Revision ID: fx_0003_who_recorded
Revises: fx_0002_tenant_settings
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "fx_0003_who_recorded"
down_revision = "fx_0002_tenant_settings"
branch_labels = None

REQUIRES = (
    "party_person_catalog.v1",
    "tenant_audit_log.v1",
    "idempotency_ledger.v1",
)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    # empty for what was fetched, and for rates recorded before this
    op.add_column(
        "fx_rate_observations",
        sa.Column("recorded_by_id", sa.Uuid(), nullable=True),
        schema="mod_fx_policy",
    )
    op.create_foreign_key(
        "fk_fx_rate_observations_recorded_by",
        "fx_rate_observations",
        "parties",
        ["tenant_id", "recorded_by_id"],
        ["tenant_id", "id"],
        source_schema="mod_fx_policy",
        referent_schema="public",
    )


def downgrade() -> None:
    op.drop_column("fx_rate_observations", "recorded_by_id", schema="mod_fx_policy")

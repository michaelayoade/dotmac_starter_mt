"""When a lead was taken up, handed over, contacted and followed up, and by
whom: added to, never changed.

Revision ID: sa_0013_lead_moments
Revises: sa_0012_enquiry_origin
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0013_lead_moments"
down_revision = "sa_0012_enquiry_origin"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.create_table(
        "lead_moments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("lead_id", sa.Uuid(), nullable=False),
        sa.Column("moment", sa.String(20), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("by_id", sa.Uuid()),
        sa.Column("person_id", sa.Uuid()),
        sa.Column("about_id", sa.Uuid()),
        sa.Column("due_on", sa.Date()),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_lead_moments_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            [f"{_SCHEMA}.leads.tenant_id", f"{_SCHEMA}.leads.id"],
            ondelete="CASCADE",
            name="fk_sales_lead_moments_lead",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_sales_lead_moments_lead",
        "lead_moments",
        ["tenant_id", "lead_id", "at"],
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.lead_moments"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY lead_moments_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table("lead_moments", schema=_SCHEMA)

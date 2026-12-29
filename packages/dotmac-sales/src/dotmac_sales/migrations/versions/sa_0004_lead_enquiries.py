"""What somebody outside asked, with its source and consent.

Revision ID: sa_0004_lead_enquiries
Revises: sa_0003_order_payments
"""

import sqlalchemy as sa

from alembic import op

revision = "sa_0004_lead_enquiries"
down_revision = "sa_0003_order_payments"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLE = f"{_SCHEMA}.lead_enquiries"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "lead_enquiries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("lead_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("phone", sa.String(60), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("method", sa.String(60), nullable=False),
        sa.Column("source_kind", sa.String(120), nullable=False),
        sa.Column("source_ref", sa.String(240), nullable=False),
        sa.Column("consent_how", sa.String(120), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_sales_lead_enquiries_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            [f"{_SCHEMA}.leads.tenant_id", f"{_SCHEMA}.leads.id"],
            ondelete="RESTRICT",
            name="fk_sales_lead_enquiries_lead",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_sales_lead_enquiries_tenant_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "method",
            "source_kind",
            "source_ref",
            name="uq_sales_lead_enquiries_source",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_sales_lead_enquiries_lead",
        "lead_enquiries",
        ["tenant_id", "lead_id"],
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY lead_enquiries_tenant_isolation ON {_TABLE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, DELETE ON {_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_table("lead_enquiries", schema=_SCHEMA)

"""VAT that travels with a daily total (D-606): which entries of the register
were sent, and an entry that arrived as something taken back.

Revision ID: tx_0015_vat_by_total
Revises: tx_0014_company_country

One new table and one new column, false for every row there is; nothing else
changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0015_vat_by_total"
down_revision = "tx_0014_company_country"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"
_SENT = "tax_determinations_sent"


def upgrade() -> None:
    op.add_column(
        "tax_determination_sets",
        sa.Column("sent_back", sa.Boolean(), server_default=sa.false(), nullable=False),
        schema=_SCHEMA,
    )
    op.create_table(
        _SENT,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("determination_set_id", sa.Uuid(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_SENT}_id"),
        sa.UniqueConstraint(
            "tenant_id", "determination_set_id", name=f"uq_{_SENT}_set"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_SENT}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "determination_set_id"],
            [
                f"{_SCHEMA}.tax_determination_sets.tenant_id",
                f"{_SCHEMA}.tax_determination_sets.id",
            ],
            name=f"fk_{_SENT}_set",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_SENT}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_SENT}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # written once and never changed
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table(_SENT, schema=_SCHEMA)
    op.drop_column("tax_determination_sets", "sent_back", schema=_SCHEMA)

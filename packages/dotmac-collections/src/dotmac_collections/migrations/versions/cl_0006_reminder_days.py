"""One reminder a customer a day, held by the database.

Revision ID: cl_0006_reminder_days
Revises: cl_0005_arrangement_names

One new table under forced row-level security. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "cl_0006_reminder_days"
down_revision = "cl_0005_arrangement_names"
branch_labels = None
depends_on = None

_SCHEMA = "mod_coll"
_TABLE = "reminder_days"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("collections"):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            )
            for name in ("created_at", "updated_at")
        ),
        sa.Column("customer_ref", sa.Uuid(), nullable=False),
        sa.Column("account_ref", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("told_on", sa.Date(), nullable=False),
        sa.Column("invoices", sa.JSON(), nullable=False),
        sa.CheckConstraint("kind IN ('reminder','stop')", name="ck_reminder_days_kind"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        schema=_SCHEMA,
    )
    for kind, column in (("reminder", "customer_ref"), ("stop", "account_ref")):
        op.create_index(
            f"uq_reminder_days_{kind}",
            _TABLE,
            ["tenant_id", column, "told_on"],
            unique=True,
            schema=_SCHEMA,
            postgresql_where=sa.text(f"kind = '{kind}'"),
        )
    where = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        "USING (tenant_id = "
        "NULLIF(current_setting('app.current_tenant', true), '')::uuid) "
        "WITH CHECK (tenant_id = "
        "NULLIF(current_setting('app.current_tenant', true), '')::uuid);"
    )
    op.execute(f"REVOKE ALL ON {where} FROM PUBLIC;")
    op.execute(f"REVOKE ALL ON {where} FROM platform_api;")
    # a row is taken out again only when nobody could be told; never changed
    op.execute(f"GRANT SELECT, INSERT, DELETE ON {where} TO app_user;")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("collections"):
        return
    op.drop_table(_TABLE, schema=_SCHEMA)

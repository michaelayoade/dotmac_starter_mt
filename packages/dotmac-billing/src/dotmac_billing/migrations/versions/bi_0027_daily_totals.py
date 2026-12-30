"""The daily totals of a billing application without accounting (tenant plane).

A new, append-only table. Nothing existing changes.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "bi_0027_daily_totals"
down_revision = "bi_0026_booking_day"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"
_TABLE = "daily_totals"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _TABLE,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("made_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        sa.UniqueConstraint(
            "tenant_id", "currency", "number", name=f"uq_{_TABLE}_number"
        ),
        sa.CheckConstraint("number > 0", name=f"ck_{_TABLE}_number"),
        schema=_SCHEMA,
    )
    op.execute(f"""
        ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {_SCHEMA}.{_TABLE}
          USING (tenant_id = current_setting('app.current_tenant', true)::uuid)
          WITH CHECK (tenant_id = current_setting('app.current_tenant', true)::uuid);
        REVOKE ALL ON {_SCHEMA}.{_TABLE} FROM PUBLIC, app_user, platform_api;
        GRANT SELECT, INSERT ON {_SCHEMA}.{_TABLE} TO app_user;
        CREATE TRIGGER {_TABLE}_append_only BEFORE UPDATE OR DELETE
          ON {_SCHEMA}.{_TABLE}
          FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.refuse_mutation();
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL
    for statement in stamping_trigger_ddl(_TABLE, schema=_SCHEMA):
        op.execute(statement)


def downgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes("billing"):
        op.drop_table(_TABLE, schema=_SCHEMA)

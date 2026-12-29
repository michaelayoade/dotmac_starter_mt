"""Strand traces, and what a plant change holds.

A table of traces (tenant rows, added and read only) and nullable columns on the
plant changes. Going back drops both, so it is refused while a change says what
it changed.

Revision ID: fp_0005_traces_changes
Revises: fp_0004_strand_names
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fp_0005_traces_changes"
down_revision = "fp_0004_strand_names"
branch_labels = None
depends_on = None

_SCHEMA = "mod_fiber"


def _columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("asset_kind", sa.String(20)),
        sa.Column("asset_id", sa.Uuid()),
        sa.Column("operation", sa.String(8)),
        sa.Column("payload", sa.JSON()),
        sa.Column("what", sa.String(1000)),
        sa.Column("requested_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by_ref", sa.String(200)),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_note", sa.String(500)),
        sa.Column("approval_run_id", sa.Uuid()),
    )


def upgrade() -> None:
    for column in _columns():
        op.add_column("changes", column, schema=_SCHEMA)
    op.create_table(
        "traces",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("end_id", sa.Uuid(), nullable=False),
        sa.Column("made_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False),
        sa.Column("loss_db", sa.Numeric(10, 4)),
        sa.Column("found", sa.String(4000), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_fiber_traces_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "end_id"],
            [f"{_SCHEMA}.terminations.tenant_id", f"{_SCHEMA}.terminations.id"],
            name="fk_fiber_traces_end",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_fiber_traces_tenant_id_id"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.traces"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY fiber_traces_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT ON {where} TO {role};")


def downgrade() -> None:
    where = f"{_SCHEMA}.changes"
    op.execute(f"ALTER TABLE {where} NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM {where} WHERE asset_kind IS NOT NULL) THEN
                RAISE EXCEPTION 'fp_0005 downgrade refuses while a change is recorded';
            END IF;
        END $$;
        """
    )
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    for column in reversed(_columns()):
        op.drop_column("changes", column.name, schema=_SCHEMA)
    op.drop_table("traces", schema=_SCHEMA)

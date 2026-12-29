"""A move of every login to another sign-in server, as a record of its own.

Revision ID: nc_0018_login_moves
Revises: nc_0017_paired_change
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0018_login_moves"
down_revision = "nc_0017_paired_change"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.create_table(
        "login_moves",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_login_moves_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_login_moves_id"),
        sa.Column("to_connection", sa.String(160), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("started_by", sa.String(200), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_netctrl_one_login_move",
        "login_moves",
        ["tenant_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("state IN ('moving', 'turning_back')"),
    )
    where = f"{_SCHEMA}.login_moves"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY login_moves_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")
    op.add_column("device_accesses", sa.Column("move_id", sa.Uuid()), schema=_SCHEMA)
    op.add_column(
        "device_accesses", sa.Column("moved_home", sa.String(160)), schema=_SCHEMA
    )


def downgrade() -> None:
    # a move under way would be forgotten half done
    op.execute(f"ALTER TABLE {_SCHEMA}.login_moves NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM mod_netctrl.login_moves
                WHERE state IN ('moving', 'turning_back')
            ) THEN
                RAISE EXCEPTION 'nc_0018 downgrade refuses while logins are moving';
            END IF;
        END $$;
        """
    )
    op.drop_column("device_accesses", "moved_home", schema=_SCHEMA)
    op.drop_column("device_accesses", "move_id", schema=_SCHEMA)
    op.drop_table("login_moves", schema=_SCHEMA)

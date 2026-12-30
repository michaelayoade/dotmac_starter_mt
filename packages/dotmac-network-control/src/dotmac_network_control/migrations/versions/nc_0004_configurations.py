"""Kept router and OLT configurations, their masked lines and comparisons, and
who took one with its secrets.

The configuration itself is not here: it stays sealed in the integrator.

Revision ID: nc_0004_configurations
Revises: nc_0003_device_restarts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0004_configurations"
down_revision = "nc_0003_device_restarts"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"
_TABLES = (
    "config_copies",
    "config_lines",
    "config_comparisons",
    "config_comparison_lines",
    "config_downloads",
)


def upgrade() -> None:
    op.add_column(
        "device_access",
        sa.Column(
            "config_asked", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "device_access",
        sa.Column("config_checked_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.add_column(
        "device_access",
        sa.Column("config_failed", sa.String(120)),
        schema=_SCHEMA,
    )
    op.create_table(
        "config_copies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("kept_ref", sa.String(40), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("line_count", sa.Integer(), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_copies_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_copies_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{_SCHEMA}.device_access.tenant_id", f"{_SCHEMA}.device_access.id"],
            name="fk_netctrl_copies_access",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "config_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("copy_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("line", sa.String(2000), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_lines_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_lines_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "copy_id"],
            [f"{_SCHEMA}.config_copies.tenant_id", f"{_SCHEMA}.config_copies.id"],
            name="fk_netctrl_lines_copy",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "config_comparisons",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("newer_id", sa.Uuid(), nullable=False),
        sa.Column("older_id", sa.Uuid(), nullable=False),
        sa.Column("differences", sa.Integer(), nullable=False),
        sa.Column("made_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_comparisons_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_comparisons_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "newer_id"],
            [f"{_SCHEMA}.config_copies.tenant_id", f"{_SCHEMA}.config_copies.id"],
            name="fk_netctrl_comparisons_newer",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "older_id"],
            [f"{_SCHEMA}.config_copies.tenant_id", f"{_SCHEMA}.config_copies.id"],
            name="fk_netctrl_comparisons_older",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "config_comparison_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("comparison_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("mark", sa.String(16), nullable=False),
        sa.Column("line", sa.String(2000), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_compared_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_compared_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "comparison_id"],
            [
                f"{_SCHEMA}.config_comparisons.tenant_id",
                f"{_SCHEMA}.config_comparisons.id",
            ],
            name="fk_netctrl_compared_comparison",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "config_downloads",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("copy_taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("downloaded_by", sa.String(200), nullable=False),
        sa.Column("downloaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_downloads_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_downloads_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{_SCHEMA}.device_access.tenant_id", f"{_SCHEMA}.device_access.id"],
            name="fk_netctrl_downloads_access",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_netctrl_copies_device",
        "config_copies",
        ["tenant_id", "access_id", "taken_at"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_netctrl_lines_copy",
        "config_lines",
        ["tenant_id", "copy_id", "number"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_netctrl_compared_comparison",
        "config_comparison_lines",
        ["tenant_id", "comparison_id", "number"],
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    for name in _TABLES:
        where = f"{_SCHEMA}.{name}"
        op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {name}_tenant_isolation ON {where} "
            f"USING ({same}) WITH CHECK ({same})"
        )
        for role in ("app_user", "platform_api"):
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    for name in reversed(_TABLES):
        op.drop_table(name, schema=_SCHEMA)
    for column in ("config_failed", "config_checked_at", "config_asked"):
        op.drop_column("device_access", column, schema=_SCHEMA)

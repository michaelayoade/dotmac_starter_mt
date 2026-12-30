"""Forms opened to the public, with the consent words shown.

Revision ID: fm_0002_openings
Revises: fm_0001_forms
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fm_0002_openings"
down_revision = "fm_0001_forms"
branch_labels = None
depends_on = None

_SCHEMA = "mod_forms"
_TABLE = f"{_SCHEMA}.form_openings"


def upgrade() -> None:
    op.create_table(
        "form_openings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("form_id", sa.Uuid(), nullable=False),
        sa.Column("form_version_id", sa.Uuid(), nullable=False),
        sa.Column("form_name", sa.String(200), nullable=False),
        sa.Column("consent_text", sa.String(2000), nullable=False),
        sa.Column("hand_in", sa.String(80), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_form_openings_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "form_version_id"],
            [f"{_SCHEMA}.form_versions.tenant_id", f"{_SCHEMA}.form_versions.id"],
            name="fk_form_openings_version",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_form_openings_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_form_openings_open",
        "form_openings",
        ["tenant_id", "form_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY form_openings_tenant_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    # an opening is the record of what was shown: closed, never removed
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_TABLE} TO app_user;")


def downgrade() -> None:
    op.drop_table("form_openings", schema=_SCHEMA)

"""Links as the devices report them, beside the recorded ones.

Revision ID: nt_0005_reported_links
Revises: nt_0004_path_retired
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nt_0005_reported_links"
down_revision = "nt_0004_path_retired"
branch_labels = None
depends_on = None
_SCHEMA = "mod_nettop"


def upgrade() -> None:
    op.create_table(
        "reported_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_nettop_reported_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_nettop_reported_tenant_id_id"),
        sa.Column("reporter_ref", sa.String(200), nullable=False),
        sa.Column("other_ref", sa.String(200), nullable=False),
        sa.Column("reporter_port", sa.String(120), nullable=False),
        sa.Column("other_port", sa.String(120), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "tenant_id",
            "reporter_ref",
            "other_ref",
            "reporter_port",
            name="uq_nettop_reported_link",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.reported_links"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY reported_links_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    # as last read from the devices: nothing is lost that cannot be read again
    op.drop_table("reported_links", schema=_SCHEMA)

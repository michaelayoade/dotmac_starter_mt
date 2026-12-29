"""Exports a connection brings in, sealed with the app key.

One table under forced row security, holding only the sealed form: kernel 0042's
``app_key_guard`` refuses any other writer of the column. A row goes when its end
date passes or its module lets it go. Going back is refused while a row exists.

Revision ID: ig_0027_brought_content
Revises: ig_0026_value_checks
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0027_brought_content"
down_revision = "ig_0026_value_checks"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_brought_content"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("owner", sa.String(64), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("capability_id", sa.String(160), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("brought_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content_secret_sealed", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_expires",
        _TABLE,
        ["tenant_id", "expires_at"],
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    op.execute(
        f"CREATE TRIGGER app_key_guard_content_secret_sealed BEFORE INSERT OR "
        f"UPDATE ON {where} FOR EACH ROW EXECUTE FUNCTION "
        "public.app_key_guard('content_secret_sealed');"
    )
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY {_TABLE}_tenant_isolation ON {where}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    for role in ("PUBLIC", "platform_api", "app_user"):
        op.execute(f"REVOKE ALL ON {where} FROM {role};")
    for role in ("app_user", "app_admin"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role};")


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            ALTER TABLE mod_intg.tenant_brought_content NO FORCE ROW LEVEL SECURITY;
            IF EXISTS (SELECT 1 FROM mod_intg.tenant_brought_content) THEN
                RAISE EXCEPTION 'ig_0027 downgrade refuses while content is kept';
            END IF;
        END $$;
        """
    )
    op.drop_table(_TABLE, schema=_SCHEMA)

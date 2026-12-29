"""One draft beside an organisation's brand history.

Revision ID: bp_0005_brand_draft
Revises: bp_0004_tax_number
Create Date: 2026-12-27

Tenant plane only. `mod_brand.brand_profile_drafts` holds at most one row per
organisation, which may be changed and removed; tenant row rules are enabled and
forced. The history table is untouched and stays append-only.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "bp_0005_brand_draft"
down_revision = "bp_0004_tax_number"
branch_labels = None
depends_on = None

_TABLE = "mod_brand.brand_profile_drafts"


def _text(name: str, length: int, nullable: bool = True) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.String(length=length), nullable=nullable)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("brand_profiles"):
        return
    op.create_table(
        "brand_profile_drafts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("based_on", sa.Integer(), nullable=False),
        _text("saved_by", 200, nullable=False),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text()),
        _text("display_name", 160, nullable=False),
        _text("product_name", 160),
        _text("tagline", 255),
        _text("legal_name", 200),
        sa.Column("legal_address", postgresql.JSONB()),
        _text("tax_number", 80),
        _text("primary_hex", 7),
        _text("accent_hex", 7),
        _text("logo_file_ref", 200),
        _text("dark_logo_file_ref", 200),
        _text("icon_file_ref", 200),
        _text("support_email", 255),
        _text("support_phone", 40),
        _text("support_url", 512),
        _text("sender_email", 255),
        _text("sender_name", 160),
        sa.Column("enabled_surfaces", postgresql.JSONB()),
        _text("default_locale", 35),
        _text("default_timezone", 64),
        _text("mobile_build_profile_ref", 200),
        sa.Column("locked_fields", postgresql.JSONB()),
        sa.UniqueConstraint("tenant_id", name="uq_brand_profile_drafts_tenant"),
        schema="mod_brand",
    )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY brand_profile_drafts_tenant_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"REVOKE ALL ON {_TABLE} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_user")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_admin")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {_TABLE}")

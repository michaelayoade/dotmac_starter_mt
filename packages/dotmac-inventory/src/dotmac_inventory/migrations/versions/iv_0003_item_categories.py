"""Item categories, a tree without circles.

Drafted from the record's definition (item_categories).

Revision ID: iv_0003_item_categories
Revises: iv_0002_reservation_live_rule
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0003_item_categories"
down_revision = "iv_0002_reservation_live_rule"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "tree_guard.v1",
)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    op.create_table(
        "item_categories",
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("parent", sa.Uuid(), nullable=True),
        sa.Column("reorder_at", sa.Numeric(precision=20, scale=6), nullable=True),
        sa.Column("lowest_stock", sa.Numeric(precision=20, scale=6), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("lowest_stock >= 0", name="ck_item_categories_lowest_stock"),
        sa.CheckConstraint("reorder_at >= 0", name="ck_item_categories_reorder_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "parent"],
            [
                "mod_inventory.item_categories.tenant_id",
                "mod_inventory.item_categories.id",
            ],
            name="fk_item_categories_parent",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_item_categories_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_item_categories_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_item_categories_tenant_id_id"),
        schema="mod_inventory",
    )
    op.create_index(
        "ix_item_categories_parent",
        "item_categories",
        ["tenant_id", "parent"],
        unique=False,
        schema="mod_inventory",
    )
    op.execute("ALTER TABLE mod_inventory.item_categories ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_inventory.item_categories FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY item_categories_tenant_isolation ON mod_inventory.item_categories USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_inventory.item_categories TO app_user"
    )
    op.execute(
        "CREATE TRIGGER item_categories_lock_tree BEFORE INSERT OR UPDATE ON mod_inventory.item_categories FOR EACH STATEMENT EXECUTE FUNCTION public.dotmac_lock_tree()"
    )
    op.execute(
        "CREATE TRIGGER item_categories_no_circle BEFORE INSERT OR UPDATE OF id, tenant_id, parent ON mod_inventory.item_categories FOR EACH ROW EXECUTE FUNCTION public.dotmac_refuse_circle('parent')"
    )


def downgrade() -> None:
    op.drop_table("item_categories", schema="mod_inventory")

"""Region, the list of our own parts of the working area, drafted from its class.

The tree functions came with `0050_places`. 0063 belongs to the access link:
whichever of the two joins second points at the other.

Revision ID: 0064_regions
Revises: 0063_access_links
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0064_regions"
down_revision = "0063_access_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "regions",
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=True),
        sa.Column("parent", sa.Uuid(), nullable=True),
        sa.Column("colour", sa.String(length=6), nullable=True),
        sa.Column("position", sa.String(length=40), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "active", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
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
        sa.CheckConstraint("parent <> id", name="ck_regions_not_itself"),
        sa.CheckConstraint(
            "colour IN ('grey', 'red', 'orange', 'yellow', 'green', 'blue', "
            "'purple')",
            name="ck_regions_colour",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "parent"],
            ["regions.tenant_id", "regions.id"],
            name="fk_regions_parent",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_regions_tenant", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_regions_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_regions_tenant_id_id"),
    )
    op.create_index(
        "ix_regions_parent", "regions", ["tenant_id", "parent"], unique=False
    )
    op.create_index(
        "uq_regions_active_name",
        "regions",
        ["tenant_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.execute("ALTER TABLE public.regions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.regions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY regions_tenant_isolation ON public.regions USING "
        "(tenant_id = public.app_current_tenant_id()) WITH CHECK "
        "(tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.regions TO app_user")
    op.execute(
        "CREATE TRIGGER regions_lock_tree BEFORE INSERT OR UPDATE ON public.regions "
        "FOR EACH STATEMENT EXECUTE FUNCTION public.dotmac_lock_tree()"
    )
    op.execute(
        "CREATE TRIGGER regions_no_circle BEFORE INSERT OR UPDATE OF id, tenant_id, "
        "parent ON public.regions FOR EACH ROW EXECUTE FUNCTION "
        "public.dotmac_refuse_circle('parent')"
    )


def downgrade() -> None:
    op.drop_index("uq_regions_active_name", table_name="regions")
    op.drop_index("ix_regions_parent", table_name="regions")
    op.drop_table("regions")

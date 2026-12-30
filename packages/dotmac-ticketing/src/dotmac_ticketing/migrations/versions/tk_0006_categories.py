"""Ticket categories: one list, up to two levels, with the links a category needs.

ADDS ONLY. `ticket_categories` (parent, code, name, colour, icon, default
priority and team, position, active, version), `ticket_category_links` (the link
kinds a ticket of the category must carry; kinds sharing an `any_of` group are
alternatives) and `tickets.category_id` (a composite reference, so a ticket can
only name a category of its own tenant). A trigger keeps the list two levels deep.
`tk_0004` and `tk_0005` are retired numbers; this revision follows `tk_0003`.

Tenant plane only: the platform plane has no twin of these tables (a named gap).
Plain columns are empty-able or carry a server default, because ERP v2's importer
writes the older tables directly. Row security is enabled and forced per table
with literal SQL (the composed gate reads this file without importing it).

Revision ID: tk_0006_categories
Revises: tk_0003_idempotency_ledger
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0006_categories"
down_revision = "tk_0003_idempotency_ledger"
branch_labels = None
depends_on = None

MODULE_CODE = "ticketing"
COMMON_REQUIRES = ("module_database_roles.v1",)
TENANT_REQUIRES = ("tenant_scope_catalog.v1",)
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES

_SCHEMA = "mod_tkt"


def _cols() -> list[sa.Column]:
    """The columns every table here carries."""
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    ]


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"],
        ["public.tenants.id"],
        ondelete="CASCADE",
        name=f"fk_{table}_tenant",
    )


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    if ModulePlane.TENANT not in planes:
        return
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    _upgrade_tenant_plane()


def _upgrade_tenant_plane() -> None:
    op.create_table(
        "ticket_categories",
        *_cols(),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("code", sa.String(80), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("colour", sa.String(16), nullable=True),
        sa.Column("icon", sa.String(60), nullable=True),
        sa.Column(
            "position", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("default_priority", sa.String(16), nullable=True),
        sa.Column("default_team_id", sa.Uuid(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        _tenant_fk("ticket_categories"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_ticket_categories_code"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_ticket_categories_tenant_id_id"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            ["mod_tkt.ticket_categories.tenant_id", "mod_tkt.ticket_categories.id"],
            name="fk_ticket_categories_parent",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_categories_tenant_parent",
        "ticket_categories",
        ["tenant_id", "parent_id"],
        schema=_SCHEMA,
    )
    op.create_table(
        "ticket_category_links",
        *_cols(),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("link_kind", sa.String(40), nullable=False),
        sa.Column(
            "any_of", sa.SmallInteger(), nullable=False, server_default=sa.text("1")
        ),
        _tenant_fk("ticket_category_links"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            ["mod_tkt.ticket_categories.tenant_id", "mod_tkt.ticket_categories.id"],
            ondelete="CASCADE",
            name="fk_ticket_category_links_category",
        ),
        sa.UniqueConstraint(
            "tenant_id", "category_id", "link_kind", name="uq_ticket_category_links"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ticket_category_links_id"),
        schema=_SCHEMA,
    )
    op.add_column(
        "tickets",
        sa.Column("category_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_tickets_category",
        "tickets",
        "ticket_categories",
        ["tenant_id", "category_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )
    op.create_index(
        "ix_tickets_tenant_category",
        "tickets",
        ["tenant_id", "category_id"],
        schema=_SCHEMA,
    )
    # Two levels at most: a parent has no parent, and a category that has
    # children cannot be given one.
    op.execute(
        """
        CREATE FUNCTION mod_tkt.check_category_depth() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            IF NEW.parent_id IS NOT NULL THEN
                -- One editor at a time per tenant, so two edits that are each
                -- fine alone can never make three levels together.
                PERFORM pg_advisory_xact_lock(
                    hashtextextended('ticket_categories:' || NEW.tenant_id::text, 0)
                );
                IF NEW.parent_id = NEW.id THEN
                    RAISE EXCEPTION 'a category cannot be its own parent'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF EXISTS (
                    SELECT 1 FROM mod_tkt.ticket_categories p
                    WHERE p.tenant_id = NEW.tenant_id AND p.id = NEW.parent_id
                      AND p.parent_id IS NOT NULL
                ) THEN
                    RAISE EXCEPTION 'categories go two levels deep at most'
                        USING ERRCODE = 'check_violation';
                END IF;
                IF EXISTS (
                    SELECT 1 FROM mod_tkt.ticket_categories c
                    WHERE c.tenant_id = NEW.tenant_id AND c.parent_id = NEW.id
                ) THEN
                    RAISE EXCEPTION 'a category with children cannot be a child'
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;
            RETURN NEW;
        END
        $fn$;
        """
    )
    op.execute(
        "CREATE TRIGGER ticket_categories_depth "
        "BEFORE INSERT OR UPDATE OF parent_id ON mod_tkt.ticket_categories "
        "FOR EACH ROW EXECUTE FUNCTION mod_tkt.check_category_depth();"
    )

    op.execute("ALTER TABLE mod_tkt.ticket_categories ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_categories FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_categories_tenant_isolation ON mod_tkt.ticket_categories
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_categories TO app_user;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_categories TO platform_api;"
    )
    op.execute("ALTER TABLE mod_tkt.ticket_category_links ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_category_links FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_category_links_tenant_isolation ON mod_tkt.ticket_category_links
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tkt.ticket_category_links TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tkt.ticket_category_links TO platform_api;"
    )


def downgrade() -> None:
    # Refuse while the data this revision made still exists: going down would
    # delete it. Empty it on purpose first.
    op.execute(
        """
        DO $guard$
        BEGIN
        IF to_regclass('mod_tkt.ticket_categories') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_categories) THEN
            RAISE EXCEPTION 'refusing to downgrade: categories exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        IF to_regclass('mod_tkt.ticket_category_links') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_category_links) THEN
            RAISE EXCEPTION 'refusing to downgrade: needed links exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        IF EXISTS (SELECT 1 FROM mod_tkt.tickets WHERE category_id IS NOT NULL) THEN
            RAISE EXCEPTION 'refusing to downgrade: tickets have categories' USING ERRCODE = 'feature_not_supported';
        END IF;
        END
        $guard$;
        """
    )
    op.execute("DROP INDEX IF EXISTS mod_tkt.ix_tickets_tenant_category;")
    op.execute(
        "ALTER TABLE IF EXISTS mod_tkt.tickets DROP CONSTRAINT IF EXISTS fk_tickets_category;"
    )
    op.execute(
        "ALTER TABLE IF EXISTS mod_tkt.tickets DROP COLUMN IF EXISTS category_id;"
    )
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_category_links CASCADE;")
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_categories CASCADE;")
    op.execute("DROP FUNCTION IF EXISTS mod_tkt.check_category_depth();")

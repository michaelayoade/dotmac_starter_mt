"""People on a ticket, what it is about, and related tickets.

ADDS ONLY. `ticket_people` (a person in a role, with who chose them and when
they left), `ticket_links` (kind plus exactly one of an id or a short text) and
`ticket_relations` (related, duplicate, merged into; at most one merge per
ticket, never to itself).

Tenant plane only: the platform plane has no twin of these tables (a named gap).
Plain columns are empty-able or carry a server default, because ERP v2's importer
writes the older tables directly. Row security is enabled and forced per table
with literal SQL (the composed gate reads this file without importing it).

Revision ID: tk_0008_people_links_relations
Revises: tk_0007_reasons_settings
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0008_people_links_relations"
down_revision = "tk_0007_reasons_settings"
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
        "ticket_people",
        *_cols(),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column(
            "added_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        _tenant_fk("ticket_people"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            ["mod_tkt.tickets.tenant_id", "mod_tkt.tickets.id"],
            ondelete="CASCADE",
            name="fk_ticket_people_ticket",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ticket_people_tenant_id_id"),
        sa.CheckConstraint(
            "source IN ('person', 'rule', 'import')", name="ck_ticket_people_source"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_ticket_people_live",
        "ticket_people",
        ["tenant_id", "ticket_id", "person_id", "role"],
        unique=True,
        postgresql_where=sa.text("left_at IS NULL"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_people_person",
        "ticket_people",
        ["tenant_id", "person_id"],
        schema=_SCHEMA,
    )
    op.create_table(
        "ticket_links",
        *_cols(),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("ref_id", sa.Uuid(), nullable=True),
        sa.Column("ref_text", sa.String(180), nullable=True),
        sa.Column("label", sa.String(200), nullable=True),
        _tenant_fk("ticket_links"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            ["mod_tkt.tickets.tenant_id", "mod_tkt.tickets.id"],
            ondelete="CASCADE",
            name="fk_ticket_links_ticket",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ticket_links_tenant_id_id"),
        sa.CheckConstraint(
            "(ref_id IS NULL) <> (ref_text IS NULL)", name="ck_ticket_links_one_ref"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_ticket_links_ref_id",
        "ticket_links",
        ["tenant_id", "ticket_id", "kind", "ref_id"],
        unique=True,
        postgresql_where=sa.text("ref_id IS NOT NULL"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_ticket_links_ref_text",
        "ticket_links",
        ["tenant_id", "ticket_id", "kind", "ref_text"],
        unique=True,
        postgresql_where=sa.text("ref_text IS NOT NULL"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_links_kind_ref",
        "ticket_links",
        ["tenant_id", "kind", "ref_id"],
        schema=_SCHEMA,
    )
    op.create_table(
        "ticket_relations",
        *_cols(),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("other_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        _tenant_fk("ticket_relations"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            ["mod_tkt.tickets.tenant_id", "mod_tkt.tickets.id"],
            ondelete="CASCADE",
            name="fk_ticket_relations_ticket",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "other_id"],
            ["mod_tkt.tickets.tenant_id", "mod_tkt.tickets.id"],
            ondelete="CASCADE",
            name="fk_ticket_relations_other",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ticket_relations_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "ticket_id", "other_id", "kind", name="uq_ticket_relations"
        ),
        sa.CheckConstraint(
            "ticket_id <> other_id", name="ck_ticket_relations_not_self"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_ticket_relations_one_merge",
        "ticket_relations",
        ["tenant_id", "ticket_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'merged_into'"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_relations_other",
        "ticket_relations",
        ["tenant_id", "other_id"],
        schema=_SCHEMA,
    )

    op.execute("ALTER TABLE mod_tkt.ticket_people ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_people FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_people_tenant_isolation ON mod_tkt.ticket_people
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_people TO app_user;")
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_people TO platform_api;")
    op.execute("ALTER TABLE mod_tkt.ticket_links ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_links FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_links_tenant_isolation ON mod_tkt.ticket_links
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tkt.ticket_links TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tkt.ticket_links TO platform_api;"
    )
    op.execute("ALTER TABLE mod_tkt.ticket_relations ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_relations FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_relations_tenant_isolation ON mod_tkt.ticket_relations
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tkt.ticket_relations TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tkt.ticket_relations TO platform_api;"
    )


def downgrade() -> None:
    # Refuse while the data this revision made still exists: going down would
    # delete it. Empty it on purpose first.
    op.execute(
        """
        DO $guard$
        BEGIN
        IF to_regclass('mod_tkt.ticket_people') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_people) THEN
            RAISE EXCEPTION 'refusing to downgrade: people on tickets exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        IF to_regclass('mod_tkt.ticket_links') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_links) THEN
            RAISE EXCEPTION 'refusing to downgrade: links exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        IF to_regclass('mod_tkt.ticket_relations') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_relations) THEN
            RAISE EXCEPTION 'refusing to downgrade: related tickets exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        END
        $guard$;
        """
    )
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_relations CASCADE;")
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_links CASCADE;")
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_people CASCADE;")

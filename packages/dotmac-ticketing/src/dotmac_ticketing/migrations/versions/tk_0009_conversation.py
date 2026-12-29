"""Mentions, edited and removed comments, and the hidden description.

ADDS ONLY. `ticket_mentions` (a person or a team named in a comment),
`ticket_comments.edited_at/edited_by_id/deleted_at/deleted_by_id` (the old text
goes to `ticket_changes` with item kind `comment`; the row only says that and
when), `ticket_comments (tenant_id, id)` unique for the composite reference, and
`tickets.description_internal` (TRUE by default: a ticket that does not say is
hidden from the requester; existing rows get the same value).

Tenant plane only: the platform plane has no twin of these tables (a named gap).
Plain columns are empty-able or carry a server default, because ERP v2's importer
writes the older tables directly. Row security is enabled and forced per table
with literal SQL (the composed gate reads this file without importing it).

Revision ID: tk_0009_conversation
Revises: tk_0008_people_links_relations
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0009_conversation"
down_revision = "tk_0008_people_links_relations"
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
    op.create_unique_constraint(
        "uq_ticket_comments_tenant_id_id",
        "ticket_comments",
        ["tenant_id", "id"],
        schema=_SCHEMA,
    )
    for name, kind in (
        ("edited_at", sa.DateTime(timezone=True)),
        ("edited_by_id", sa.Uuid()),
        ("deleted_at", sa.DateTime(timezone=True)),
        ("deleted_by_id", sa.Uuid()),
    ):
        op.add_column(
            "ticket_comments", sa.Column(name, kind, nullable=True), schema=_SCHEMA
        )
    op.add_column(
        "tickets",
        sa.Column(
            "description_internal",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "ticket_mentions",
        *_cols(),
        sa.Column("comment_id", sa.Uuid(), nullable=False),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=True),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column(
            "added_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        _tenant_fk("ticket_mentions"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "comment_id"],
            ["mod_tkt.ticket_comments.tenant_id", "mod_tkt.ticket_comments.id"],
            ondelete="CASCADE",
            name="fk_ticket_mentions_comment",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            ["mod_tkt.tickets.tenant_id", "mod_tkt.tickets.id"],
            ondelete="CASCADE",
            name="fk_ticket_mentions_ticket",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ticket_mentions_tenant_id_id"),
        sa.CheckConstraint(
            "(person_id IS NULL) <> (team_id IS NULL)",
            name="ck_ticket_mentions_one_target",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_ticket_mentions_person",
        "ticket_mentions",
        ["tenant_id", "comment_id", "person_id"],
        unique=True,
        postgresql_where=sa.text("person_id IS NOT NULL AND removed_at IS NULL"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_ticket_mentions_team",
        "ticket_mentions",
        ["tenant_id", "comment_id", "team_id"],
        unique=True,
        postgresql_where=sa.text("team_id IS NOT NULL AND removed_at IS NULL"),
        schema=_SCHEMA,
    )

    op.execute("ALTER TABLE mod_tkt.ticket_mentions ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_mentions FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_mentions_tenant_isolation ON mod_tkt.ticket_mentions
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_mentions TO app_user;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_mentions TO platform_api;"
    )


def downgrade() -> None:
    # Refuse while the data this revision made still exists: going down would
    # delete it. Empty it on purpose first.
    op.execute(
        """
        DO $guard$
        BEGIN
        IF to_regclass('mod_tkt.ticket_mentions') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_mentions) THEN
            RAISE EXCEPTION 'refusing to downgrade: mentions exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        IF EXISTS (SELECT 1 FROM mod_tkt.ticket_comments WHERE edited_at IS NOT NULL OR deleted_at IS NOT NULL) THEN
            RAISE EXCEPTION 'refusing to downgrade: edited or removed comments exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        IF EXISTS (SELECT 1 FROM mod_tkt.tickets WHERE NOT description_internal) THEN
            RAISE EXCEPTION 'refusing to downgrade: tickets show their description' USING ERRCODE = 'feature_not_supported';
        END IF;
        END
        $guard$;
        """
    )
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_mentions CASCADE;")
    op.execute(
        "ALTER TABLE IF EXISTS mod_tkt.tickets DROP COLUMN IF EXISTS description_internal;"
    )
    for column in ("edited_at", "edited_by_id", "deleted_at", "deleted_by_id"):
        op.execute(
            f"ALTER TABLE IF EXISTS mod_tkt.ticket_comments DROP COLUMN IF EXISTS {column};"
        )
    op.execute(
        "ALTER TABLE IF EXISTS mod_tkt.ticket_comments "
        "DROP CONSTRAINT IF EXISTS uq_ticket_comments_tenant_id_id;"
    )

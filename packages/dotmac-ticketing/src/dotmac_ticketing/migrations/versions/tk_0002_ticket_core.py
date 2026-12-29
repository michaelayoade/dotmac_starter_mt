"""Ticket core: version, opener, author kind, list indexes and the change history.

ADDS ONLY. ERP v2 already installs `tk_0001_tickets` and holds ticket rows, so
nothing here renames, drops, retypes or tightens an existing column:

* `tickets`, `platform_tickets`: `opened_by_id` (nullable) and `version` (NOT
  NULL, server default 1, so every existing row starts at version 1).
* `ticket_comments`, `platform_ticket_comments`: `is_internal` now defaults to
  TRUE (a comment that does not say is never shown to a customer; existing rows
  keep their value). `author_kind` (nullable, NO
  default: an existing or imported comment whose author kind nobody knows reads
  as unknown, never as staff. The service's own commands always set it).
* `tickets`: two list indexes, `(tenant_id, created_at, id)` and
  `(tenant_id, updated_at, id)`, for page-numbered lists ordered by the sort key
  and then `id`.
* `ticket_changes` and `platform_ticket_changes`: one line per changed field.

## The history is append-only by trigger, and by privilege

A `BEFORE UPDATE OR DELETE` row trigger and a `BEFORE TRUNCATE` statement trigger
refuse every change to a history line, whoever asks, including the table owner:
a grant can be widened later, a trigger has to be dropped on purpose. The one
thing let through is the deletion that PostgreSQL itself runs when a whole tenant
is removed (the tenant foreign key cascades; that runs nested inside the foreign
key's own trigger, which `pg_trigger_depth()` shows) AND only when the tenant
row is already gone. The function is deliberately not SECURITY DEFINER: Sub's
own policy refuses definer functions outside its allowlist, and a role that
cannot read the tenant table is refused here too. `app_user` and
`platform_api` also receive SELECT and INSERT only, and UPDATE and DELETE are
revoked by name. The composite foreign key from a line to its ticket has NO
action on delete, so a ticket that has history cannot be deleted by accident.

New in this revision, all optional and with no default, so an importer that
writes only the first revision's columns keeps working: on `tickets` the
requester kind and e-mail, the opener kind, contact name, e-mail, phone and
address, the opening date and the resolution text; on the history, the ticket
version (or a group), and an optional item kind and id. Lines read in order by
`effective_at` and then the ticket version.

The platform side has no writers yet (a gap to close before a control plane
adopts it); the table exists so the two planes do not drift.

Revision ID: tk_0002_ticket_core
Revises: tk_0001_tickets
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0002_ticket_core"
down_revision = "tk_0001_tickets"
branch_labels = None
depends_on = None

MODULE_CODE = "ticketing"

# Same effects as the first revision, repeated as literals so the composed gate
# can read them statically. Nothing new is required: this revision only touches
# tables that the first one created, in the planes the assembly selected.
COMMON_REQUIRES = ("module_database_roles.v1",)
TENANT_REQUIRES = ("tenant_scope_catalog.v1",)
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES

_SCHEMA = "mod_tkt"


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    tenant_plane = ModulePlane.TENANT in planes
    platform_plane = ModulePlane.PLATFORM in planes

    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    if tenant_plane:
        require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    if platform_plane:
        require_prerequisites(op.get_bind(), PLATFORM_REQUIRES)

    if tenant_plane:
        _upgrade_tenant_plane()
    if platform_plane:
        _upgrade_platform_plane()


def _add_ticket_columns(table: str) -> None:
    op.add_column(
        table,
        sa.Column("opened_by_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        table,
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        schema=_SCHEMA,
    )
    # Optional and without defaults, so an importer that writes only the columns
    # of the first revision keeps working unchanged.
    for name, kind in (
        ("requester_kind", sa.String(16)),
        ("requester_email", sa.String(320)),
        ("opener_kind", sa.String(16)),
        ("contact_name", sa.String(200)),
        ("contact_email", sa.String(320)),
        ("contact_phone", sa.String(60)),
        ("contact_address", sa.Text()),
        ("opened_at", sa.DateTime(timezone=True)),
        ("resolution_text", sa.Text()),
    ):
        op.add_column(table, sa.Column(name, kind, nullable=True), schema=_SCHEMA)


def _add_comment_columns(table: str) -> None:
    op.add_column(
        table,
        sa.Column(
            "author_kind",
            sa.String(16),
            nullable=True,
        ),
        schema=_SCHEMA,
    )
    for name, size in (("author_email", 320), ("author_code", 120)):
        op.add_column(
            table, sa.Column(name, sa.String(size), nullable=True), schema=_SCHEMA
        )
    # A comment that does not say whether it is internal must never be shown to
    # a customer: the default becomes TRUE. Existing rows are not touched (a
    # column default applies to future inserts only).
    op.execute(
        f"ALTER TABLE {_SCHEMA}.{table} ALTER COLUMN is_internal SET DEFAULT true;"
    )


def _change_columns() -> list[sa.Column]:
    return [
        sa.Column("field", sa.String(40), nullable=False),
        sa.Column("old_value", sa.Text(), nullable=True),
        sa.Column("new_value", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="change"),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("actor_email", sa.String(320), nullable=True),
        sa.Column("actor_code", sa.String(120), nullable=True),
        sa.Column("origin", sa.String(40), nullable=False),
        sa.Column("ticket_version", sa.Integer(), nullable=True),
        sa.Column("line_no", sa.Integer(), nullable=True),
        sa.Column("item_kind", sa.String(40), nullable=True),
        sa.Column("item_id", sa.Uuid(), nullable=True),
    ]


def _upgrade_tenant_plane() -> None:
    _add_ticket_columns("tickets")
    _add_comment_columns("ticket_comments")
    op.create_index(
        "ix_tickets_tenant_created",
        "tickets",
        ["tenant_id", "created_at", "id"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_tickets_tenant_updated",
        "tickets",
        ["tenant_id", "updated_at", "id"],
        schema=_SCHEMA,
    )

    op.create_table(
        "ticket_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        *_change_columns(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_ticket_changes_tenant",
        ),
        # No ON DELETE action: NO ACTION refuses removing a ticket that has
        # history. History is never taken away as a side effect.
        sa.ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            ["mod_tkt.tickets.tenant_id", "mod_tkt.tickets.id"],
            name="fk_ticket_changes_ticket",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_changes_tenant_ticket",
        "ticket_changes",
        ["tenant_id", "ticket_id", "effective_at", "ticket_version"],
        schema=_SCHEMA,
    )

    # Literal SQL per table: the composed gate reads this file statically.
    op.execute("ALTER TABLE mod_tkt.ticket_changes ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_changes FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_changes_tenant_isolation ON mod_tkt.ticket_changes
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute("GRANT SELECT, INSERT ON mod_tkt.ticket_changes TO app_user;")
    op.execute("GRANT SELECT, INSERT ON mod_tkt.ticket_changes TO platform_api;")
    op.execute("REVOKE UPDATE, DELETE ON mod_tkt.ticket_changes FROM app_user;")
    op.execute("REVOKE UPDATE, DELETE ON mod_tkt.ticket_changes FROM platform_api;")
    op.execute(
        """
        CREATE FUNCTION mod_tkt.refuse_history_change() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            -- The only way through: a tenant being removed. The cascade deletes
            -- run nested inside the foreign key's own trigger, and by then the
            -- tenant row itself is gone. A nested delete while the tenant still
            -- exists (any other trigger or function) is refused like the rest.
            IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
               AND NOT EXISTS (
                   SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id
               ) THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'ticket history is append-only'
                USING ERRCODE = 'insufficient_privilege';
        END
        $fn$;
        """
    )
    op.execute(
        "CREATE TRIGGER ticket_changes_append_only "
        "BEFORE UPDATE OR DELETE ON mod_tkt.ticket_changes "
        "FOR EACH ROW EXECUTE FUNCTION mod_tkt.refuse_history_change();"
    )
    op.execute(
        "CREATE TRIGGER ticket_changes_no_truncate "
        "BEFORE TRUNCATE ON mod_tkt.ticket_changes "
        "FOR EACH STATEMENT EXECUTE FUNCTION mod_tkt.refuse_history_change();"
    )


def _upgrade_platform_plane() -> None:
    _add_ticket_columns("platform_tickets")
    _add_comment_columns("platform_ticket_comments")

    op.create_table(
        "platform_ticket_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        *_change_columns(),
        # NO ACTION on delete, as on the tenant plane.
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["mod_tkt.platform_tickets.id"],
            name="fk_platform_ticket_changes_ticket",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_platform_ticket_changes_ticket",
        "platform_ticket_changes",
        ["ticket_id", "effective_at", "ticket_version"],
        schema=_SCHEMA,
    )

    op.execute(
        "GRANT SELECT, INSERT ON mod_tkt.platform_ticket_changes TO platform_api;"
    )
    op.execute("GRANT SELECT, INSERT ON mod_tkt.platform_ticket_changes TO app_admin;")
    op.execute(
        "REVOKE UPDATE, DELETE ON mod_tkt.platform_ticket_changes FROM platform_api;"
    )
    # The revoke is the isolation on this plane, exactly as in the first revision.
    op.execute("REVOKE ALL ON mod_tkt.platform_ticket_changes FROM app_user;")


def downgrade() -> None:
    # Drops only what this revision added. The change history goes with it: a
    # downgrade is a deliberate operator act on a database that is being rolled
    # back as a whole.
    op.execute("DROP TABLE IF EXISTS mod_tkt.platform_ticket_changes CASCADE;")
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_changes CASCADE;")
    op.execute("DROP FUNCTION IF EXISTS mod_tkt.refuse_history_change();")
    for table in ("tickets", "platform_tickets"):
        for column in (
            "requester_kind",
            "requester_email",
            "opener_kind",
            "contact_name",
            "contact_email",
            "contact_phone",
            "contact_address",
            "opened_at",
            "resolution_text",
        ):
            op.execute(f"ALTER TABLE mod_tkt.{table} DROP COLUMN IF EXISTS {column};")
    op.execute("DROP INDEX IF EXISTS mod_tkt.ix_tickets_tenant_updated;")
    op.execute("DROP INDEX IF EXISTS mod_tkt.ix_tickets_tenant_created;")
    for table in ("ticket_comments", "platform_ticket_comments"):
        op.execute(
            f"ALTER TABLE mod_tkt.{table} ALTER COLUMN is_internal SET DEFAULT false;"
        )
    for table in ("ticket_comments", "platform_ticket_comments"):
        for column in ("author_kind", "author_email", "author_code"):
            op.execute(f"ALTER TABLE mod_tkt.{table} DROP COLUMN IF EXISTS {column};")
    op.execute("ALTER TABLE mod_tkt.tickets DROP COLUMN IF EXISTS version;")
    op.execute("ALTER TABLE mod_tkt.tickets DROP COLUMN IF EXISTS opened_by_id;")
    op.execute("ALTER TABLE mod_tkt.platform_tickets DROP COLUMN IF EXISTS version;")
    op.execute(
        "ALTER TABLE mod_tkt.platform_tickets DROP COLUMN IF EXISTS opened_by_id;"
    )

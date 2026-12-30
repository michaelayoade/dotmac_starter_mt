"""What was said for the whole file, the heading row, files let go, and the
matching remembered per kind.

Revision ID: im_0005_file_choices
Revises: im_0004_tenant_settings
Create Date: 2026-12-26

Existing runs keep their rows untouched: no choices, headings in row 1, files
not let go. The choices, the formats, the heading row and the destination of a
run are fixed when it is made.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "im_0005_file_choices"
down_revision = "im_0004_tenant_settings"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "tenant_settings.v1",
    "tenant_audit_log.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_imports"
_RUNS = "import_runs"
_MATCHINGS = "import_matchings"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    for column in (
        sa.Column("choices", postgresql.JSONB(), nullable=True),
        sa.Column("heading_row", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("files_released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_checksum_sha256", sa.String(64), nullable=True),
    ):
        op.add_column(_RUNS, column, schema=_SCHEMA)
    # Every run made so far was made by staff; a new one says its audience.
    op.add_column(
        _RUNS,
        sa.Column("audience", sa.String(40), nullable=False, server_default="staff"),
        schema=_SCHEMA,
    )
    op.alter_column(_RUNS, "audience", server_default=None, schema=_SCHEMA)
    op.add_column(
        _RUNS,
        sa.Column(
            "awaiting_match", sa.Boolean(), nullable=False, server_default="false"
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        CREATE FUNCTION mod_imports.import_run_input_is_fixed() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'mod_imports: what a run was made with is fixed';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER import_runs_input_is_fixed
            BEFORE UPDATE ON mod_imports.import_runs
            FOR EACH ROW WHEN (
                OLD.choices IS DISTINCT FROM NEW.choices
                OR OLD.formats IS DISTINCT FROM NEW.formats
                OR OLD.heading_row IS DISTINCT FROM NEW.heading_row
                OR OLD.destination IS DISTINCT FROM NEW.destination
                OR OLD.audience IS DISTINCT FROM NEW.audience
            )
            EXECUTE FUNCTION mod_imports.import_run_input_is_fixed();
        """
    )

    op.create_table(
        _MATCHINGS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("headings_sha256", sa.String(64), nullable=False),
        sa.Column("heading_row", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("column_mapping", postgresql.JSONB(), nullable=False),
        sa.Column("formats", postgresql.JSONB(), nullable=True),
        sa.Column("updated_by", sa.String(120), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_import_matchings_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_import_matchings_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "kind",
            "headings_sha256",
            name="uq_import_matchings_tenant_kind_headings",
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_imports.import_matchings ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_imports.import_matchings FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY import_matchings_tenant_isolation
            ON mod_imports.import_matchings
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_imports.import_matchings "
        "TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_imports.import_matchings "
        "TO platform_api;"
    )


def downgrade() -> None:
    """Only while the older code could not wrongly continue a run: it would read
    the headings from row 1, forget the choices, or read a file already let go.
    Remembered matchings are preferences and go with their table."""
    op.execute("ALTER TABLE mod_imports.import_runs NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        DO $$
        BEGIN
            -- Whatever its status: going up again would make it staff's.
            IF EXISTS (
                SELECT 1 FROM mod_imports.import_runs WHERE audience <> 'staff'
            ) THEN
                RAISE EXCEPTION 'mod_imports: runs of another audience need im_0005';
            END IF;
            IF EXISTS (
                SELECT 1 FROM mod_imports.import_runs
                 WHERE status IN ('pending', 'running', 'dry_run_ready')
                   AND (
                        heading_row <> 1
                        OR awaiting_match
                        OR choices IS NOT NULL
                        OR files_released_at IS NOT NULL
                   )
            ) THEN
                RAISE EXCEPTION 'mod_imports: unfinished runs need im_0005';
            END IF;
        END;
        $$;
        """
    )
    op.execute("ALTER TABLE mod_imports.import_runs FORCE ROW LEVEL SECURITY;")
    op.execute("DROP TABLE mod_imports.import_matchings;")
    op.execute("DROP TRIGGER import_runs_input_is_fixed ON mod_imports.import_runs;")
    op.execute("DROP FUNCTION mod_imports.import_run_input_is_fixed();")
    for name in (
        "choices",
        "heading_row",
        "files_released_at",
        "audience",
        "awaiting_match",
        "sent_checksum_sha256",
    ):
        op.drop_column(_RUNS, name, schema=_SCHEMA)

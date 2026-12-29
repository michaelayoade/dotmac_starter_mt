"""Modes, cancelling, the claim on a file and record facts (ADR-0025 amendment).

Revision ID: im_0002_modes_cancel_claims
Revises: im_0001_import_runs
Create Date: 2026-12-24

No row outcome is changed or removed. Existing runs are given the mode that
matches what they have already done: a run made in parts, or an apply run that
has saved rows or ended, saved good rows as it went; every other run has saved
nothing and is all or nothing.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "im_0002_modes_cancel_claims"
down_revision = "im_0001_import_runs"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "tenant_settings.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_imports"
_RUNS = "import_runs"
_ROWS = "import_run_rows"
_CANCELS = "import_cancel_requests"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    op.alter_column(
        _RUNS,
        "status",
        type_=sa.String(30),
        existing_type=sa.String(20),
        existing_nullable=False,
        schema=_SCHEMA,
    )
    for column in (
        sa.Column(
            "mode", sa.String(20), nullable=False, server_default="all_or_nothing"
        ),
        sa.Column("destination", sa.String(200), nullable=False, server_default=""),
        sa.Column("sheet", sa.String(120), nullable=False, server_default=""),
        sa.Column("file_name", sa.String(255), nullable=True),
        sa.Column("formats", postgresql.JSONB(), nullable=True),
        sa.Column(
            "file_claimed", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("worker_token", sa.Uuid(), nullable=True),
        sa.Column("work_id", sa.Uuid(), nullable=True),
        sa.Column("error_row", sa.Integer(), nullable=True),
        sa.Column("error_field", sa.String(63), nullable=True),
    ):
        op.add_column(_RUNS, column, schema=_SCHEMA)
    for column in (
        sa.Column("error_field", sa.String(63), nullable=True),
        sa.Column("source_row", sa.Integer(), nullable=True),
        sa.Column("record_key_sha256", sa.String(64), nullable=True),
        sa.Column("identity_sha256", sa.String(64), nullable=True),
    ):
        op.add_column(_ROWS, column, schema=_SCHEMA)
    op.create_index(
        "ix_import_run_rows_tenant_record",
        _ROWS,
        ["tenant_id", "run_id", "record_key_sha256"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_import_run_rows_tenant_identity",
        _ROWS,
        ["tenant_id", "run_id", "identity_sha256"],
        schema=_SCHEMA,
    )

    # The backfill reads and writes every tenant's runs. FORCEd RLS would show
    # the owner no row at all and the update would pass while doing nothing.
    op.execute("ALTER TABLE mod_imports.import_runs NO FORCE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_imports.import_partitions NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        UPDATE mod_imports.import_runs AS run
           SET mode = 'good_rows'
         WHERE (
                   NOT run.dry_run
               AND (run.total_rows > 0 OR run.status IN ('completed', 'failed'))
               )
            OR EXISTS (
                   SELECT 1
                     FROM mod_imports.import_partitions AS part
                    WHERE part.tenant_id = run.tenant_id
                      AND part.run_id = run.id
               );
        """
    )
    op.execute("ALTER TABLE mod_imports.import_runs FORCE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_imports.import_partitions FORCE ROW LEVEL SECURITY;")

    op.create_index(
        "uq_import_runs_file_claim",
        _RUNS,
        ["tenant_id", "kind", "destination", "sheet", "source_checksum_sha256"],
        unique=True,
        postgresql_where=sa.text("file_claimed"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        CREATE FUNCTION mod_imports.import_run_mode_is_fixed() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'mod_imports: the mode of an import run is fixed';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER import_runs_mode_is_fixed
            BEFORE UPDATE ON mod_imports.import_runs
            FOR EACH ROW WHEN (OLD.mode IS DISTINCT FROM NEW.mode)
            EXECUTE FUNCTION mod_imports.import_run_mode_is_fixed();
        """
    )

    op.create_table(
        _CANCELS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.String(120), nullable=False),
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
            name="fk_import_cancel_requests_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [
                "mod_imports.import_runs.tenant_id",
                "mod_imports.import_runs.id",
            ],
            ondelete="CASCADE",
            name="fk_import_cancel_requests_run",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_import_cancel_requests_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "run_id", name="uq_import_cancel_requests_tenant_run"
        ),
        schema=_SCHEMA,
    )
    op.execute(
        "ALTER TABLE mod_imports.import_cancel_requests ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_imports.import_cancel_requests FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        """
        CREATE POLICY import_cancel_requests_tenant_isolation
            ON mod_imports.import_cancel_requests
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_imports.import_cancel_requests "
        "TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_imports.import_cancel_requests "
        "TO platform_api;"
    )


def downgrade() -> None:
    """Only while the older code could not misread or wrongly continue a run.

    It knows no `cancelled` or `completed_with_errors` state, would save an
    unfinished all-or-nothing import in committed chunks, and would ignore a
    stored cancel request.
    """
    op.execute("ALTER TABLE mod_imports.import_runs NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        "ALTER TABLE mod_imports.import_cancel_requests NO FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM mod_imports.import_runs
                 WHERE status IN ('cancelled', 'completed_with_errors')
            ) THEN
                RAISE EXCEPTION 'mod_imports: runs exist that im_0001 cannot read';
            END IF;
            IF EXISTS (
                SELECT 1 FROM mod_imports.import_runs
                 WHERE NOT dry_run AND mode = 'all_or_nothing'
                   AND status IN ('pending', 'running')
            ) THEN
                RAISE EXCEPTION 'mod_imports: an all-or-nothing import is unfinished';
            END IF;
            IF EXISTS (
                SELECT 1
                  FROM mod_imports.import_cancel_requests AS request
                  JOIN mod_imports.import_runs AS run
                    ON run.tenant_id = request.tenant_id AND run.id = request.run_id
                 WHERE run.status IN ('pending', 'running', 'dry_run_ready')
            ) THEN
                RAISE EXCEPTION 'mod_imports: an unfinished run has a cancel request';
            END IF;
        END;
        $$;
        """
    )
    op.execute("ALTER TABLE mod_imports.import_runs FORCE ROW LEVEL SECURITY;")
    op.execute("DROP TABLE mod_imports.import_cancel_requests;")
    op.execute("DROP TRIGGER import_runs_mode_is_fixed ON mod_imports.import_runs;")
    op.execute("DROP FUNCTION mod_imports.import_run_mode_is_fixed();")
    op.drop_index("uq_import_runs_file_claim", _RUNS, schema=_SCHEMA)
    op.drop_index("ix_import_run_rows_tenant_record", _ROWS, schema=_SCHEMA)
    op.drop_index("ix_import_run_rows_tenant_identity", _ROWS, schema=_SCHEMA)
    for name in ("error_field", "source_row", "record_key_sha256", "identity_sha256"):
        op.drop_column(_ROWS, name, schema=_SCHEMA)
    for name in (
        "mode",
        "destination",
        "sheet",
        "file_name",
        "formats",
        "file_claimed",
        "worker_token",
        "work_id",
        "error_row",
        "error_field",
    ):
        op.drop_column(_RUNS, name, schema=_SCHEMA)
    op.alter_column(
        _RUNS,
        "status",
        type_=sa.String(20),
        existing_type=sa.String(30),
        existing_nullable=False,
        schema=_SCHEMA,
    )

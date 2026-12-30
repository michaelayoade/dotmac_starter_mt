"""What a run remembers for its pages: unused headings, the original file and
the spreadsheet rows of its parts.

Revision ID: im_0003_run_memory
Revises: im_0002_modes_cancel_claims
Create Date: 2026-12-25

Every column is nullable and no row is touched: NULL means "not recorded". The
columns come under their table's tenant policy and grants. The sheet of an
original file is the `sheet` column of im_0002.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "im_0003_run_memory"
down_revision = "im_0002_modes_cancel_claims"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "tenant_settings.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_imports"
_RUNS = "import_runs"
_PARTS = "import_partitions"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    for column in (
        sa.Column("unused_columns", postgresql.JSONB(), nullable=True),
        sa.Column("original_file_id", sa.Uuid(), nullable=True),
        sa.Column("original_checksum_sha256", sa.String(64), nullable=True),
        # NULL: not asked.
        sa.Column("protective_apostrophe", sa.Boolean(), nullable=True),
    ):
        op.add_column(_RUNS, column, schema=_SCHEMA)
    op.add_column(
        _PARTS,
        sa.Column("source_rows", postgresql.JSONB(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    """Only while the older code could not misread or wrongly continue a run.

    It would forget the original file of a run, which may then be deleted, and
    would go on with a run without removing the apostrophe it was told to.
    """
    op.execute("ALTER TABLE mod_imports.import_runs NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM mod_imports.import_runs
                 WHERE original_file_id IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'mod_imports: runs keep an original file';
            END IF;
            IF EXISTS (
                SELECT 1 FROM mod_imports.import_runs
                 WHERE protective_apostrophe
                   AND status IN ('pending', 'running', 'dry_run_ready')
            ) THEN
                RAISE EXCEPTION 'mod_imports: an unfinished run removes apostrophes';
            END IF;
        END;
        $$;
        """
    )
    op.execute("ALTER TABLE mod_imports.import_runs FORCE ROW LEVEL SECURITY;")
    for name in (
        "unused_columns",
        "original_file_id",
        "original_checksum_sha256",
        "protective_apostrophe",
    ):
        op.drop_column(_RUNS, name, schema=_SCHEMA)
    op.drop_column(_PARTS, "source_rows", schema=_SCHEMA)

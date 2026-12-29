"""The banking tables written through commands only are closed by the database
too, not only by the session's check.

Revision ID: bk_0009_road_triggers
Revises: bk_0008_same_line
"""

from __future__ import annotations

from dotmac_kernel.command_guard import road_table_statements
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "bk_0009_road_triggers"
down_revision = "bk_0008_same_line"
branch_labels = None
REQUIRES = ("road_only.v1",)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_banking"
_TABLES = (
    "bank_statements",
    "bank_statement_lines",
    "cash_account_observations",
    "bank_transfers",
    "match_decisions",
    "match_allocations",
    "reconciliations",
    "bank_files",
    "bank_file_lines",
)
#: A draft reconciliation is deleted by its command: the app login keeps DELETE.
_DELETED = ("reconciliations",)
#: What the app login could delete before, for going back.
_HAD_DELETE = (
    "bank_statements",
    "bank_statement_lines",
    "bank_transfers",
    "match_decisions",
    "reconciliations",
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table in _TABLES:
        for statement in road_table_statements(_SCHEMA, table):
            op.execute(statement)
    for table in _DELETED:
        op.execute(f"GRANT DELETE ON {_SCHEMA}.{table} TO app_user")


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP TRIGGER road_only ON {_SCHEMA}.{table}")
        op.execute(f"DROP TRIGGER road_only_truncate ON {_SCHEMA}.{table}")
    for table in _HAD_DELETE:
        op.execute(f"GRANT DELETE ON {_SCHEMA}.{table} TO app_user")

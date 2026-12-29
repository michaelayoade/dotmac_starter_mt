"""The money check of withholding not noted is billing's now: what an earlier
version found under money-flows' name is kept under billing's.

Without this the finding would be shown twice, the old line never replaced, and
"since" would start again.

Revision ID: ac_0031_check_moved
Revises: ac_0030_totals_restore
Create Date: 2026-12-29
"""

from __future__ import annotations

from dotmac_kernel.migrations.row_security import require_every_organisation

from alembic import op

revision = "ac_0031_check_moved"
down_revision = "ac_0030_totals_restore"
branch_labels = None
depends_on = None

_TABLES = ("money_check_runs", "money_exceptions", "money_findings_solved")
_OLD = ("money_flows.withholding_not_noted", "money_flows")
_NEW = ("billing.withholding_not_noted", "billing")


def _move(source: tuple[str, str], target: tuple[str, str]) -> None:
    for table in _TABLES:
        op.execute(
            f"UPDATE mod_accounting.{table} "  # noqa: S608
            f"SET check_code = '{target[0]}', owner = '{target[1]}' "
            f"WHERE check_code = '{source[0]}'"
        )


def upgrade() -> None:
    require_every_organisation("ac_0031")
    _move(_OLD, _NEW)


def downgrade() -> None:
    require_every_organisation("ac_0031")
    _move(_NEW, _OLD)

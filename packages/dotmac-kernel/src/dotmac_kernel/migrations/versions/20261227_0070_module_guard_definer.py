"""The new-work guard reads ``module_states`` with its owner's right.

Every module now has its row and guard, written at each upgrade
(``module_facts``), so any login that writes a guarded table meets it.

Revision ID: 0070_module_guard_definer
Revises: 0069_grant_history
"""

from __future__ import annotations

from alembic import op

revision = "0070_module_guard_definer"
down_revision = "0069_grant_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER FUNCTION public.dotmac_refuse_new_work() SECURITY DEFINER")


def downgrade() -> None:
    op.execute("ALTER FUNCTION public.dotmac_refuse_new_work() SECURITY INVOKER")

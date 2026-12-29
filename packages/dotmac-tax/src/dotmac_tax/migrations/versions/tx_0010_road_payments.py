"""Tax payments are written through their commands only, also by the database.

Revision ID: tx_0010_road_payments
Revises: tx_0009_return_evidence
"""

from __future__ import annotations

from dotmac_kernel.command_guard import road_table_statements
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "tx_0010_road_payments"
down_revision = "tx_0009_return_evidence"
branch_labels = None
REQUIRES = ("road_only.v1",)
depends_on = resolve_depends_on(REQUIRES)

_TABLE = "mod_tax.tax_payments"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for statement in road_table_statements("mod_tax", "tax_payments"):
        op.execute(statement)


def downgrade() -> None:
    # nothing to grant back: the app login never had DELETE on it
    op.execute(f"DROP TRIGGER road_only ON {_TABLE}")
    op.execute(f"DROP TRIGGER road_only_truncate ON {_TABLE}")

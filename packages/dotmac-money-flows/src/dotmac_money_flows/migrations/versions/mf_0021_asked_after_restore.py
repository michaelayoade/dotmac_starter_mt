"""On a waiting charge, the restore it waits because of and the one a person
said "Bill it" for (D-1795).

Revision ID: mf_0021_asked_after_restore
Revises: mf_0020_waiting_row_rises

Two empty columns. No row changes. The kernel's table of restores, which a
charge asks, is required and proven.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "mf_0021_asked_after_restore"
down_revision = "mf_0020_waiting_row_rises"
branch_labels = None

MODULE_CODE = "money_flows"
COMMON_REQUIRES = ("app_restores.v1",)

depends_on = resolve_depends_on(COMMON_REQUIRES, module=MODULE_CODE)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    for column in ("asked_restore", "answered_restore"):
        op.add_column(
            "waiting_charges",
            sa.Column(column, sa.String(64), nullable=True),
            schema="mod_mflows",
        )


def downgrade() -> None:
    for column in ("answered_restore", "asked_restore"):
        op.drop_column("waiting_charges", column, schema="mod_mflows")

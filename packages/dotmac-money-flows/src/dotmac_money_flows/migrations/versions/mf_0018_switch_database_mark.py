"""The switch that charges keeps the mark of the database it was pressed in, so
a restored or copied database charges nothing until somebody presses again.

Revision ID: mf_0018_switch_database_mark
Revises: mf_0017_goodwill_kept
Create Date: 2026-12-27

A row without a mark counts as pressed elsewhere.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "mf_0018_switch_database_mark"
down_revision = "mf_0017_goodwill_kept"
branch_labels = None
REQUIRES = (
    "app_key_guard.v1",
    "role_rights.v1",
    "tenant_settings.v1",
)
#: Only the need the others come before: named twice, Alembic takes a head away
#: that isn't there (D-2606, scripts/step_heads.py). All are asked for below.
depends_on = resolve_depends_on(("role_rights.v1",))

_SCHEMA = "mod_mflows"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        "charging_switches",
        sa.Column("database_mark", sa.String(200), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            f"SELECT EXISTS (SELECT 1 FROM {_SCHEMA}.charging_switches "  # noqa: S608
            "WHERE database_mark IS NOT NULL)"
        )
    ):
        raise RuntimeError("cannot downgrade mf_0018: switches were pressed")
    op.drop_column("charging_switches", "database_mark", schema=_SCHEMA)

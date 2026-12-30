"""The module asks who holds a right: the kernel's table must be there.

Nothing is changed; the step refuses a database that lacks it.

Revision ID: sa_0010_role_rights
Revises: sa_0010_lead_address
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "sa_0010_role_rights"
down_revision = "sa_0010_lead_address"
branch_labels = None

REQUIRES = ("role_rights.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    pass

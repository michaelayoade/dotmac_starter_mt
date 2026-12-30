"""The module asks who holds a right: the kernel's table must be there.

Nothing is changed; the step refuses a database that lacks it.

Revision ID: rm_0005_role_rights
Revises: rm_0004_sees_leads
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "rm_0005_role_rights"
down_revision = "rm_0004_sees_leads"
branch_labels = None

REQUIRES = ("role_rights.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    pass

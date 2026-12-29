"""A kept approval process with one approval gets a secondary approver.

Revision ID: ex_0013_secondary_step
Revises: ex_0012_category_beyond

A secondary approver is on at the start, and a claim or advance whose process
has one approval is refused. So that nobody's claims stop at the upgrade, the
newest published process for claims and for advances is copied as the next
version. Where a path had one approval it now has a second one while a secondary
approver is asked: the same role as the first, otherwise the next manager up.
Its label tells an administrator to check who it is. Runs under way keep the
version they were sent in with. A path that needs no approval stays as it is,
and so does a draft.

Downgrading is restoring the backup: a published version is never removed.
"""

from __future__ import annotations

from dotmac_approvals import APPROVAL_PROCESSES_V1, add_second_approver
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ex_0013_secondary_step"
down_revision = "ex_0012_category_beyond"
branch_labels = None

REQUIRES = (APPROVAL_PROCESSES_V1.name,)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    add_second_approver(("expense.claim", "expense.advance"), step=revision)


def downgrade() -> None:
    raise RuntimeError("restore the backup: published versions are kept")

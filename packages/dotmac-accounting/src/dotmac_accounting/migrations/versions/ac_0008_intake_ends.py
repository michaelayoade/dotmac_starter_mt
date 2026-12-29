"""The posting intake ends: refuse while anything still waits in it.

Its rows and tables stay, read as history. Nothing reads or posts a waiting row
after this, so none may be left.

Revision ID: ac_0008_intake_ends
Revises: ac_0007_ledger_definitions
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0008_intake_ends"
down_revision = "ac_0007_ledger_definitions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    company = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    waiting = sa.text(
        "SELECT count(*) FROM mod_accounting.posting_intake_rows "
        "WHERE tenant_id = :t AND state IN ('received', 'waiting')"
    )
    left = 0
    # Row security hides every row unless a company is named.
    for (tenant,) in bind.execute(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(company, {"t": str(tenant)})
        left += int(bind.scalar(waiting, {"t": tenant}) or 0)
    bind.execute(company, {"t": ""})
    if left:
        raise RuntimeError(
            f"{left} rows of the posting intake still wait. Let them be booked "
            "or refused with the release before this one, then upgrade."
        )


def downgrade() -> None:
    pass

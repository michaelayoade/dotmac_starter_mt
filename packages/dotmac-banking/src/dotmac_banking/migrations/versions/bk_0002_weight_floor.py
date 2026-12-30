"""A match policy's weights are never negative.

``bk_0001`` asked only that the three total 100; the model also asks that none
is negative, and the service already refuses it. No row is changed. Where rows
break the rule they are named in a private file and the constraint stays
unvalidated: every new or changed row is still held to it.

Revision ID: bk_0002_weight_floor
Revises: bk_0001_banking
"""

from __future__ import annotations

import sys

from dotmac_kernel.migrations.upgrade_check import write_private
from sqlalchemy import text

from alembic import op

revision = "bk_0002_weight_floor"
down_revision = "bk_0001_banking"
branch_labels = None
depends_on = None

_NAME = "ck_match_policy_weights"
_TABLE = "mod_banking.match_policies"
_TOTAL = "amount_weight + date_weight + reference_weight = 100"
_RULE = (
    "amount_weight >= 0 AND date_weight >= 0 AND reference_weight >= 0 " f"AND {_TOTAL}"
)


def upgrade() -> None:
    bind = op.get_bind()
    # A login that row security filters would miss rows: fail instead.
    bind.execute(text("SET LOCAL row_security = off"))
    bad = bind.execute(
        text(
            "SELECT tenant_id, id, amount_weight, date_weight, reference_weight "  # noqa: S608 -- fixed names
            f"FROM {_TABLE} WHERE NOT ({_RULE}) ORDER BY tenant_id, id"
        )
    ).all()
    bind.execute(text("SET LOCAL row_security = on"))
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT {_NAME}")
    op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_NAME} CHECK ({_RULE}) NOT VALID")
    if not bad:
        op.execute(f"ALTER TABLE {_TABLE} VALIDATE CONSTRAINT {_NAME}")
        return
    listed = "\n".join(" ".join(str(value) for value in row) for row in bad)
    path = write_private(
        f"tenant id amount date reference\n{listed}", name="match-weights"
    )
    sys.stderr.write(
        f"{_NAME}: {len(bad)} match policy row(s) have a negative weight and were "
        f"not changed; correct them. They are listed in {path}\n"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT {_NAME}")
    op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_NAME} CHECK ({_TOTAL})")

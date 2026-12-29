"""ur_0008_top_up_lapsed: the database takes "lapsed" for bought data (D-1914).

Only widens the check; no row is rewritten. Downgrade is refused by the check
itself while a lapsed row exists, and nothing is changed then.

Revision ID: ur_0008_top_up_lapsed
Revises: ur_0007_set_aside
"""

from __future__ import annotations

from alembic import op

revision = "ur_0008_top_up_lapsed"
down_revision = "ur_0007_set_aside"
branch_labels = None
depends_on = None

_S = "mod_usage_rate"
_T = "usage_top_ups"
_NAME = "ck_usage_top_ups_state"


def _states(said: str) -> None:
    op.drop_constraint(_NAME, _T, schema=_S, type_="check")
    op.create_check_constraint(_NAME, _T, f"state IN ({said})", schema=_S)


def upgrade() -> None:
    _states("'ordered', 'usable', 'lapsed'")


def downgrade() -> None:
    _states("'ordered', 'usable'")

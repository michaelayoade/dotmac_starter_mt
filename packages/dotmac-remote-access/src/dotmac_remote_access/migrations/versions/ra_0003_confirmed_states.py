"""A grant says what the device confirmed: opening, open, not confirmed closed,
closed, or ended by hand without that. What was recorded before was never confirmed, so it says so.

Revision ID: ra_0003_confirmed_states
Revises: ra_0002_bounded_words
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa

from alembic import op

revision = "ra_0003_confirmed_states"
down_revision = "ra_0002_bounded_words"
branch_labels = None
depends_on = None
_SCHEMA = "mod_remoteaccess"
_TABLE = "remote_access_grants"
_CHECK = "ck_remote_access_grants_status"
_TIMES = ("confirmed_at", "closed_at", "told_at")


@contextmanager
def _without_the_rule() -> Iterator[None]:
    # the organisation rule is off for this one step, by the table's owner
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} NO FORCE ROW LEVEL SECURITY")
    yield
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY")


def _rewrite(cases: str) -> None:
    with _without_the_rule():
        op.execute(f"UPDATE {_SCHEMA}.{_TABLE} SET status = CASE status {cases} END")


def upgrade() -> None:
    for name in _TIMES:
        op.add_column(
            _TABLE,
            sa.Column(name, sa.DateTime(timezone=True), nullable=True),
            schema=_SCHEMA,
        )
    # what had already ended is shut again, without a message for each old one
    with _without_the_rule():
        op.execute(
            f"UPDATE {_SCHEMA}.{_TABLE} SET told_at = now() WHERE status <> 'active'"
        )
    _rewrite("WHEN 'active' THEN 'opening' ELSE 'not_confirmed_closed'")
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        "status IN ('opening', 'open', 'not_confirmed_closed', 'closed', "
        "'ended_by_hand')",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    _rewrite("WHEN 'opening' THEN 'active' WHEN 'open' THEN 'active' ELSE 'revoked'")
    for name in _TIMES:
        op.drop_column(_TABLE, name, schema=_SCHEMA)

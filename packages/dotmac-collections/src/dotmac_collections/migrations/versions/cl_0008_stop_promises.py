"""Which invoices a stop was made for, and two more reasons a person looks.

Revision ID: cl_0008_stop_promises
Revises: cl_0007_warning_counts

One added column, empty for cases already open: a stop that stands then rests
only on warnings that reached the customer.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "cl_0008_stop_promises"
down_revision = "cl_0007_warning_counts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_coll"
_TABLE = "chasing_cases"
_CHECK = "ck_chasing_cases_needs_person"
_OLD = "'no_days_of_grace', 'never_by_itself', 'not_reached'"


def _reasons(said: str) -> None:
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _CHECK, _TABLE, f"needs_person IN ({said})", schema=_SCHEMA
    )


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("collections"):
        return
    op.add_column(
        _TABLE,
        sa.Column(
            "stopped_for", sa.JSON(), nullable=False, server_default=sa.text("'[]'")
        ),
        schema=_SCHEMA,
    )
    _reasons(f"{_OLD}, 'slip_waits', 'money_on_account'")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("collections"):
        return
    # the old check knows neither reason; the next run says what it can
    op.execute(
        f"UPDATE {_SCHEMA}.{_TABLE} SET needs_person = NULL "  # noqa: S608
        "WHERE needs_person IN ('slip_waits', 'money_on_account')"
    )
    _reasons(_OLD)
    op.drop_column(_TABLE, "stopped_for", schema=_SCHEMA)

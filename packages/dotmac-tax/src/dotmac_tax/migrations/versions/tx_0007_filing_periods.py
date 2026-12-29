"""How often a return is due and the days to pay.

Revision ID: tx_0007_filing_periods
Revises: tx_0007_category_codes
Create Date: 2026-12-26

New columns, and each box of a layout gets its own place in the order (the
upgrade stops where two share one). A return layout makes no periods until it
says how often, the days to pay and from when. No row is changed.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0007_filing_periods"
down_revision = "tx_0007_category_codes"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"
_LAYOUT = "statutory_report_definitions"


def _columns() -> tuple[tuple[str, sa.Column[object]], ...]:
    return (
        (_LAYOUT, sa.Column("filing_every", sa.String(10), nullable=True)),
        (_LAYOUT, sa.Column("due_after_days", sa.Integer(), nullable=True)),
        (
            _LAYOUT,
            sa.Column(
                "taxpayer_ref", sa.String(240), nullable=False, server_default=""
            ),
        ),
        (_LAYOUT, sa.Column("periods_from", sa.Date(), nullable=True)),
    )


def upgrade() -> None:
    bind = op.get_bind()
    previous = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))
    for table, column in _columns():
        op.add_column(table, column, schema=_SCHEMA)
    op.create_unique_constraint(
        "uq_statutory_report_boxes_line",
        "statutory_report_boxes",
        ["tenant_id", "definition_id", "sequence"],
        schema=_SCHEMA,
    )
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous},
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM mod_tax.statutory_report_definitions "
            "WHERE periods_from IS NOT NULL)"
        )
    ):
        raise RuntimeError("cannot downgrade tx_0007: its records exist")
    op.drop_constraint(
        "uq_statutory_report_boxes_line",
        "statutory_report_boxes",
        schema=_SCHEMA,
    )
    for table, column in reversed(_columns()):
        op.drop_column(table, column.name, schema=_SCHEMA)

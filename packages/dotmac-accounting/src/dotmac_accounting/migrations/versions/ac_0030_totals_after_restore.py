"""What a daily total after a restore of its sender is judged by (D-1806).

Revision ID: ac_0030_totals_restore
Revises: ac_0029_total_amounts
Create Date: 2026-12-28

Receipts and control figures keep the sending application and its restore mark;
a number is unique within a mark. Rows that are here keep an empty mark. No
value is rewritten.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0030_totals_restore"
down_revision = "ac_0029_total_amounts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_TOTALS = "received_totals"
_FIGURES = "control_figures"
#: What the application may change on a receipt, beside what it could before.
_MAY_CHANGE = (
    "application, mark, told_id, total_id, held, booked_number, replaced_by, "
    "settled_how, listed"
)


def _text(name: str, length: int, *, empty: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.String(length),
        nullable=not empty,
        server_default="" if empty else None,
    )


def upgrade() -> None:
    for column in (_text("application", 120), _text("mark", 64, empty=True)):
        op.add_column(_FIGURES, column, schema=_SCHEMA)
    for column in (
        _text("application", 120),
        _text("mark", 64, empty=True),
        _text("told_id", 64),
        _text("module", 120),
        _text("rate", 40, empty=True),
        sa.Column("amount", sa.Numeric(20, 6), nullable=True),
        sa.Column("message", sa.JSON(), nullable=True),
        _text("held", 500, empty=True),
        sa.Column("booked_number", sa.Integer(), nullable=True),
        sa.Column("replaced_by", sa.Uuid(), nullable=True),
        _text("settled_how", 120, empty=True),
        _text("listed", 64),
    ):
        op.add_column(_TOTALS, column, schema=_SCHEMA)
    for name, table, columns in (
        ("uq_control_figures_number", _FIGURES, ["tenant_id", "sender", "number"]),
        (
            "uq_received_totals_number",
            _TOTALS,
            ["tenant_id", "sender", "currency", "number"],
        ),
    ):
        op.drop_constraint(name, table, schema=_SCHEMA, type_="unique")
        op.create_unique_constraint(name, table, [*columns, "mark"], schema=_SCHEMA)
    op.execute(f"GRANT UPDATE ({_MAY_CHANGE}) ON {_SCHEMA}.{_TOTALS} TO app_user")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE ({_MAY_CHANGE}) ON {_SCHEMA}.{_TOTALS} FROM app_user")
    for name, table, columns in (
        ("uq_control_figures_number", _FIGURES, ["tenant_id", "sender", "number"]),
        (
            "uq_received_totals_number",
            _TOTALS,
            ["tenant_id", "sender", "currency", "number"],
        ),
    ):
        # fails where a number was used again: nothing is deleted to fit
        op.drop_constraint(name, table, schema=_SCHEMA, type_="unique")
        op.create_unique_constraint(name, table, columns, schema=_SCHEMA)
    for name in (
        "application",
        "mark",
        "told_id",
        "module",
        "rate",
        "amount",
        "message",
        "held",
        "booked_number",
        "replaced_by",
        "settled_how",
        "listed",
    ):
        op.drop_column(_TOTALS, name, schema=_SCHEMA)
    for name in ("application", "mark"):
        op.drop_column(_FIGURES, name, schema=_SCHEMA)

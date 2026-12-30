"""Tax charged to us taken back, and boxes by side or worked out from others.

Revision ID: tx_0012_charged_boxes
Revises: tx_0011_fiscal_positions
Create Date: 2026-12-27

A register entry may take back another, whole or in part. A box of a return may count one
side of its tax only, or be worked out from the boxes above it. Every new column
starts empty: no row and no figure changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0012_charged_boxes"
down_revision = "tx_0011_fiscal_positions"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"
_SETS = "tax_determination_sets"
_BOXES = "statutory_report_boxes"


def upgrade() -> None:
    op.add_column(
        _SETS, sa.Column("takes_back_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.create_foreign_key(
        "fk_tax_determination_sets_takes_back",
        _SETS,
        _SETS,
        ["tenant_id", "takes_back_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    # not unique: a sale is taken back part by part
    op.create_index(
        "ix_tax_determination_sets_takes_back",
        _SETS,
        ["tenant_id", "takes_back_id"],
        schema=_SCHEMA,
    )
    for column in (
        sa.Column("side", sa.String(10), nullable=True),
        sa.Column("adds", sa.String(200), nullable=True),
        sa.Column("takes_off", sa.String(200), nullable=True),
    ):
        op.add_column(_BOXES, column, schema=_SCHEMA)
    op.alter_column(_BOXES, "tax_code_id", nullable=True, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_statutory_report_boxes_kind",
        _BOXES,
        "(side IS NULL OR side IN ('input','output')) AND "
        "((tax_code_id IS NOT NULL AND adds IS NULL AND takes_off IS NULL) OR "
        "(tax_code_id IS NULL AND side IS NULL "
        "AND (adds IS NOT NULL OR takes_off IS NOT NULL)))",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    # refuses where a worked box or a taking back exists: neither has a home
    op.drop_constraint("ck_statutory_report_boxes_kind", _BOXES, schema=_SCHEMA)
    op.alter_column(_BOXES, "tax_code_id", nullable=False, schema=_SCHEMA)
    for name in ("takes_off", "adds", "side"):
        op.drop_column(_BOXES, name, schema=_SCHEMA)
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM mod_tax.tax_determination_sets "
        "WHERE takes_back_id IS NOT NULL) THEN RAISE EXCEPTION "
        "'entries take others back'; END IF; END $$"
    )
    op.drop_index(
        "ix_tax_determination_sets_takes_back", table_name=_SETS, schema=_SCHEMA
    )
    op.drop_constraint("fk_tax_determination_sets_takes_back", _SETS, schema=_SCHEMA)
    op.drop_column(_SETS, "takes_back_id", schema=_SCHEMA)

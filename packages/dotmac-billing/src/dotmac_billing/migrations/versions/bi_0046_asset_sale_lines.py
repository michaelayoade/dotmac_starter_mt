"""A draft line may be a sold asset, and a posting keeps the account it named.

Revision ID: bi_0046_asset_sale_lines
Revises: bi_0045_payments_for_others
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0046_asset_sale_lines"
down_revision = "bi_0045_payments_for_others"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_LINES = "invoice_draft_lines"
_CHECK = f"ck_{_LINES}_what_for"
_POSTINGS = "posting_consequences"
_BEFORE = "'service', 'installation', 'equipment', 'other'"


def _allow(values: str) -> None:
    op.drop_constraint(_CHECK, _LINES, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _CHECK, _LINES, f"what_for IN ({values})", schema=_SCHEMA
    )


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    _allow(f"{_BEFORE}, 'asset_sale'")
    op.add_column(
        _POSTINGS,
        sa.Column("asset_sale_account_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    # refused by the constraint while a line says asset_sale
    _allow(_BEFORE)
    op.drop_column(_POSTINGS, "asset_sale_account_id", schema=_SCHEMA)

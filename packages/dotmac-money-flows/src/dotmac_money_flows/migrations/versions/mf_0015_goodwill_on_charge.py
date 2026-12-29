"""A prepaid charge paid by goodwill, wholly or in part, says so.

A discharged charge still names what paid it: money drawn, or goodwill used.

Revision ID: mf_0015_goodwill_on_charge
Revises: mf_0014_bank_part_order
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0015_goodwill_on_charge"
down_revision = "mf_0014_bank_part_order"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"
_TABLE = "funded_charge_instances"
_CHECK = "ck_funded_charge_instances_discharge_refs"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("goodwill_effect_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        "(state = 'discharged' AND obligation_id IS NOT NULL "
        "AND document_id IS NOT NULL "
        "AND (credit_draw_id IS NOT NULL OR goodwill_effect_id IS NOT NULL)) "
        "OR (state <> 'discharged' AND obligation_id IS NULL "
        "AND document_id IS NULL AND credit_draw_id IS NULL "
        "AND goodwill_effect_id IS NULL)",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    # fails, as it must, while a charge was paid by goodwill alone
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        "(state = 'discharged' AND obligation_id IS NOT NULL "
        "AND document_id IS NOT NULL AND credit_draw_id IS NOT NULL) "
        "OR (state <> 'discharged' AND obligation_id IS NULL "
        "AND document_id IS NULL AND credit_draw_id IS NULL)",
        schema=_SCHEMA,
    )
    op.drop_column(_TABLE, "goodwill_effect_id", schema=_SCHEMA)

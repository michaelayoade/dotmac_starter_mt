"""A customer's tax treatment can say a tax they keep back from what they pay,
in place of a fiscal position.

Revision ID: tx_0017_kept_back
Revises: tx_0016_written_at
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0017_kept_back"
down_revision = "tx_0016_written_at"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"
_TABLE = "customer_tax_treatments"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("keeps_back_code_id", sa.Uuid()), schema=_SCHEMA)
    op.alter_column(
        _TABLE, "position_id", existing_type=sa.Uuid(), nullable=True, schema=_SCHEMA
    )
    op.create_foreign_key(
        "fk_customer_tax_treatments_keeps_back",
        _TABLE,
        "tax_codes",
        ["tenant_id", "keeps_back_code_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_customer_tax_treatments_one",
        _TABLE,
        "(position_id IS NULL) <> (keeps_back_code_id IS NULL)",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    """Refused by the database while a row says a kept-back tax."""
    op.drop_constraint(
        "ck_customer_tax_treatments_one", _TABLE, schema=_SCHEMA, type_="check"
    )
    op.drop_constraint(
        "fk_customer_tax_treatments_keeps_back",
        _TABLE,
        schema=_SCHEMA,
        type_="foreignkey",
    )
    op.alter_column(
        _TABLE, "position_id", existing_type=sa.Uuid(), nullable=False, schema=_SCHEMA
    )
    op.drop_column(_TABLE, "keeps_back_code_id", schema=_SCHEMA)

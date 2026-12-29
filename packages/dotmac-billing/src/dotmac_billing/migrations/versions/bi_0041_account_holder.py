"""A billing account for someone who is no customer of this app keeps its own
name and address: never both a customer and a name.

Revision ID: bi_0041_account_holder
Revises: bi_0046_asset_sale_lines
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0041_account_holder"
down_revision = "bi_0046_asset_sale_lines"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_TABLE = "billing_accounts"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.add_column(_TABLE, sa.Column("holder_name", sa.String(255)), schema=_SCHEMA)
    op.add_column(_TABLE, sa.Column("holder_address", sa.String(500)), schema=_SCHEMA)
    # accounts with neither stay as they are and are listed
    op.create_check_constraint(
        "ck_billing_accounts_one_owner",
        _TABLE,
        "customer_id IS NULL OR holder_name IS NULL",
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_billing_accounts_holder_address",
        _TABLE,
        "holder_address IS NULL OR holder_name IS NOT NULL",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM {_SCHEMA}.{_TABLE} WHERE holder_name IS NOT NULL)
          THEN RAISE EXCEPTION 'cannot downgrade: accounts have their own name';
          END IF;
        END $$;
    """)
    for name in ("ck_billing_accounts_one_owner", "ck_billing_accounts_holder_address"):
        op.drop_constraint(name, _TABLE, schema=_SCHEMA)
    op.drop_column(_TABLE, "holder_address", schema=_SCHEMA)
    op.drop_column(_TABLE, "holder_name", schema=_SCHEMA)

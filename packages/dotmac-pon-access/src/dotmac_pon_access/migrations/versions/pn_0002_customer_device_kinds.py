"""Routers and radios at customers beside ONTs.

Revision ID: pn_0002_customer_device_kinds
Revises: pn_0001_pon_access
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0002_customer_device_kinds"
down_revision = "pn_0001_pon_access"
branch_labels = None
depends_on = None
_SCHEMA = "mod_pon"


def upgrade() -> None:
    op.add_column(
        "onts",
        sa.Column("device_kind", sa.String(16), nullable=False, server_default="ont"),
        schema=_SCHEMA,
    )
    for name, held in (
        ("pon_port_id", sa.Uuid()),
        ("registration_ref", sa.String(240)),
    ):
        op.alter_column("onts", name, existing_type=held, nullable=True, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_pon_onts_ont_has_port",
        "onts",
        "device_kind <> 'ont' OR "
        "(pon_port_id IS NOT NULL AND registration_ref IS NOT NULL)",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    # Refused by the database while a router or radio is recorded: nothing is lost.
    op.drop_constraint("ck_pon_onts_ont_has_port", "onts", schema=_SCHEMA)
    for name, held in (
        ("pon_port_id", sa.Uuid()),
        ("registration_ref", sa.String(240)),
    ):
        op.alter_column(
            "onts", name, existing_type=held, nullable=False, schema=_SCHEMA
        )
    op.drop_column("onts", "device_kind", schema=_SCHEMA)

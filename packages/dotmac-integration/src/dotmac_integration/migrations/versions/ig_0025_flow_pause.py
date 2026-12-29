"""An organisation's list can be paused, and says by when it must succeed.

Four columns on its polling checkpoints, ``job_key`` on its receipts and
``first_failed_at`` on its receipts and deliveries, which ``app_user`` may change. Going back is refused while a
list is paused.

Revision ID: ig_0025_flow_pause
Revises: ig_0023_record_links
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0025_flow_pause"
down_revision = "ig_0023_record_links"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_polling_checkpoints"
_COLUMNS = "paused_as, paused_code, paused_at, success_due_by"


_FAILING = ("tenant_inbox_receipts", "tenant_delivery_attempts")


def upgrade() -> None:
    for table in _FAILING:
        op.add_column(
            table,
            sa.Column("first_failed_at", sa.DateTime(timezone=True), nullable=True),
            schema=_SCHEMA,
        )
        op.execute(f"GRANT UPDATE (first_failed_at) ON {_SCHEMA}.{table} TO app_user;")
    op.add_column(
        "tenant_inbox_receipts",
        sa.Column("job_key", sa.String(160), nullable=True),
        schema=_SCHEMA,
    )
    op.execute(
        f"GRANT UPDATE (job_key) ON {_SCHEMA}.tenant_inbox_receipts TO app_user;"
    )
    for column in (
        sa.Column("paused_as", sa.String(16), nullable=True),
        sa.Column("paused_code", sa.String(40), nullable=True),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("success_due_by", sa.DateTime(timezone=True), nullable=True),
    ):
        op.add_column(_TABLE, column, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_tenant_checkpoints_paused",
        _TABLE,
        "(paused_as IS NULL AND paused_code IS NULL AND paused_at IS NULL) OR "
        "(paused_as IS NOT NULL AND paused_as IN ('stop', 'ask_person') "
        "AND paused_code IS NOT NULL AND paused_code IN ('handler_unavailable', "
        "'contract_violated', 'refused', 'access_refused', 'secrets_unavailable', "
        "'cursor_invalid', 'answer_unusable') AND paused_at IS NOT NULL)",
        schema=_SCHEMA,
    )
    op.execute(f"GRANT UPDATE ({_COLUMNS}) ON {_SCHEMA}.{_TABLE} TO app_user;")


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            ALTER TABLE mod_intg.tenant_polling_checkpoints
                NO FORCE ROW LEVEL SECURITY;
            IF EXISTS (
                SELECT 1 FROM mod_intg.tenant_polling_checkpoints
                WHERE paused_as IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'ig_0025 downgrade refuses while a list is paused';
            END IF;
            ALTER TABLE mod_intg.tenant_polling_checkpoints
                FORCE ROW LEVEL SECURITY;
        END $$;
        """
    )
    op.drop_constraint("ck_tenant_checkpoints_paused", _TABLE, schema=_SCHEMA)
    for column in _COLUMNS.split(", "):
        op.drop_column(_TABLE, column, schema=_SCHEMA)
    op.drop_column("tenant_inbox_receipts", "job_key", schema=_SCHEMA)
    for table in _FAILING:
        op.drop_column(table, "first_failed_at", schema=_SCHEMA)

"""What was set on a device stays when it leaves a customer's service.

Two nullable columns; only live rows are unique. Going back is refused while an
ended row exists: without its date it would read as live.

Revision ID: pn_0007_service_kept
Revises: pn_0006_service_ended
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0007_service_kept"
down_revision = "pn_0006_service_ended"
branch_labels = None
depends_on = None

_SCHEMA = "mod_pon"
_TABLE = "desired_services"
_ONE = "uq_pon_desired_service"
_KEY = ["tenant_id", "ont_id", "service_ref"]


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("ended_at", sa.DateTime(timezone=True)), schema=_SCHEMA
    )
    op.add_column(
        _TABLE, sa.Column("service_subject_ref", sa.String(200)), schema=_SCHEMA
    )
    op.drop_constraint(_ONE, _TABLE, schema=_SCHEMA, type_="unique")
    op.create_index(
        _ONE,
        _TABLE,
        _KEY,
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("ended_at IS NULL"),
    )


def downgrade() -> None:
    # with the policy forced, the check would see no row at all
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM {_SCHEMA}.{_TABLE} "  # noqa: S608
        "WHERE ended_at IS NOT NULL) THEN "
        "RAISE EXCEPTION 'ended services are kept: not going back'; "
        "END IF; END $$"
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY")
    op.drop_index(_ONE, table_name=_TABLE, schema=_SCHEMA)
    op.create_unique_constraint(_ONE, _TABLE, _KEY, schema=_SCHEMA)
    op.drop_column(_TABLE, "service_subject_ref", schema=_SCHEMA)
    op.drop_column(_TABLE, "ended_at", schema=_SCHEMA)

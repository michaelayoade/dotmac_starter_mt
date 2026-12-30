"""Notices: messages on screen, age limits, "send again", and a row for an
occurrence that reached nobody.

Revision ID: ts_0007_screen_messages
Revises: ts_0006_notices
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ts_0007_screen_messages"
down_revision = "ts_0006_notices"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tstudio"
_TABLE = "notice_messages"
_INDEXES = (
    ("ix_notice_messages_dispatch", ["tenant_id", "dispatch_id"]),
    ("ix_notice_messages_person", ["tenant_id", "party_id", "visible_at"]),
    ("ix_notice_messages_created", ["tenant_id", "created_at"]),
    ("ix_notice_messages_stops", ["tenant_id", "stops_on"]),
)


def _columns() -> tuple[sa.Column, ...]:
    moment = sa.DateTime(timezone=True)
    return (
        sa.Column("subject", sa.String(300), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("visible_at", moment, nullable=True),
        sa.Column("read_at", moment, nullable=True),
        sa.Column("not_after", moment, nullable=True),
        sa.Column(
            "needs_check", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("sent_again", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("recipient_ref", sa.String(200), nullable=True),
        sa.Column(
            "for_customer", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("stops_on", sa.Date(), nullable=True),
    )


def upgrade() -> None:
    op.add_column(
        "notice_rules",
        sa.Column("stale_after_hours", sa.Integer(), nullable=True),
        schema=_SCHEMA,
    )
    for column in _columns():
        op.add_column(_TABLE, column, schema=_SCHEMA)
    op.alter_column(_TABLE, "party_id", nullable=True, schema=_SCHEMA)
    for name, columns in _INDEXES:
        op.create_index(name, _TABLE, columns, schema=_SCHEMA)
    op.create_index(
        "uq_notice_messages_nobody",
        _TABLE,
        ["tenant_id", "notice_code", "dedupe_key"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("party_id IS NULL AND recipient_ref IS NULL"),
    )
    op.create_index(
        "uq_notice_messages_ref",
        _TABLE,
        ["tenant_id", "notice_code", "dedupe_key", "recipient_ref", "channel"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("recipient_ref IS NOT NULL"),
    )


def downgrade() -> None:
    held = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM mod_tstudio.notice_messages "
            "WHERE party_id IS NULL OR body IS NOT NULL LIMIT 1"
        )
    )
    if held.first() is not None:
        raise RuntimeError(
            "cannot downgrade: screen messages or unreached occurrences would be lost"
        )
    op.drop_index("uq_notice_messages_ref", table_name=_TABLE, schema=_SCHEMA)
    op.drop_index("uq_notice_messages_nobody", table_name=_TABLE, schema=_SCHEMA)
    for name, _ in _INDEXES:
        op.drop_index(name, table_name=_TABLE, schema=_SCHEMA)
    op.alter_column(_TABLE, "party_id", nullable=False, schema=_SCHEMA)
    for column in _columns():
        op.drop_column(_TABLE, column.name, schema=_SCHEMA)
    op.drop_column("notice_rules", "stale_after_hours", schema=_SCHEMA)

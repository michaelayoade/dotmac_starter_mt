"""A duty may make its own file, and send it by itself (off at start).

Revision ID: cr_0004_duty_file
Revises: cr_0003_weekly_and_sent
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "cr_0004_duty_file"
down_revision = "cr_0003_weekly_and_sent"
branch_labels = None
depends_on = None
_SCHEMA = "mod_compliance"
_TABLE = "reporting_obligations"
_SENT = f"{_SCHEMA}.sent_files"


def _sent_needs(looked: str) -> None:
    op.execute(f"ALTER TABLE {_SENT} DROP CONSTRAINT ck_sent_files_sent")
    op.execute(
        f"ALTER TABLE {_SENT} ADD CONSTRAINT ck_sent_files_sent "
        f"CHECK (status <> 'sent' OR ({looked} AND sent_by IS NOT NULL "
        "AND sent_on IS NOT NULL AND sent_how IS NOT NULL))"
    )


def _statuses(allowed: str) -> None:
    op.execute(f"ALTER TABLE {_SENT} DROP CONSTRAINT sent_files_status_check")
    op.execute(
        f"ALTER TABLE {_SENT} ADD CONSTRAINT sent_files_status_check "
        f"CHECK (status IN ({allowed}))"
    )


def upgrade() -> None:
    for column in (
        sa.Column("file_layout", sa.String(120)),
        sa.Column("file_data", sa.String(120)),
        sa.Column("file_by", sa.Uuid()),
        sa.Column("file_since", sa.Date()),
        sa.Column("send_to", sa.String(320)),
        sa.Column("file_days", sa.Integer()),
        sa.Column(
            "send_by_itself", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    ):
        op.add_column(_TABLE, column, schema=_SCHEMA)
    op.add_column(
        "sent_files",
        sa.Column("by_duty", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column("sent_files", sa.Column("dispatch_id", sa.Uuid()), schema=_SCHEMA)
    _statuses("'preparing', 'looked_at', 'on_its_way', 'sent'")
    # sent without a look only where the duty sent it, and says so
    _sent_needs("(looked_by IS NOT NULL OR by_duty)")


def downgrade() -> None:
    # refused while a file the duty sent is kept
    _sent_needs("looked_by IS NOT NULL")
    _statuses("'preparing', 'looked_at', 'sent'")
    op.drop_column("sent_files", "dispatch_id", schema=_SCHEMA)
    op.drop_column("sent_files", "by_duty", schema=_SCHEMA)
    for name in (
        "send_by_itself",
        "file_days",
        "send_to",
        "file_since",
        "file_by",
        "file_data",
        "file_layout",
    ):
        op.drop_column(_TABLE, name, schema=_SCHEMA)

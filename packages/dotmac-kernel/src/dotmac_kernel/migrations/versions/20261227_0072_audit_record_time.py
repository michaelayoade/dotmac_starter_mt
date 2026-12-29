"""An index to read one kind of record's history since a moment.

The past state of a record is read back from the audit by company, kind and
time; only the company, the moment and the actor had an index. Writes to the
audit wait while the index is made. Nothing is copied or filled in.

Revision ID: 0072_audit_record_time
Revises: 0071_push_addresses
"""

from __future__ import annotations

from alembic import op

revision = "0072_audit_record_time"
down_revision = "0071_push_addresses"
branch_labels = None
depends_on = None

_INDEX = "ix_audit_events_record_time"


def upgrade() -> None:
    op.create_index(_INDEX, "audit_events", ["tenant_id", "entity_type", "occurred_at"])


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="audit_events")

"""Report a stored ``audit.retention_days``: the setting no longer exists.

Nothing ever deleted an audit event by age, so the setting was removed. Anyone
who had set it believed otherwise, and is told here: one line for each stored
value. The rows are left as they are; nothing reads them.

Revision ID: a005_report_audit_retention
Revises: a004_backfill_capability_grants
Create Date: 2026-12-23
"""

from __future__ import annotations

import logging

import sqlalchemy as sa

from alembic import op

revision = "a005_report_audit_retention"
down_revision = "a004_backfill_capability_grants"
branch_labels = None
# The table is the kernel lineage's, with the scope columns it has since gained.
depends_on = ("0021_setting_scope_alignment",)

_log = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT row_security_active('domain_settings')")):
        _log.warning(
            "audit.retention_days was removed. This migration role cannot see "
            "every organisation's settings: check domain_settings for "
            "domain 'audit', key 'retention_days'."
        )
    rows = bind.execute(
        sa.text(
            "SELECT tenant_id, scope_id, value_text, value_json "
            "FROM domain_settings "
            "WHERE domain = 'audit' AND key = 'retention_days' "
            "ORDER BY tenant_id NULLS FIRST, scope_id"
        )
    ).all()
    for tenant_id, scope_id, text, stored in rows:
        # Only numbers and UUIDs: the log hides every other value.
        value = text if text is not None else stored
        _log.warning(
            "audit.retention_days was removed and never deleted anything; "
            "a value had been set. organisation %s (None: the platform default), "
            "scope %s, days %s",
            tenant_id,
            scope_id,
            int(value) if str(value).isdigit() else None,
        )


def downgrade() -> None:
    """Nothing was changed."""

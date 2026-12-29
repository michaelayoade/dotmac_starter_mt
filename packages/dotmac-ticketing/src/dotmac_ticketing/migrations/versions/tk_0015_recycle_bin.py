"""tk_0015: tickets can be deleted and restored.

The ticket is marked; its child tables follow it by row policy.

Revision ID: tk_0015_recycle_bin
Revises: tk_0014_priority_team_source
"""

from __future__ import annotations

from dotmac_kernel.migrations.recycle_bin import (
    add_deletion_marks,
    add_follow_policy,
    remove_deletion_marks,
    remove_follow_policy,
)
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0015_recycle_bin"
down_revision = "tk_0014_priority_team_source"
branch_labels = None
depends_on = None

MODULE_CODE = "ticketing"
_SCHEMA = "mod_tkt"
_CHILDREN = (
    ("ticket_comments", "ticket_id"),
    ("ticket_changes", "ticket_id"),
    ("ticket_people", "ticket_id"),
    ("ticket_links", "ticket_id"),
    ("ticket_relations", "ticket_id"),
    ("ticket_relations", "other_id"),
    ("ticket_mentions", "ticket_id"),
    ("ticket_confirmations", "ticket_id"),
)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    add_deletion_marks("tickets", schema=_SCHEMA)
    for table, column in _CHILDREN:
        add_follow_policy(table, schema=_SCHEMA, column=column, parent="tickets")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    # Dropping the marks would show every deleted ticket again.
    op.execute(
        """
        DO $guard$
        BEGIN
            IF EXISTS (SELECT 1 FROM mod_tkt.tickets WHERE deleted_at IS NOT NULL) THEN
                RAISE EXCEPTION 'refusing to downgrade: deleted tickets exist'
                    USING ERRCODE = 'feature_not_supported';
            END IF;
        END
        $guard$;
        """
    )
    for table, column in _CHILDREN:
        remove_follow_policy(table, schema=_SCHEMA, column=column)
    remove_deletion_marks("tickets", schema=_SCHEMA)

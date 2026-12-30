"""Since when a ticket waits for an answer, so a rule can count the days.

Revision ID: tk_0022_unanswered_since
Revises: tk_0021_requester_priority
"""

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0022_unanswered_since"
down_revision = "tk_0021_requester_priority"
branch_labels = None
depends_on = None

_TABLES = ("tickets", "ticket_comments")


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    op.add_column(
        "tickets",
        sa.Column("unanswered_since", sa.DateTime(timezone=True), nullable=True),
        schema="mod_tkt",
    )
    # every company's rows: forced row security would hide them from the owner
    for table in _TABLES:
        op.execute(f"ALTER TABLE mod_tkt.{table} NO FORCE ROW LEVEL SECURITY")
    # never answered by staff: the opening
    op.execute(
        """
        UPDATE mod_tkt.tickets AS t
        SET unanswered_since = coalesce(t.opened_at, t.created_at)
        WHERE NOT EXISTS (
            SELECT 1 FROM mod_tkt.ticket_comments AS c
            WHERE c.tenant_id = t.tenant_id AND c.ticket_id = t.id
              AND NOT c.is_internal AND c.deleted_at IS NULL
              AND c.author_kind NOT IN
                  ('customer', 'employee', 'system', 'rule', 'import')
        )
        """
    )
    # answered once: the first message of the requester after the last answer
    op.execute(
        """
        WITH answered AS (
            SELECT tenant_id, ticket_id, max(created_at) AS at
            FROM mod_tkt.ticket_comments
            WHERE NOT is_internal AND deleted_at IS NULL
              AND author_kind NOT IN
                  ('customer', 'employee', 'system', 'rule', 'import')
            GROUP BY tenant_id, ticket_id
        ), waiting AS (
            SELECT c.tenant_id, c.ticket_id, min(c.created_at) AS at
            FROM mod_tkt.ticket_comments AS c
            JOIN answered AS a
              ON a.tenant_id = c.tenant_id AND a.ticket_id = c.ticket_id
            WHERE NOT c.is_internal AND c.deleted_at IS NULL
              AND c.author_kind IN ('customer', 'employee')
              AND c.created_at > a.at
            GROUP BY c.tenant_id, c.ticket_id
        )
        UPDATE mod_tkt.tickets AS t SET unanswered_since = w.at
        FROM waiting AS w
        WHERE w.tenant_id = t.tenant_id AND w.ticket_id = t.id
        """
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE mod_tkt.{table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    op.drop_column("tickets", "unanswered_since", schema="mod_tkt")

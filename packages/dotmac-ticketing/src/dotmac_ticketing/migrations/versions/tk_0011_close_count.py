"""The ticket's own close count: the round, with or without a clock.

ADDS ONLY. `tickets.close_count` (0 by default, so rows written by ERP v2's
importer keep loading). Tenant plane only.

Revision ID: tk_0011_close_count
Revises: tk_0010_confirmations
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0011_close_count"
down_revision = "tk_0010_confirmations"
branch_labels = None
depends_on = None

MODULE_CODE = "ticketing"
COMMON_REQUIRES = ("module_database_roles.v1",)
TENANT_REQUIRES = ("tenant_scope_catalog.v1",)
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    if ModulePlane.TENANT not in planes:
        return
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    op.add_column(
        "tickets",
        sa.Column(
            "close_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        schema="mod_tkt",
    )
    # Rows that already exist: the recorded finishes (a status line into resolved
    # or closed from a working or waiting status), at least 1 for a ticket that is
    # finished now. Without this, the first finish after a reopen would be round 1
    # again. The migration role bypasses row security.
    op.execute(
        """
        UPDATE mod_tkt.tickets t
        SET close_count = c.n
        FROM (
            SELECT tenant_id, ticket_id, count(*) AS n
            FROM mod_tkt.ticket_changes
            WHERE field = 'status' AND kind = 'change'
              AND new_value IN ('resolved', 'closed')
              AND COALESCE(old_value, '') NOT IN ('resolved', 'closed')
            GROUP BY tenant_id, ticket_id
        ) c
        WHERE t.tenant_id = c.tenant_id AND t.id = c.ticket_id;
        """
    )
    op.execute(
        "UPDATE mod_tkt.tickets SET close_count = 1 "
        "WHERE status IN ('resolved', 'closed') AND close_count = 0;"
    )


def downgrade() -> None:
    # Refuse while the data this revision made still exists: going down would
    # delete it. Empty it on purpose first.
    op.execute(
        """
        DO $guard$
        BEGIN
        IF EXISTS (SELECT 1 FROM mod_tkt.tickets WHERE close_count > 0) THEN
            RAISE EXCEPTION 'refusing to downgrade: close counts exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        END
        $guard$;
        """
    )
    op.execute(
        "ALTER TABLE IF EXISTS mod_tkt.tickets DROP COLUMN IF EXISTS close_count;"
    )

"""Where a ticket's priority and team came from.

ADDS ONLY. `tickets.priority_source` and `tickets.team_source` (`chosen` by
default, so rows written by ERP v2's importer and every existing row count as
chosen, and a category change never replaces them), and `tickets.assignee_source`
(`person` by default, or `rule`: a rule never replaces a person's assignee). It
also adds `ticket_settings.disabled_statuses` (a JSON list, empty by default) and
`ticket_settings.default_channel` (none by default): today's behaviour. Tenant
plane only.

Revision ID: tk_0014_priority_team_source
Revises: tk_0013_settled_never_deleted
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "tk_0014_priority_team_source"
down_revision = "tk_0013_settled_never_deleted"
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
    for name in ("priority_source", "team_source"):
        op.add_column(
            "tickets",
            sa.Column(name, sa.String(10), nullable=False, server_default="chosen"),
            schema="mod_tkt",
        )
    op.add_column(
        "tickets",
        sa.Column(
            "assignee_source", sa.String(10), nullable=False, server_default="person"
        ),
        schema="mod_tkt",
    )
    op.add_column(
        "ticket_settings",
        sa.Column(
            "disabled_statuses",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        schema="mod_tkt",
    )
    op.add_column(
        "ticket_settings",
        sa.Column("default_channel", sa.String(16), nullable=True),
        schema="mod_tkt",
    )
    op.create_check_constraint(
        "ck_tickets_assignee_source",
        "tickets",
        "assignee_source IN ('person', 'rule')",
        schema="mod_tkt",
    )
    op.create_check_constraint(
        "ck_tickets_priority_source",
        "tickets",
        "priority_source IN ('chosen', 'category', 'default')",
        schema="mod_tkt",
    )
    op.create_check_constraint(
        "ck_tickets_team_source",
        "tickets",
        "team_source IN ('chosen', 'category', 'rule')",
        schema="mod_tkt",
    )


def downgrade() -> None:
    op.execute(
        """
        DO $guard$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM mod_tkt.tickets
                WHERE priority_source <> 'chosen' OR team_source <> 'chosen'
                    OR assignee_source <> 'person'
            ) THEN
                RAISE EXCEPTION 'refusing to downgrade: priority or team sources exist'
                    USING ERRCODE = 'feature_not_supported';
            END IF;
            IF EXISTS (
                SELECT 1 FROM mod_tkt.ticket_settings
                WHERE disabled_statuses <> '[]'::jsonb OR default_channel IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'refusing to downgrade: status or channel settings exist'
                    USING ERRCODE = 'feature_not_supported';
            END IF;
        END
        $guard$;
        """
    )
    for name in (
        "ck_tickets_priority_source",
        "ck_tickets_team_source",
        "ck_tickets_assignee_source",
    ):
        op.execute(
            f"ALTER TABLE IF EXISTS mod_tkt.tickets DROP CONSTRAINT IF EXISTS {name};"
        )
    for name in ("disabled_statuses", "default_channel"):
        op.execute(
            "ALTER TABLE IF EXISTS mod_tkt.ticket_settings "
            f"DROP COLUMN IF EXISTS {name};"
        )
    for name in ("priority_source", "team_source", "assignee_source"):
        op.execute(
            f"ALTER TABLE IF EXISTS mod_tkt.tickets DROP COLUMN IF EXISTS {name};"
        )

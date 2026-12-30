"""A category's hours from a day, and which statuses stop its clock.

Revision ID: tk_0027_category_hours
Revises: tk_0026_facts
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0027_category_hours"
down_revision = "tk_0026_facts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tkt"
_TABLE = "ticket_category_hours"
_WHERE = f"{_SCHEMA}.{_TABLE}"
_STOPS = (("stops_waiting", True), ("stops_on_hold", False), ("stops_pending", False))


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    require_prerequisites(op.get_bind(), ("tenant_scope_catalog.v1",))
    for name, on in _STOPS:
        op.add_column(
            "ticket_categories",
            sa.Column(
                name,
                sa.Boolean(),
                nullable=False,
                server_default=sa.true() if on else sa.false(),
            ),
            schema=_SCHEMA,
        )
    for name, on in _STOPS:  # the same for a ticket with no category
        op.add_column(
            "ticket_settings",
            sa.Column(
                name,
                sa.Boolean(),
                nullable=False,
                server_default=sa.true() if on else sa.false(),
            ),
            schema=_SCHEMA,
        )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("priority", sa.String(24), nullable=True),
        sa.Column("response_hours", sa.Integer(), nullable=True),
        sa.Column("resolution_hours", sa.Integer(), nullable=True),
        sa.Column("set_by", sa.Uuid(), nullable=True),
        sa.Column("set_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("told_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_ticket_category_hours_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [
                f"{_SCHEMA}.ticket_categories.tenant_id",
                f"{_SCHEMA}.ticket_categories.id",
            ],
            ondelete="CASCADE",
            name="fk_ticket_category_hours_category",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_category_hours_of",
        _TABLE,
        ["tenant_id", "category_id", "from_day"],
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY ticket_category_hours_tenant_isolation ON {_WHERE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT ON {_WHERE} TO app_user")
    # the rows are history: only that the clocks were told is ever written
    op.execute(f"GRANT UPDATE (told_at) ON {_WHERE} TO app_user")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    op.drop_table(_TABLE, schema=_SCHEMA)
    for name, _ in reversed(_STOPS):
        op.drop_column("ticket_settings", name, schema=_SCHEMA)
        op.drop_column("ticket_categories", name, schema=_SCHEMA)

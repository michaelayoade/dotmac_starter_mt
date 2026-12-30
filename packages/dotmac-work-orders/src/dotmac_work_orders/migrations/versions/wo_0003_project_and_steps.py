"""A visit's project, task and ticket, its skills, and the phone's moments.

Additive.

Revision ID: wo_0003_project_and_steps
Revises: wo_0002_visits
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "wo_0003_project_and_steps"
down_revision = "wo_0002_visits"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workorders"


def _columns() -> tuple[sa.Column[Any], ...]:
    return (
        sa.Column("project_id", sa.Uuid()),
        sa.Column("project_name", sa.String(200)),
        sa.Column("task_id", sa.Uuid()),
        sa.Column("task_title", sa.String(200)),
        sa.Column("skills", sa.String(255)),
        sa.Column("order_line_id", sa.Uuid()),
        sa.Column("sold_line_id", sa.Uuid()),
        sa.Column("ticket_id", sa.Uuid()),
        sa.Column("ticket_title", sa.String(200)),
        sa.Column("service_id", sa.Uuid()),
        sa.Column("service_title", sa.String(200)),
        sa.Column("change_request_id", sa.Uuid()),
        sa.Column("moving", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("old_device", sa.String(16)),
        sa.Column("order_id", sa.Uuid()),
        sa.Column("order_cancelled_at", sa.DateTime(timezone=True)),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("en_route_at", sa.DateTime(timezone=True)),
        sa.Column("arrived_at", sa.DateTime(timezone=True)),
    )


def upgrade() -> None:
    for column in _columns():
        op.add_column("work_orders", column, schema=_SCHEMA)
    for name in ("project", "task", "ticket", "sold_line", "service", "change_request"):
        op.create_index(
            f"ix_work_orders_tenant_{name}",
            "work_orders",
            ["tenant_id", f"{name}_id"],
            schema=_SCHEMA,
        )
    op.create_unique_constraint(
        "uq_work_orders_tenant_order_line",
        "work_orders",
        ["tenant_id", "order_line_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_work_orders_tenant_order_line", "work_orders", schema=_SCHEMA
    )
    for name in ("project", "task", "ticket", "sold_line", "service", "change_request"):
        op.drop_index(
            f"ix_work_orders_tenant_{name}", table_name="work_orders", schema=_SCHEMA
        )
    for column in reversed(_columns()):
        op.drop_column("work_orders", column.name, schema=_SCHEMA)

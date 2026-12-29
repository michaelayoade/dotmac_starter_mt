"""Planned day, installer, outcome, material and earning of a visit. Additive.

Revision ID: wo_0002_visits
Revises: wo_0001_work_orders
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites

from alembic import op

revision = "wo_0002_visits"
down_revision = "wo_0001_work_orders"
branch_labels = None
depends_on = None

REQUIRES: tuple[str, ...] = ("party_person_catalog.v1",)

_SCHEMA = "mod_workorders"


def _columns() -> tuple[sa.Column[Any], ...]:
    return (
        sa.Column("customer_id", sa.Uuid()),
        sa.Column("installer_id", sa.Uuid()),
        sa.Column("contact_name", sa.String(200)),
        sa.Column("contact_phone", sa.String(40)),
        sa.Column("questionnaire", sa.String(80)),
        sa.Column("outcome_reason", sa.Text()),
        sa.Column("service_ref", sa.String(80)),
        sa.Column("warehouse_id", sa.String(36)),
        sa.Column("material_booked_at", sa.DateTime(timezone=True)),
        sa.Column("earning_amount", sa.Numeric(18, 2)),
        sa.Column("earning_currency", sa.String(3)),
        sa.Column("earning_approved_at", sa.DateTime(timezone=True)),
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for column in _columns():
        op.add_column("work_orders", column, schema=_SCHEMA)
    op.create_foreign_key(
        "fk_work_orders_customer",
        "work_orders",
        "parties",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
    )
    op.create_foreign_key(
        "fk_work_orders_installer",
        "work_orders",
        "parties",
        ["tenant_id", "installer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
    )
    op.execute(
        """
        CREATE TABLE mod_workorders.visit_materials (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            work_order_id uuid NOT NULL,
            line integer NOT NULL,
            item_id varchar(36) NOT NULL,
            quantity numeric(18, 6) NOT NULL CHECK (quantity > 0),
            lot_code varchar(100),
            serial_numbers text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_visit_materials_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_visit_materials_line
                UNIQUE (tenant_id, work_order_id, line),
            CONSTRAINT fk_visit_materials_work_order
                FOREIGN KEY (tenant_id, work_order_id)
                REFERENCES mod_workorders.work_orders (tenant_id, id)
                ON DELETE CASCADE
        );
        ALTER TABLE mod_workorders.visit_materials ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_workorders.visit_materials FORCE ROW LEVEL SECURITY;
        CREATE POLICY visit_materials_isolation ON mod_workorders.visit_materials
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE ON mod_workorders.visit_materials
            TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("visit_materials", schema=_SCHEMA)
    op.drop_constraint("fk_work_orders_installer", "work_orders", schema=_SCHEMA)
    op.drop_constraint("fk_work_orders_customer", "work_orders", schema=_SCHEMA)
    for column in reversed(_columns()):
        op.drop_column("work_orders", column.name, schema=_SCHEMA)

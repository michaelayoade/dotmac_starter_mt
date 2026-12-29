"""A ticket's customer, and the database's check on new statuses.

The customer is filled where the requester is a customer and left empty
elsewhere. The status check looks at new and changed rows only; old values
outside the list stay as they are and are counted here.

Revision ID: tk_0018_customer_and_status
Revises: tk_0017_tenant_settings
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.choice_checks import check_new_rows, drop_check
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "tk_0018_customer_and_status"
down_revision = "tk_0017_tenant_settings"
branch_labels = None

MODULE_CODE = "ticketing"
_SCHEMA = "mod_tkt"
TENANT_REQUIRES = ("customer_catalog.v1",)
REQUIRES = TENANT_REQUIRES
_STATUSES = (
    "new",
    "open",
    "pending",
    "waiting_on_customer",
    "on_hold",
    "resolved",
    "closed",
    "cancelled",
    "merged",
)

depends_on = resolve_depends_on(
    TENANT_REQUIRES if ModulePlane.TENANT in selected_module_planes(MODULE_CODE) else ()
)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    op.add_column(
        "tickets", sa.Column("customer_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    # The migration role bypasses row security. A requester id that names no
    # customer stays empty.
    op.execute(
        """
        UPDATE mod_tkt.tickets t SET customer_id = c.id
          FROM mod_customers.customer_accounts c
         WHERE t.requester_kind = 'customer'
           AND c.tenant_id = t.tenant_id AND c.id = t.requested_by_id;
        """
    )
    op.create_foreign_key(
        "fk_tickets_customer",
        "tickets",
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
    )
    op.create_index(
        "ix_tickets_tenant_customer",
        "tickets",
        ["tenant_id", "customer_id"],
        schema=_SCHEMA,
    )
    check_new_rows(
        op.get_bind(),
        schema=_SCHEMA,
        table="tickets",
        column="status",
        values=_STATUSES,
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    drop_check(op.get_bind(), schema=_SCHEMA, table="tickets", column="status")
    op.drop_index("ix_tickets_tenant_customer", "tickets", schema=_SCHEMA)
    op.drop_constraint("fk_tickets_customer", "tickets", schema=_SCHEMA)
    op.drop_column("tickets", "customer_id", schema=_SCHEMA)

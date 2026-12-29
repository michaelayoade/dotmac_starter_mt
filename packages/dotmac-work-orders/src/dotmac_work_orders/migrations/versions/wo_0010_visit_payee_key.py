"""The company paid for a visit is a party: the key its link declares.

Revision ID: wo_0010_visit_payee_key
Revises: wo_0009_visit_payee
"""

from __future__ import annotations

from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "wo_0010_visit_payee_key"
down_revision = "wo_0009_visit_payee"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "party_person_catalog.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_workorders"


def upgrade() -> None:
    op.create_foreign_key(
        "fk_work_orders_earning_payee",
        "work_orders",
        "parties",
        ["tenant_id", "earning_payee_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_work_orders_tenant_earning_payee",
        "work_orders",
        ["tenant_id", "earning_payee_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_work_orders_tenant_earning_payee", "work_orders", schema=_SCHEMA
    )
    op.drop_constraint(
        "fk_work_orders_earning_payee",
        "work_orders",
        schema=_SCHEMA,
        type_="foreignkey",
    )

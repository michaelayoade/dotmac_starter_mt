"""The subscription record, the line's price words and what the run asked for.

``su_0001`` .. ``su_0006`` keep their bytes. Additive:

* the tenant contract gets its customer, billing account, service number,
  status, causes and dates. Existing contracts read ``waiting`` with no billing
  account, so nothing is charged for them until a person says so;
* contract lines of both planes get where the price comes from, the plan's VAT
  category and whether the price holds VAT. A line without the last two is never
  charged;
* ``subscription_line_charges``, tenant plane only.

The downgrade refuses while a service record or a line charge exists.

Revision ID: su_0007_subscription_record
Revises: su_0006_pending_validity
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "su_0007_subscription_record"
down_revision = "su_0006_pending_validity"
branch_labels = None
MODULE_CODE = "subscriptions"
depends_on = resolve_depends_on(
    (), module=MODULE_CODE, tenant=("customer_catalog.v1",), platform=()
)

_SCHEMA = "mod_subscriptions"
_LINES = {
    ModulePlane.TENANT: (
        "subscription_contract_lines",
        "ck_contract_lines_price_source",
    ),
    ModulePlane.PLATFORM: (
        "platform_subscription_contract_lines",
        "ck_platform_contract_lines_price_source",
    ),
}
_OFFERS = {
    ModulePlane.TENANT: "offers",
    ModulePlane.PLATFORM: "platform_offers",
}
_STATUSES = (
    "'waiting', 'active', 'blocked', 'suspended', 'paused', 'stopped', "
    "'disabled', 'cancelled', 'expired', 'hidden', 'archived'"
)
_CONTRACTS = "subscription_contracts"
_CHARGES = "subscription_line_charges"


def _contract_columns() -> list[sa.Column[Any]]:
    return [
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("billing_account_id", sa.Uuid(), nullable=True),
        sa.Column("service_number", sa.String(80), nullable=True),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="waiting"),
        sa.Column("causes", sa.String(255), nullable=True),
        sa.Column("connection_kind", sa.String(80), nullable=True),
        sa.Column("started_on", sa.Date(), nullable=True),
        sa.Column("paused_until", sa.Date(), nullable=True),
        sa.Column("not_charged", sa.String(24), nullable=True),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column("replaces_id", sa.Uuid(), nullable=True),
    ]


def _selected() -> tuple[ModulePlane, ...]:
    return tuple(selected_module_planes(MODULE_CODE))


def upgrade() -> None:
    planes = _selected()
    for plane in planes:
        lines, check = _LINES[plane]
        op.add_column(
            _OFFERS[plane],
            sa.Column(
                "unused_comes_back",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
            schema=_SCHEMA,
        )
        op.add_column(
            lines,
            sa.Column(
                "price_source",
                sa.String(16),
                nullable=False,
                server_default="plan_version",
            ),
            schema=_SCHEMA,
        )
        op.add_column(
            lines,
            sa.Column("tax_category", sa.String(40), nullable=True),
            schema=_SCHEMA,
        )
        op.add_column(
            lines,
            sa.Column("price_includes_tax", sa.Boolean(), nullable=True),
            schema=_SCHEMA,
        )
        op.create_check_constraint(
            check,
            lines,
            "price_source IN ('plan_version', 'agreed', 'carried_over')",
            schema=_SCHEMA,
        )
    if ModulePlane.TENANT not in planes:
        return
    for column in _contract_columns():
        op.add_column(_CONTRACTS, column, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_contracts_status",
        _CONTRACTS,
        f"status IN ({_STATUSES})",
        schema=_SCHEMA,
    )
    op.create_unique_constraint(
        "uq_contracts_service_number",
        _CONTRACTS,
        ["tenant_id", "service_number"],
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_contracts_customer",
        _CONTRACTS,
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
    )
    op.create_table(
        _CHARGES,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("contract_version_id", sa.Uuid(), nullable=False),
        sa.Column("contract_line_key", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("period_index", sa.Integer(), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_line_charges_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [f"{_SCHEMA}.{_CONTRACTS}.tenant_id", f"{_SCHEMA}.{_CONTRACTS}.id"],
            ondelete="CASCADE",
            name="fk_line_charges_contract",
        ),
        sa.UniqueConstraint(
            "tenant_id", "contract_line_key", "number", name="uq_line_charges_number"
        ),
        sa.CheckConstraint("number > 0", name="ck_line_charges_number"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_subscriptions.subscription_line_charges
          ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_subscriptions.subscription_line_charges
          FORCE ROW LEVEL SECURITY;
        CREATE POLICY subscription_line_charges_tenant_isolation
          ON mod_subscriptions.subscription_line_charges
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_subscriptions.subscription_line_charges
          TO app_user;
        """
    )


def downgrade() -> None:
    planes = _selected()
    if ModulePlane.TENANT in planes:
        bind = op.get_bind()
        op.execute(f"LOCK TABLE {_SCHEMA}.{_CONTRACTS} IN ACCESS EXCLUSIVE MODE;")
        used = bind.execute(
            sa.text(
                "SELECT (SELECT count(*) FROM mod_subscriptions.subscription_contracts"
                " WHERE service_number IS NOT NULL OR customer_id IS NOT NULL)"
                " + (SELECT count(*) FROM mod_subscriptions.subscription_line_charges)"
            )
        ).scalar_one()
        if used:
            raise RuntimeError(f"{used} service record(s) or charge(s) would be lost")
        op.drop_table(_CHARGES, schema=_SCHEMA)
        op.drop_constraint(
            "fk_contracts_customer", _CONTRACTS, type_="foreignkey", schema=_SCHEMA
        )
        op.drop_constraint(
            "uq_contracts_service_number", _CONTRACTS, type_="unique", schema=_SCHEMA
        )
        op.drop_constraint(
            "ck_contracts_status", _CONTRACTS, type_="check", schema=_SCHEMA
        )
        for column in reversed(_contract_columns()):
            op.drop_column(_CONTRACTS, column.name, schema=_SCHEMA)
    for plane in planes:
        lines, check = _LINES[plane]
        op.drop_constraint(check, lines, type_="check", schema=_SCHEMA)
        for name in ("price_includes_tax", "tax_category", "price_source"):
            op.drop_column(lines, name, schema=_SCHEMA)
        op.drop_column(_OFFERS[plane], "unused_comes_back", schema=_SCHEMA)

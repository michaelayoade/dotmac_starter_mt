"""The service's customer, subscription, place and network, and its causes.

``se_0001`` keeps its bytes. Additive; the status checks gain ``PAUSED``. The
downgrade refuses while a cause, a linked service or a paused one exists.

Revision ID: se_0002_services_and_causes
Revises: se_0001_service_lifecycle
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "se_0002_services_and_causes"
down_revision = "se_0001_service_lifecycle"
branch_labels = None
REQUIRES = ("customer_catalog.v1",)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_services"
_SERVICES = "service_instances"
_STATUS_CHECKS = (
    (_SERVICES, "ck_service_instances_status", "status"),
    (
        "service_lifecycle_events",
        "ck_service_lifecycle_events_from_status",
        "from_status",
    ),
    ("service_lifecycle_events", "ck_service_lifecycle_events_to_status", "to_status"),
)
_OLD = "'ORDERED', 'ACTIVE', 'SUSPENDED', 'TERMINATED'"
_NEW = "'ORDERED', 'ACTIVE', 'PAUSED', 'SUSPENDED', 'TERMINATED'"


def _columns() -> list[sa.Column[Any]]:
    at = sa.DateTime(timezone=True)
    return [
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("subscription_id", sa.Uuid(), nullable=True),
        sa.Column("label", sa.String(160), nullable=False, server_default=""),
        sa.Column("address_id", sa.Uuid(), nullable=True),
        sa.Column("served_from_ref", sa.String(160), nullable=True),
        sa.Column("device_ref", sa.String(160), nullable=True),
        sa.Column("vlan", sa.Integer(), nullable=True),
        sa.Column("installed_at", at, nullable=True),
        sa.Column("fixed_address", sa.String(45), nullable=True),
        sa.Column("delegated_range", sa.String(64), nullable=True),
        sa.Column("speed_said", sa.String(80), nullable=True),
        sa.Column("device_return", sa.String(10), nullable=True),
        sa.Column("end_device_ref", sa.String(120), nullable=True),
        sa.Column("last_installed_at", at, nullable=True),
        sa.Column("off_since", at, nullable=True),
        sa.Column("why_off", sa.String(255), nullable=True),
        sa.Column("shown_why", sa.String(255), nullable=True),
        sa.Column("override_until", at, nullable=True),
        sa.Column("override_reason", sa.String(255), nullable=True),
        sa.Column("override_by", sa.String(160), nullable=True),
        sa.Column("network_on", sa.Boolean(), nullable=True),
        sa.Column("network_problem", sa.String(255), nullable=True),
    ]


def _checks(values: str) -> None:
    for table, name, column in _STATUS_CHECKS:
        op.drop_constraint(name, table, type_="check", schema=_SCHEMA)
        op.create_check_constraint(
            name, table, f"{column} IN ({values})", schema=_SCHEMA
        )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for column in _columns():
        op.add_column(_SERVICES, column, schema=_SCHEMA)
    _checks(_NEW)
    op.create_foreign_key(
        "fk_service_instances_address",
        _SERVICES,
        "customer_addresses",
        ["tenant_id", "address_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
    )
    op.create_foreign_key(
        "fk_service_instances_customer",
        _SERVICES,
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
    )
    op.create_index(
        "uq_service_instances_subscription",
        _SERVICES,
        ["tenant_id", "subscription_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status <> 'TERMINATED'"),
    )
    at = sa.DateTime(timezone=True)
    now = sa.func.now()
    op.create_table(
        "service_causes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("source_ref", sa.String(160), nullable=False),
        sa.Column("source_version", sa.BigInteger(), nullable=True),
        sa.Column("raised_by", sa.String(160), nullable=False),
        sa.Column("since", at, nullable=False),
        sa.Column("planned_end", at, nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("lifted_at", at, nullable=True),
        sa.Column("lifted_by", sa.String(160), nullable=True),
        sa.Column("created_at", at, nullable=False, server_default=now),
        sa.Column("updated_at", at, nullable=False, server_default=now),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_service_causes_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            [f"{_SCHEMA}.{_SERVICES}.tenant_id", f"{_SCHEMA}.{_SERVICES}.id"],
            ondelete="RESTRICT",
            name="fk_service_causes_tenant_service",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_service_causes_tenant_id_id"),
        sa.CheckConstraint(
            "kind IN ('not_paid', 'asked', 'fault', 'breach', 'hold', 'limit', 'end')",
            name="ck_service_causes_kind",
        ),
        sa.CheckConstraint(
            "source IN ('subscriptions', 'collections', 'staff', 'system')",
            name="ck_service_causes_source",
        ),
        sa.CheckConstraint(
            "kind <> 'not_paid' OR source IN ('subscriptions', 'collections')",
            name="ck_service_causes_not_paid",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_service_causes_open",
        "service_causes",
        ["tenant_id", "service_id", "source", "source_ref"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("lifted_at IS NULL"),
    )
    op.execute(
        """
        ALTER TABLE mod_services.service_causes ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_services.service_causes FORCE ROW LEVEL SECURITY;
        CREATE POLICY service_causes_tenant_isolation
          ON mod_services.service_causes
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_services.service_causes TO app_user;
        """
    )
    _outages()


def _outages() -> None:
    at = sa.DateTime(timezone=True)
    now = sa.func.now()
    op.create_table(
        "service_outages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("summary", sa.String(240), nullable=False),
        sa.Column("started_at", at, nullable=False),
        sa.Column("ended_at", at, nullable=True),
        sa.Column("created_at", at, nullable=False, server_default=now),
        sa.Column("updated_at", at, nullable=False, server_default=now),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_service_outages_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            [f"{_SCHEMA}.{_SERVICES}.tenant_id", f"{_SCHEMA}.{_SERVICES}.id"],
            ondelete="RESTRICT",
            name="fk_service_outages_tenant_service",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_service_outages_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "incident_id", "service_id", name="uq_service_outages_service"
        ),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_service_outages_customer",
        "service_outages",
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
    )
    op.execute(
        """
        ALTER TABLE mod_services.service_outages ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_services.service_outages FORCE ROW LEVEL SECURITY;
        CREATE POLICY service_outages_tenant_isolation
          ON mod_services.service_outages
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_services.service_outages TO app_user;
        """
    )


def downgrade() -> None:
    op.execute(f"LOCK TABLE {_SCHEMA}.{_SERVICES} IN ACCESS EXCLUSIVE MODE;")
    used = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT (SELECT count(*) FROM mod_services.service_instances"
                " WHERE subscription_id IS NOT NULL OR status = 'PAUSED')"
                " + (SELECT count(*) FROM mod_services.service_causes)"
                " + (SELECT count(*) FROM mod_services.service_outages)"
            )
        )
        .scalar_one()
    )
    if used:
        raise RuntimeError(
            f"{used} service record(s) or cause(s) or outage(s) would be lost"
        )
    op.drop_table("service_outages", schema=_SCHEMA)
    op.drop_table("service_causes", schema=_SCHEMA)
    op.drop_index("uq_service_instances_subscription", _SERVICES, schema=_SCHEMA)
    op.drop_constraint("fk_service_instances_address", _SERVICES, schema=_SCHEMA)
    op.drop_constraint(
        "fk_service_instances_customer", _SERVICES, type_="foreignkey", schema=_SCHEMA
    )
    _checks(_OLD)
    for column in reversed(_columns()):
        op.drop_column(_SERVICES, column.name, schema=_SCHEMA)

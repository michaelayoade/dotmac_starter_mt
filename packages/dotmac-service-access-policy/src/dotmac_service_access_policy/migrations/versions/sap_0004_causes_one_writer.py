"""Why a service is off has one writer: the services module's causes.

What the inputs hold is carried into causes, counted before and after, and the
inputs and the stored decisions go. Anything that cannot be carried faithfully
stops the upgrade with nothing changed. The downgrade refuses once anything was
carried.

Revision ID: sap_0004_causes_one_writer
Revises: sap_0003_plan_policy_link
Create Date: 2026-12-26
"""

# Every identifier in the statements is a constant of this file.
# ruff: noqa: S608
from __future__ import annotations

import logging
from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "sap_0004_causes_one_writer"
down_revision = "sap_0003_plan_policy_link"
branch_labels = None
depends_on = None

_SCHEMA = "mod_serviceaccess"
_INPUTS = f"{_SCHEMA}.service_access_inputs"
_DECISIONS = f"{_SCHEMA}.desired_access_decisions"
_BY = "migration:sap_0004"
_log = logging.getLogger(__name__)
#: What this step wrote, told by the note it leaves.
_CARRIED = "note LIKE 'carried%'"

#: The one running or ended service an input names, by its own id or its
#: subscription's.
_SERVICE = (
    "FROM mod_services.service_instances s WHERE s.tenant_id = i.tenant_id AND "
    "(s.id::text = i.service_reference OR "
    "(s.subscription_id::text = i.service_reference AND s.status <> 'TERMINATED'))"
)

_CARRY = f"""
INSERT INTO mod_services.service_causes
  (id, tenant_id, service_id, kind, source, source_ref, source_version,
   raised_by, since, note, lifted_at, lifted_by)
SELECT gen_random_uuid(), i.tenant_id, (SELECT s.id {_SERVICE}),
  CASE i.signal WHEN 'ADMIN_HOLD' THEN 'hold'
                WHEN 'FUP_EXHAUSTED' THEN 'limit' ELSE 'not_paid' END,
  CASE i.signal WHEN 'ADMIN_HOLD' THEN 'staff'
                WHEN 'COLLECTIONS_HOLD' THEN 'collections'
                ELSE 'subscriptions' END,
  CASE i.signal WHEN 'ADMIN_HOLD' THEN 'hold'
                WHEN 'COLLECTIONS_HOLD' THEN 'carried:collections'
                WHEN 'PREPAID_DEPLETED' THEN 'carried:subscriptions'
                ELSE 'carried:limit' END,
  i.source_version,
  CASE i.signal WHEN 'ADMIN_HOLD' THEN i.source_reference ELSE '{_BY}' END,
  i.observed_at,
  CASE i.signal WHEN 'ADMIN_HOLD' THEN 'carried: ' || i.source_reference
    ELSE 'carried from ' || i.source_reference || ' policy '
      || coalesce(i.policy_version, '-') END,
  CASE WHEN i.active THEN NULL ELSE i.observed_at END,
  CASE WHEN i.active THEN NULL ELSE '{_BY}' END
FROM {_INPUTS} i
"""


def _count(bind: Any, query: str) -> int:
    return int(bind.execute(sa.text(query)).scalar_one())


def _refuse_if(bind: Any, query: str, why: str) -> None:
    found = _count(bind, query)
    if found:
        raise RuntimeError(f"sap_0004: {found} {why}; nothing was changed")


def upgrade() -> None:
    bind = op.get_bind()
    # A role that cannot see every row must fail here, never count none.
    bind.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(f"LOCK TABLE {_INPUTS}, {_DECISIONS} IN ACCESS EXCLUSIVE MODE")
    inputs = _count(bind, f"SELECT count(*) FROM {_INPUTS}")
    decisions = _count(bind, f"SELECT count(*) FROM {_DECISIONS}")
    if inputs or decisions:
        if (
            bind.execute(
                sa.text("SELECT to_regclass('mod_services.service_causes')")
            ).scalar()
            is None
        ):
            raise RuntimeError(
                "sap_0004: there are inputs to carry; upgrade services first"
            )
        _refuse_if(
            bind,
            f"SELECT count(*) FROM {_INPUTS} i "
            "WHERE i.active AND i.signal = 'FUP_EXHAUSTED'",
            "fair-use input(s) still active (a slowed service would be cut off)",
        )
        _refuse_if(
            bind,
            f"SELECT count(*) FROM {_INPUTS} i "
            f"WHERE (SELECT count(*) {_SERVICE}) <> 1",
            "input(s) name no one service",
        )
        _refuse_if(
            bind,
            f"SELECT count(*) FROM {_DECISIONS} d WHERE d.desired_access <> 'ALLOW' "
            f"AND NOT EXISTS (SELECT 1 FROM {_INPUTS} i WHERE i.active "
            "AND i.tenant_id = d.tenant_id "
            "AND i.service_reference = d.service_reference)",
            "decision(s) that no input explains",
        )
        bind.execute(sa.text(_CARRY))
        carried = _count(
            bind,
            f"SELECT count(*) FROM mod_services.service_causes WHERE {_CARRIED}",
        )
        if carried != inputs:
            raise RuntimeError(
                f"sap_0004: {inputs} input(s) before, {carried} cause(s) after"
            )
    _log.info(
        "sap_0004: %s input(s) carried, %s decision(s) dropped", inputs, decisions
    )
    op.drop_table("desired_access_decisions", schema=_SCHEMA)
    op.drop_table("service_access_inputs", schema=_SCHEMA)


def _timestamps() -> tuple[sa.Column[Any], sa.Column[Any]]:
    at = sa.DateTime(timezone=True)
    return (
        sa.Column("created_at", at, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", at, nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("SET LOCAL row_security = off"))
    if bind.execute(
        sa.text("SELECT to_regclass('mod_services.service_causes')")
    ).scalar() is not None and _count(
        bind,
        f"SELECT count(*) FROM mod_services.service_causes WHERE {_CARRIED}",
    ):
        raise RuntimeError("sap_0004: inputs were carried into causes; no way back")
    op.create_table(
        "service_access_inputs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_reference", sa.String(160), nullable=False),
        sa.Column("signal", sa.String(40), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("source_reference", sa.String(160), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_service_access_inputs_tenant",
        ),
        sa.CheckConstraint(
            "signal IN ('FUP_EXHAUSTED', 'PREPAID_DEPLETED', "
            "'COLLECTIONS_HOLD', 'ADMIN_HOLD')",
            name="ck_service_access_inputs_signal",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_service_access_inputs_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "service_reference",
            "signal",
            name="uq_service_access_inputs_tenant_service_signal",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_service_access_inputs_tenant_service",
        "service_access_inputs",
        ["tenant_id", "service_reference"],
        schema=_SCHEMA,
    )
    op.create_table(
        "desired_access_decisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_reference", sa.String(160), nullable=False),
        sa.Column("desired_access", sa.String(20), nullable=False),
        sa.Column("reason_code", sa.String(60), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_desired_access_decisions_tenant",
        ),
        sa.CheckConstraint(
            "desired_access IN ('ALLOW', 'RESTRICT', 'DENY')",
            name="ck_desired_access_decisions_state",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_desired_access_decisions_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "service_reference",
            name="uq_desired_access_decisions_tenant_service",
        ),
        schema=_SCHEMA,
    )
    op.execute(
        "ALTER TABLE mod_serviceaccess.service_access_inputs ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_serviceaccess.service_access_inputs FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY service_access_inputs_tenant_isolation ON mod_serviceaccess.service_access_inputs USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_serviceaccess.service_access_inputs TO app_user;"
    )
    op.execute(
        "ALTER TABLE mod_serviceaccess.desired_access_decisions ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_serviceaccess.desired_access_decisions FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY desired_access_decisions_tenant_isolation ON mod_serviceaccess.desired_access_decisions USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_serviceaccess.desired_access_decisions TO app_user;"
    )
    op.add_column(
        "service_access_inputs",
        sa.Column("source_version", sa.BigInteger(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "service_access_inputs",
        sa.Column("policy_version", sa.String(60), nullable=True),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_service_access_inputs_version_pair",
        "service_access_inputs",
        "(source_version IS NULL) = (policy_version IS NULL) "
        "AND (source_version IS NULL OR source_version >= 0)",
        schema=_SCHEMA,
    )

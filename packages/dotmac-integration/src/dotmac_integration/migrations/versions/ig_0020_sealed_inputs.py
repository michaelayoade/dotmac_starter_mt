"""Sealed secrets of provisioning steps and of connections.

`sealed_value` holds only the sealed form (`dotmac_kernel.settings_crypto`),
never a clear value, and carries kernel 0042's `app_key_guard`, so a process on
an old key cannot write it. Platform plane, like `ig_0017`: no `tenant_id`;
REVOKE from `app_user`.

Revision ID: ig_0020_sealed_inputs
Revises: ig_0019_delivery_terminal_at
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ig_0020_sealed_inputs"
down_revision = "ig_0019_delivery_terminal_at"
branch_labels = None
COMMON_REQUIRES = ("app_key_guard.v1",)
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES
depends_on = resolve_depends_on(COMMON_REQUIRES)

_SCHEMA = "mod_intg"
_TABLE = "provision_step_secrets"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("step_id", sa.Uuid(), nullable=False),
        sa.Column("step_key", sa.String(160), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("config_revision_id", sa.Uuid(), nullable=True),
        sa.Column("sealed_value", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("step_id", "name", name="uq_provision_step_secrets_name"),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["mod_intg.provision_operations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["step_id"],
            ["mod_intg.provision_step_attempts.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "sealed_value LIKE 'sealed:v1:%'", name="ck_provision_step_secrets_sealed"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_SCHEMA}_{_TABLE}_operation_id", _TABLE, ["operation_id"], schema=_SCHEMA
    )
    op.execute("REVOKE ALL ON mod_intg.provision_step_secrets FROM PUBLIC, app_user;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_intg.provision_step_secrets "
        "TO platform_api, app_admin;"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON "
        "mod_intg.provision_step_secrets "
        "FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('sealed_value');"
    )
    _connector_secrets()
    _held_calls()


def _held_calls() -> None:
    op.create_table(
        "held_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("capability_binding_id", sa.Uuid(), nullable=False),
        sa.Column("sealed_value", sa.Text(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["installation_id"],
            ["mod_intg.connector_installations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["capability_binding_id"],
            ["mod_intg.capability_bindings.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "sealed_value LIKE 'sealed:v1:%'", name="ck_held_calls_sealed"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_mod_intg_held_calls_capability_binding_id",
        "held_calls",
        ["capability_binding_id"],
        schema=_SCHEMA,
    )
    op.execute("REVOKE ALL ON mod_intg.held_calls FROM PUBLIC, app_user;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_intg.held_calls "
        "TO platform_api, app_admin;"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON "
        "mod_intg.held_calls "
        "FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('sealed_value');"
    )


def _connector_secrets() -> None:
    op.create_table(
        "connector_secrets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("network_targets_json", sa.JSON(), nullable=True),
        sa.Column("sealed_value", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "installation_id", "name", name="uq_connector_secrets_name"
        ),
        sa.ForeignKeyConstraint(
            ["installation_id"],
            ["mod_intg.connector_installations.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "sealed_value LIKE 'sealed:v1:%'", name="ck_connector_secrets_sealed"
        ),
        schema=_SCHEMA,
    )
    op.execute("REVOKE ALL ON mod_intg.connector_secrets FROM PUBLIC, app_user;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_intg.connector_secrets "
        "TO platform_api, app_admin;"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON "
        "mod_intg.connector_secrets "
        "FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('sealed_value');"
    )


def downgrade() -> None:
    op.drop_table("held_calls", schema=_SCHEMA)
    op.drop_table("connector_secrets", schema=_SCHEMA)
    op.drop_table(_TABLE, schema=_SCHEMA)

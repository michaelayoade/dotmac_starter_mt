"""What devices should look like: access, sections, rollouts and changes.

Revision ID: nc_0002_wanted_state
Revises: nc_0001_network_control
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "nc_0002_wanted_state"
down_revision = "nc_0001_network_control"
branch_labels = None
REQUIRES = ("app_key_guard.v1",)
depends_on = resolve_depends_on(REQUIRES)
_SCHEMA = "mod_netctrl"
_TABLES = (
    "device_access",
    "device_secrets",
    "device_sections",
    "device_rollouts",
    "device_changes",
)
_OPEN = "state IN ('approval', 'approved', 'waiting', 'unknown')"


def _head(name: str) -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_netctrl_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_netctrl_{name}_id"),
    ]


def _parent(column: str, table: str, name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{table}.tenant_id", f"{_SCHEMA}.{table}.id"],
        name=name,
        ondelete="RESTRICT",
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "device_access",
        *_head("access"),
        sa.Column("device_ref", sa.String(120), nullable=False),
        sa.Column("device_type", sa.String(16), nullable=False),
        sa.Column("connection", sa.String(160), nullable=False),
        sa.Column("address", sa.String(64)),
        sa.Column("remote_ref", sa.String(200)),
        sa.Column("custody", sa.String(16), nullable=False, server_default="ok"),
        sa.Column("custody_because", sa.String(120)),
        sa.Column("custody_since", sa.DateTime(timezone=True)),
        sa.Column("account_id", sa.Uuid()),
        sa.Column("held_for", sa.String(240)),
        sa.Column("reset_due", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reset_ref", sa.String(80)),
        sa.UniqueConstraint("tenant_id", "device_ref", name="uq_netctrl_access_device"),
        sa.UniqueConstraint(
            "tenant_id",
            "connection",
            "address",
            name="uq_netctrl_access_address",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "device_secrets",
        *_head("secret"),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.String(300), nullable=False),
        sa.Column("value_secret_sealed", sa.Text()),
        sa.Column("changed_at", sa.DateTime(timezone=True)),
        sa.Column("sent", sa.String(64)),
        sa.Column("customer_mark", sa.String(64)),
        sa.UniqueConstraint(
            "tenant_id", "access_id", "path", name="uq_netctrl_secret_place"
        ),
        _parent("access_id", "device_access", "fk_netctrl_secret_access"),
        schema=_SCHEMA,
    )
    op.create_table(
        "device_sections",
        *_head("section"),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("section", sa.String(160), nullable=False),
        sa.Column("writer", sa.String(60), nullable=False),
        sa.Column("wanted", sa.Text(), nullable=False),
        sa.Column("wanted_by", sa.String(200), nullable=False),
        sa.Column("wanted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen", sa.Text()),
        sa.Column("seen_at", sa.DateTime(timezone=True)),
        sa.Column("difference", sa.Text()),
        sa.Column("applied", sa.Text()),
        sa.Column("look_asked", sa.Boolean(), nullable=False),
        sa.Column("look_failed", sa.String(120)),
        sa.UniqueConstraint(
            "tenant_id", "access_id", "section", name="uq_netctrl_section_place"
        ),
        _parent("access_id", "device_access", "fk_netctrl_section_access"),
        schema=_SCHEMA,
    )
    op.create_table(
        "device_rollouts",
        *_head("rollout"),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("section", sa.String(160), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("stopped_because", sa.String(120)),
        sa.Column("created_by", sa.String(200), nullable=False),
        schema=_SCHEMA,
    )
    op.create_table(
        "device_changes",
        *_head("change"),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("section_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("steps", sa.Text(), nullable=False),
        sa.Column("before_secret_sealed", sa.Text()),
        sa.Column("before_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("operation_ref", sa.String(80)),
        sa.Column("reason", sa.String(120)),
        sa.Column("requested_by", sa.String(200), nullable=False),
        sa.Column("approved_by", sa.String(200)),
        sa.Column("rollout_id", sa.Uuid()),
        sa.Column("position", sa.Integer(), nullable=False),
        _parent("access_id", "device_access", "fk_netctrl_change_access"),
        _parent("section_id", "device_sections", "fk_netctrl_change_section"),
        _parent("rollout_id", "device_rollouts", "fk_netctrl_change_rollout"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_netctrl_one_open_change",
        "device_changes",
        ["tenant_id", "access_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text(_OPEN),
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_before_secret_sealed BEFORE INSERT OR UPDATE "
        "ON mod_netctrl.device_changes FOR EACH ROW EXECUTE FUNCTION "
        "public.app_key_guard('before_secret_sealed')"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_value_secret_sealed BEFORE INSERT OR UPDATE "
        "ON mod_netctrl.device_secrets FOR EACH ROW EXECUTE FUNCTION "
        "public.app_key_guard('value_secret_sealed')"
    )
    same = "tenant_id = public.app_current_tenant_id()"
    for table in _TABLES:
        where = f"{_SCHEMA}.{table}"
        op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {where} "
            f"USING ({same}) WITH CHECK ({same})"
        )
        for role in ("app_user", "platform_api"):
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)

"""Telling an outside address about records: subscriptions and what was sent.

Two tables under forced row security. Neither keeps a value of a record.

Revision ID: ig_0029_record_telling
Revises: ig_0028_outside_faults
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0029_record_telling"
down_revision = "ig_0028_outside_faults"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_SUBSCRIPTIONS = "tenant_record_subscriptions"
_SENDS = "tenant_record_sends"


def _guard(table: str) -> None:
    where = f"{_SCHEMA}.{table}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY {table}_tenant_isolation ON {where}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    for role in ("PUBLIC", "platform_api", "app_user"):
        op.execute(f"REVOKE ALL ON {where} FROM {role};")
    for role in ("app_user", "app_admin"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role};")


def _tenant(table: str) -> list[sa.schema.SchemaItem]:
    return [
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_id"),
    ]


def upgrade() -> None:
    moment = sa.DateTime(timezone=True)
    op.create_table(
        _SUBSCRIPTIONS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("connection_name", sa.String(200), nullable=False),
        sa.Column("record_kind", sa.String(120), nullable=False),
        sa.Column("on_event", sa.String(16), nullable=False),
        sa.Column("to_state", sa.String(64), nullable=False, server_default=""),
        sa.Column("sent_fields", sa.String(120), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("stopped_at", moment, nullable=True),
        sa.Column("created_at", moment, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", moment, nullable=False, server_default=sa.func.now()),
        *_tenant(_SUBSCRIPTIONS),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_SUBSCRIPTIONS}_kind",
        _SUBSCRIPTIONS,
        ["tenant_id", "record_kind"],
        schema=_SCHEMA,
    )
    op.create_table(
        _SENDS,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("happened", sa.String(200), nullable=False),
        sa.Column("occurred_at", moment, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("delivery_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "subscription_id"],
            [
                f"{_SCHEMA}.{_SUBSCRIPTIONS}.tenant_id",
                f"{_SCHEMA}.{_SUBSCRIPTIONS}.id",
            ],
            ondelete="CASCADE",
            name=f"fk_{_SENDS}_subscription",
        ),
        *_tenant(_SENDS),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_SENDS}_status",
        _SENDS,
        ["tenant_id", "status", "occurred_at"],
        schema=_SCHEMA,
    )
    _guard(_SUBSCRIPTIONS)
    _guard(_SENDS)


def downgrade() -> None:
    op.drop_table(_SENDS, schema=_SCHEMA)
    op.drop_table(_SUBSCRIPTIONS, schema=_SCHEMA)

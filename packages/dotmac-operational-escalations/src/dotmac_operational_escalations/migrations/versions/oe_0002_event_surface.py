"""Escalations raised from events, with owners, watchers and rooms as pointers.

Revision ID: oe_0002_event_surface
Revises: oe_0001_escalation_policy
Create Date: 2026-12-20

Changes to released tables add columns that are empty-able or carry a truthful
default, so a writer that knows nothing of this revision keeps working:

* `escalation_policies.subject_type` may be empty (any subject) and the policy
  has a `version` for changes.
* `escalation_policy_versions` gains `minimum_affected`, `flagged_only` and
  `channel_rules`, and a key (tenant, policy, id) that the instance uses.
* `escalation_instances` gains `policy_id` (backfilled from the bound version
  and tied to it by key, so an instance still binds a version), `affected`,
  `flagged`, `send_after` and `context`; at most one live row per (policy,
  subject, trigger) is a database rule. If old rows already break that rule the
  revision stops and says so; nothing is cancelled for you.

Two new tables, `escalation_participants` and `escalation_rooms`, hold only a
kind and a reference in the application's own words. They are read, added and
changed by the application role, never deleted (a participant leaves, a room is
unlinked), and carry forced row security.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "oe_0002_event_surface"
down_revision = "oe_0001_escalation_policy"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)
_SCHEMA = "mod_escalations"
_NEW_TABLES = ("escalation_participants", "escalation_rooms", "escalation_severities")


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    # FORCE row security would show a restricted table owner no rows when the
    # tenant setting is unset, and the checks below would read "empty". With
    # row_security off Postgres errors instead, so they fail closed.
    op.get_bind().execute(
        sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)")
    )

    # policies
    op.alter_column(
        "escalation_policies", "subject_type", nullable=True, schema=_SCHEMA
    )
    op.alter_column("escalation_policies", "trigger", nullable=True, schema=_SCHEMA)
    op.add_column(
        "escalation_policies",
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        schema=_SCHEMA,
    )

    op.add_column(
        "escalation_policies",
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        schema=_SCHEMA,
    )

    # versions
    op.add_column(
        "escalation_policy_versions",
        sa.Column("minimum_affected", sa.Integer(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "escalation_policy_versions",
        sa.Column(
            "flagged_only", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "escalation_policy_versions",
        sa.Column(
            "channel_rules",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_escalation_policy_versions_affected",
        "escalation_policy_versions",
        "minimum_affected IS NULL OR minimum_affected >= 0",
        schema=_SCHEMA,
    )
    op.create_unique_constraint(
        "uq_escalation_policy_versions_tenant_policy_id",
        "escalation_policy_versions",
        ["tenant_id", "policy_id", "id"],
        schema=_SCHEMA,
    )

    # instances
    op.add_column(
        "escalation_instances",
        sa.Column("policy_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "escalation_instances",
        sa.Column("affected", sa.Integer(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "escalation_instances",
        sa.Column("flagged", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column(
        "escalation_instances",
        sa.Column("send_after", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "escalation_instances",
        sa.Column(
            "context",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        schema=_SCHEMA,
    )
    op.execute(
        "UPDATE mod_escalations.escalation_instances i SET policy_id = v.policy_id "
        "FROM mod_escalations.escalation_policy_versions v "
        "WHERE v.tenant_id = i.tenant_id AND v.id = i.policy_version_id"
    )
    op.create_foreign_key(
        "fk_escalation_instances_tenant_policy_of_version",
        "escalation_instances",
        "escalation_policy_versions",
        ["tenant_id", "policy_id", "policy_version_id"],
        ["tenant_id", "policy_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    clashes = op.get_bind().execute(
        sa.text(
            "SELECT tenant_id, policy_id, subject_type, subject_reference, trigger, "
            "count(*) AS n, array_agg(id::text ORDER BY raised_at, id) AS ids "
            "FROM mod_escalations.escalation_instances "
            "WHERE status IN ('OPEN', 'ACKNOWLEDGED') "
            "GROUP BY tenant_id, policy_id, subject_type, subject_reference, trigger "
            "HAVING count(*) > 1 ORDER BY tenant_id, subject_type, subject_reference"
        )
    ).all()
    if clashes:
        listed = "; ".join(
            f"tenant {row.tenant_id} policy {row.policy_id} {row.subject_type}/"
            f"{row.subject_reference} {row.trigger}: {row.n} live "
            f"({', '.join(row.ids)})"
            for row in clashes[:50]
        )
        more = f" (and {len(clashes) - 50} more groups)" if len(clashes) > 50 else ""
        raise RuntimeError(
            f"cannot add the one-live-escalation rule: {len(clashes)} policy/subject/"
            f"trigger groups hold more than one live escalation; settle all but one "
            f"in each, then run again. Groups: {listed}{more}"
        )
    op.execute(
        "CREATE UNIQUE INDEX uq_escalation_instances_one_live "
        "ON mod_escalations.escalation_instances "
        "(tenant_id, policy_id, subject_type, subject_reference, trigger) "
        "WHERE status IN ('OPEN', 'ACKNOWLEDGED')"
    )
    op.execute(
        "CREATE INDEX ix_escalation_instances_send_after "
        "ON mod_escalations.escalation_instances (tenant_id, send_after) "
        "WHERE send_after IS NOT NULL AND status IN ('OPEN', 'ACKNOWLEDGED')"
    )

    # participants
    op.create_table(
        "escalation_participants",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("subject_type", sa.String(80), nullable=False),
        sa.Column("subject_reference", sa.String(160), nullable=False),
        sa.Column("part", sa.String(10), nullable=False),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("target_kind", sa.String(20), nullable=False),
        sa.Column("target_ref", sa.String(180), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_escalation_participants_tenant",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_escalation_participants_tenant_id_id"
        ),
        sa.CheckConstraint(
            "part IN ('owner', 'watcher')", name="ck_escalation_participants_part"
        ),
        sa.CheckConstraint(
            "left_at IS NULL OR left_at >= added_at",
            name="ck_escalation_participants_ordered",
        ),
        sa.CheckConstraint(
            "NOT active OR left_at IS NULL",
            name="ck_escalation_participants_active_left",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_escalation_participants_one_main_owner",
        "escalation_participants",
        ["tenant_id", "subject_type", "subject_reference"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("part = 'owner' AND role = 'main' AND active"),
    )
    op.create_index(
        "uq_escalation_participants_live_watcher",
        "escalation_participants",
        ["tenant_id", "subject_type", "subject_reference", "target_kind", "target_ref"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("part = 'watcher' AND active"),
    )
    op.create_index(
        "ix_escalation_participants_subject",
        "escalation_participants",
        ["tenant_id", "subject_type", "subject_reference"],
        schema=_SCHEMA,
    )

    # rooms
    op.create_table(
        "escalation_rooms",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("subject_type", sa.String(80), nullable=False),
        sa.Column("subject_reference", sa.String(160), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("room_ref", sa.String(180), nullable=False),
        sa.Column("label", sa.String(160), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_escalation_rooms_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_escalation_rooms_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_escalation_rooms_live",
        "escalation_rooms",
        ["tenant_id", "subject_type", "subject_reference", "provider", "room_ref"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("active"),
    )
    op.create_index(
        "ix_escalation_rooms_subject",
        "escalation_rooms",
        ["tenant_id", "subject_type", "subject_reference"],
        schema=_SCHEMA,
    )

    # severities
    op.create_table(
        "escalation_severities",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("word", sa.String(40), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_escalation_severities_tenant",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_escalation_severities_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "word", name="uq_escalation_severities_tenant_word"
        ),
        sa.CheckConstraint("rank >= 0", name="ck_escalation_severities_rank"),
        schema=_SCHEMA,
    )

    for table in _NEW_TABLES:
        op.execute(f"ALTER TABLE mod_escalations.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE mod_escalations.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON mod_escalations.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE ON mod_escalations.{table} TO app_user;"
        )


def _refuse(sql: str, why: str) -> None:
    if op.get_bind().execute(sa.text(sql)).scalar():
        raise RuntimeError(f"cannot downgrade oe_0002: {why}")


def downgrade() -> None:
    # FORCE row security would show a restricted table owner no rows when the
    # tenant setting is unset, and the checks below would read "empty". With
    # row_security off Postgres errors instead, so they fail closed.
    op.get_bind().execute(
        sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)")
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_escalations.escalation_policies "
        "WHERE subject_type IS NULL)",
        "policies for any subject exist",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_escalations.escalation_policies "
        "WHERE trigger IS NULL)",
        "policies for any trigger exist",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_escalations.escalation_participants) "
        "OR EXISTS (SELECT 1 FROM mod_escalations.escalation_rooms) "
        "OR EXISTS (SELECT 1 FROM mod_escalations.escalation_severities)",
        "owners, watchers, rooms or severity words exist",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_escalations.escalation_policy_versions "
        "WHERE minimum_affected IS NOT NULL OR flagged_only "
        "OR channel_rules <> '[]'::jsonb)",
        "policy versions hold limits or channel rules the first shape cannot",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_escalations.escalation_instances "
        "WHERE context <> '{}'::jsonb OR send_after IS NOT NULL OR affected IS NOT NULL "
        "OR flagged)",
        "escalations hold context, send times, counts or flags the first shape cannot",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_escalations.escalation_policies "
        "WHERE NOT active)",
        "switched-off policies exist; switch them on or remove them first",
    )
    for table in reversed(_NEW_TABLES):
        op.drop_table(table, schema=_SCHEMA)
    op.execute("DROP INDEX mod_escalations.ix_escalation_instances_send_after")
    op.execute("DROP INDEX mod_escalations.uq_escalation_instances_one_live")
    op.drop_constraint(
        "fk_escalation_instances_tenant_policy_of_version",
        "escalation_instances",
        schema=_SCHEMA,
        type_="foreignkey",
    )
    for name in ("context", "send_after", "flagged", "affected", "policy_id"):
        op.drop_column("escalation_instances", name, schema=_SCHEMA)
    op.drop_constraint(
        "uq_escalation_policy_versions_tenant_policy_id",
        "escalation_policy_versions",
        schema=_SCHEMA,
        type_="unique",
    )
    op.drop_constraint(
        "ck_escalation_policy_versions_affected",
        "escalation_policy_versions",
        schema=_SCHEMA,
        type_="check",
    )
    for name in ("channel_rules", "flagged_only", "minimum_affected"):
        op.drop_column("escalation_policy_versions", name, schema=_SCHEMA)
    op.drop_column("escalation_policies", "active", schema=_SCHEMA)
    op.drop_column("escalation_policies", "version", schema=_SCHEMA)
    op.alter_column(
        "escalation_policies", "subject_type", nullable=False, schema=_SCHEMA
    )

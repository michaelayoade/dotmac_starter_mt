"""One clock per subject: settings as data, rounds, snapshots, a next check.

Revision ID: ro_0002_clock_rework
Revises: ro_0001_response_obligations
Create Date: 2026-12-20

Every change to a released table adds a column that is empty-able or carries a
truthful default, so a writer that knows nothing of this revision keeps working
(an importer that writes the tables directly included). What changes shape:

* `sla_policies` carries the policy's own settings (target search order,
  default warning, whether to measure without a target, whether a change of
  facts re-targets, whether the first response is promised) and a version.
* `sla_clocks` also keeps `team_ref` and `category_ref` (the deepest code):
  written at the start, refreshed while the clock runs, fixed when it ends
  (a trigger refuses a later change), so a past period stays put.
* `sla_policy_stops` (new) says which stop codes stop the clock.
* `sla_targets` is matched by `match_kind` / `list_code` / `match_ref`; a row
  is retired rather than edited, so the old per-priority unique rules are
  replaced by one rule over the live rows. Rows that had a priority become
  `priority` rows, the others `default`. `target_seconds` may be empty for a
  row that says "no target".
* `sla_clocks` snapshots what it was promised, counts rounds, may have no
  target and no due time (a measured clock ends as `ENDED`), and keeps
  `next_check_at`, empty once there is nothing left to tell. The live rule now
  includes the subject type. Old rows are numbered into rounds by start time.
* `sla_clock_pauses.reason` is a free code; a wait closed by a finish is
  marked.
* `sla_observations` gets `due_revision`. Old rows are numbered per clock and
  kind by time so the new unique rule holds; the append-only trigger is
  switched off for that one backfill and back on in the same transaction.

Downgrade works only while nothing of the new shape exists, and refuses
otherwise.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ro_0002_clock_rework"
down_revision = "ro_0001_response_obligations"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)
_SCHEMA = "mod_sla"

_KINDS = ("FIRST_RESPONSE", "NEXT_RESPONSE", "QUEUE_WAIT", "RESOLUTION")
_OLD_STATUSES = ("RUNNING", "PAUSED", "MET", "BREACHED", "CANCELLED")
_NEW_STATUSES = (*_OLD_STATUSES, "ENDED")
_OLD_PAUSE_REASONS = (
    "WAITING_ON_CUSTOMER",
    "WAITING_ON_THIRD_PARTY",
    "OUTSIDE_BUSINESS_HOURS",
    "SUSPENDED_BY_OPERATOR",
)
_MATCH_KINDS = ("subcategory", "category", "team", "priority", "default")
_DEFAULT_ORDER = '["typed", "subcategory", "category", "team", "priority", "default"]'


def _values(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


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
    # tenant setting is unset, and the checks and backfills below would read
    # "empty". With row_security off Postgres errors instead, so they fail
    # closed.
    op.get_bind().execute(
        sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)")
    )

    # ── policies ────────────────────────────────────────────────────────────
    op.add_column(
        "sla_policies",
        sa.Column(
            "match_order",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text(f"'{_DEFAULT_ORDER}'::jsonb"),
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_policies",
        sa.Column("warning_seconds", sa.Integer(), nullable=True),
        schema=_SCHEMA,
    )
    for name in (
        "measure_without_target",
        "retarget_on_change",
        "first_response_enabled",
        "typed_due_past_counts",
    ):
        op.add_column(
            "sla_policies",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()),
            schema=_SCHEMA,
        )
    op.add_column(
        "sla_policies",
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_sla_policies_warning_positive",
        "sla_policies",
        "warning_seconds IS NULL OR warning_seconds > 0",
        schema=_SCHEMA,
    )
    # A policy that already holds first-response targets was promising them.
    op.execute(
        "UPDATE mod_sla.sla_policies p SET first_response_enabled = true "
        "WHERE EXISTS (SELECT 1 FROM mod_sla.sla_targets t "
        "WHERE t.tenant_id = p.tenant_id AND t.policy_id = p.id "
        "AND t.kind = 'FIRST_RESPONSE' AND t.active)"
    )

    # ── stops (new) ─────────────────────────────────────────────────────────
    op.create_table(
        "sla_policy_stops",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("policy_id", sa.Uuid(), nullable=False),
        sa.Column("stop_code", sa.String(130), nullable=False),
        sa.Column("stops", sa.Boolean(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_sla_policy_stops_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["mod_sla.sla_policies.tenant_id", "mod_sla.sla_policies.id"],
            ondelete="CASCADE",
            name="fk_sla_policy_stops_tenant_policy",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_sla_policy_stops_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "policy_id",
            "stop_code",
            name="uq_sla_policy_stops_tenant_policy_code",
        ),
        sa.CheckConstraint(
            "stop_code = lower(btrim(stop_code)) AND stop_code <> ''",
            name="ck_sla_policy_stops_code_normal",
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_sla.sla_policy_stops ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_sla.sla_policy_stops FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY sla_policy_stops_tenant_isolation ON mod_sla.sla_policy_stops "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_sla.sla_policy_stops TO app_user;"
    )

    # ── targets ─────────────────────────────────────────────────────────────
    op.add_column(
        "sla_targets",
        sa.Column("list_code", sa.String(40), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_targets",
        sa.Column(
            "match_kind", sa.String(20), nullable=False, server_default="default"
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_targets",
        sa.Column("match_ref", sa.String(180), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_targets",
        sa.Column("no_target", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.alter_column("sla_targets", "target_seconds", nullable=True, schema=_SCHEMA)
    # The per-priority rules gave way to one rule over the live rows.
    op.drop_constraint(
        "uq_sla_targets_tenant_policy_kind_priority",
        "sla_targets",
        schema=_SCHEMA,
        type_="unique",
    )
    op.drop_index("uq_sla_targets_default_per_kind", "sla_targets", schema=_SCHEMA)
    op.drop_constraint(
        "ck_sla_targets_target_positive", "sla_targets", schema=_SCHEMA, type_="check"
    )
    clash = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT tenant_id, policy_id, kind, lower(btrim(priority)) AS p, "
                "array_agg(id::text || '=' || priority ORDER BY id) AS rows "
                "FROM mod_sla.sla_targets WHERE priority IS NOT NULL "
                "GROUP BY tenant_id, policy_id, kind, lower(btrim(priority)) "
                "HAVING count(*) > 1"
            )
        )
        .all()
    )
    if clash:
        listed = "; ".join(
            f"tenant {r.tenant_id} policy {r.policy_id} {r.kind} '{r.p}': "
            + ", ".join(r.rows)
            for r in clash[:50]
        )
        raise RuntimeError(
            f"cannot fold priorities to lower case: {len(clash)} groups hold the "
            f"same priority in different spellings. Retire or fix all but one "
            f"row in each, then run again. Groups: {listed}"
        )
    op.execute(
        "UPDATE mod_sla.sla_targets SET priority = lower(btrim(priority)) "
        "WHERE priority IS NOT NULL"
    )
    op.execute(
        "UPDATE mod_sla.sla_targets SET match_kind = 'priority', "
        "match_ref = priority WHERE priority IS NOT NULL"
    )
    op.create_check_constraint(
        "ck_sla_targets_target_or_none",
        "sla_targets",
        "(no_target AND target_seconds IS NULL) OR "
        "(NOT no_target AND target_seconds IS NOT NULL AND target_seconds > 0)",
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_sla_targets_match_kind",
        "sla_targets",
        f"match_kind IN ({_values(_MATCH_KINDS)})",
        schema=_SCHEMA,
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_sla_targets_live_match ON mod_sla.sla_targets "
        "(tenant_id, policy_id, kind, match_kind, coalesce(list_code, ''), "
        "coalesce(match_ref, '')) WHERE active"
    )

    # ── pauses ──────────────────────────────────────────────────────────────
    op.drop_constraint(
        "ck_sla_clock_pauses_reason", "sla_clock_pauses", schema=_SCHEMA, type_="check"
    )
    op.alter_column(
        "sla_clock_pauses",
        "reason",
        type_=sa.String(130),
        existing_type=sa.String(30),
        existing_nullable=False,
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clock_pauses",
        sa.Column(
            "resumed_by_settlement",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )

    # ── observations ────────────────────────────────────────────────────────
    op.add_column(
        "sla_observations",
        sa.Column(
            "due_revision", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        schema=_SCHEMA,
    )
    op.execute(
        "ALTER TABLE mod_sla.sla_observations DISABLE TRIGGER sla_observations_append_only"
    )
    op.execute(
        "UPDATE mod_sla.sla_observations o SET due_revision = r.rn - 1 FROM ("
        "SELECT id, row_number() OVER (PARTITION BY tenant_id, clock_id, kind "
        "ORDER BY observed_at, id) AS rn FROM mod_sla.sla_observations) r "
        "WHERE r.id = o.id"
    )
    op.execute(
        "ALTER TABLE mod_sla.sla_observations ENABLE TRIGGER sla_observations_append_only"
    )
    op.create_unique_constraint(
        "uq_sla_observations_clock_kind_revision",
        "sla_observations",
        ["tenant_id", "clock_id", "kind", "due_revision"],
        schema=_SCHEMA,
    )

    # ── clocks ──────────────────────────────────────────────────────────────
    op.add_column(
        "sla_clocks",
        sa.Column("round", sa.Integer(), nullable=False, server_default=sa.text("1")),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clocks",
        sa.Column("due_source", sa.String(20), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clocks",
        sa.Column("target_seconds", sa.Integer(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clocks",
        sa.Column("warning_seconds", sa.Integer(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clocks",
        sa.Column(
            "due_revision", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clocks",
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clocks",
        sa.Column("due_set_by", sa.String(160), nullable=True),
        schema=_SCHEMA,
    )
    # From when an open wait still moves the due time (a person set the due
    # time during the wait), and the fraction of a second carried between waits.
    op.add_column(
        "sla_clocks",
        sa.Column("wait_from", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clocks",
        sa.Column(
            "paused_carry_us", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        schema=_SCHEMA,
    )
    # The team and category the subject had, kept so a finished period does not
    # move when the subject is changed later. Empty on rows that came before.
    op.add_column(
        "sla_clocks",
        sa.Column("team_ref", sa.String(80), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "sla_clocks",
        sa.Column("category_ref", sa.String(120), nullable=True),
        schema=_SCHEMA,
    )
    # When those facts (and the priority) were kept; empty on rows from before.
    op.add_column(
        "sla_clocks",
        sa.Column("facts_kept_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    # Old rows are numbered into rounds before the trigger that freezes the round.
    op.execute(
        "UPDATE mod_sla.sla_clocks c SET round = r.rn FROM ("
        "SELECT id, row_number() OVER (PARTITION BY tenant_id, subject_type, "
        "subject_reference, kind ORDER BY started_at, created_at, id) AS rn "
        "FROM mod_sla.sla_clocks) r WHERE r.id = c.id"
    )
    # What an old clock was promised is what its target row says today: the old
    # module edited rows in place, so nothing earlier was kept. (Before the
    # trigger that freezes it.)
    op.execute(
        "UPDATE mod_sla.sla_clocks c SET due_source = 'target', "
        "target_seconds = t.target_seconds, warning_seconds = t.warning_seconds "
        "FROM mod_sla.sla_targets t "
        "WHERE t.tenant_id = c.tenant_id AND t.id = c.target_id"
    )
    op.execute(
        """
        CREATE FUNCTION mod_sla.refuse_finished_clock_facts() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.status IN ('MET', 'BREACHED', 'ENDED', 'CANCELLED')
               AND (NEW.team_ref IS DISTINCT FROM OLD.team_ref
                    OR NEW.category_ref IS DISTINCT FROM OLD.category_ref
                    OR NEW.status IS DISTINCT FROM OLD.status
                    OR NEW.settled_at IS DISTINCT FROM OLD.settled_at
                    OR NEW.priority IS DISTINCT FROM OLD.priority
                    OR NEW.facts_kept_at IS DISTINCT FROM OLD.facts_kept_at
                    OR NEW.kind IS DISTINCT FROM OLD.kind
                    OR NEW.subject_type IS DISTINCT FROM OLD.subject_type
                    OR NEW.subject_reference IS DISTINCT FROM OLD.subject_reference
                    OR NEW.round IS DISTINCT FROM OLD.round
                    OR NEW.started_at IS DISTINCT FROM OLD.started_at
                    OR NEW.due_at IS DISTINCT FROM OLD.due_at
                    OR NEW.breached_at IS DISTINCT FROM OLD.breached_at
                    OR NEW.target_seconds IS DISTINCT FROM OLD.target_seconds
                    OR NEW.warning_seconds IS DISTINCT FROM OLD.warning_seconds) THEN
                RAISE EXCEPTION 'the facts and the result of a finished clock are kept'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER sla_clocks_finished_facts "
        "BEFORE UPDATE ON mod_sla.sla_clocks "
        "FOR EACH ROW EXECUTE FUNCTION mod_sla.refuse_finished_clock_facts();"
    )
    # A finished clock is not deleted either, with the same one way through: a
    # tenant's own removal.
    op.execute(
        """
        CREATE FUNCTION mod_sla.refuse_finished_clock_delete() RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF OLD.status IN ('MET', 'BREACHED', 'ENDED', 'CANCELLED')
               AND NOT (
                   pg_trigger_depth() > 1
                   AND NOT EXISTS (
                       SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id
                   )
               ) THEN
                RAISE EXCEPTION 'the facts and the result of a finished clock are kept'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN OLD;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION mod_sla.refuse_clock_truncate() RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            RAISE EXCEPTION 'the facts and the result of a finished clock are kept'
                USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER sla_clocks_no_truncate "
        "BEFORE TRUNCATE ON mod_sla.sla_clocks "
        "FOR EACH STATEMENT EXECUTE FUNCTION mod_sla.refuse_clock_truncate();"
    )
    op.execute(
        "CREATE TRIGGER sla_clocks_finished_no_delete "
        "BEFORE DELETE ON mod_sla.sla_clocks "
        "FOR EACH ROW EXECUTE FUNCTION mod_sla.refuse_finished_clock_delete();"
    )
    # The observations stay append-only, with one way through: a tenant's own
    # removal (the cascade deletes run nested inside the foreign key's trigger,
    # and by then the tenant row is gone), as the ticket history does. TRUNCATE
    # stays refused.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION mod_sla.refuse_observation_mutation()
        RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
               AND NOT EXISTS (
                   SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id
               ) THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'response obligation observations are append-only'
                USING ERRCODE = '55000';
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER sla_observations_no_truncate "
        "BEFORE TRUNCATE ON mod_sla.sla_observations "
        "FOR EACH STATEMENT EXECUTE FUNCTION mod_sla.refuse_observation_mutation();"
    )
    op.alter_column("sla_clocks", "target_id", nullable=True, schema=_SCHEMA)
    op.alter_column("sla_clocks", "due_at", nullable=True, schema=_SCHEMA)

    # What an old clock was promised is what its target row says today: the old
    # module edited rows in place, so nothing earlier was kept.
    op.execute(
        "UPDATE mod_sla.sla_clocks c SET due_revision = m.mx FROM ("
        "SELECT tenant_id, clock_id, max(due_revision) AS mx "
        "FROM mod_sla.sla_observations GROUP BY tenant_id, clock_id) m "
        "WHERE m.tenant_id = c.tenant_id AND m.clock_id = c.id"
    )
    op.execute(
        "UPDATE mod_sla.sla_clocks c SET next_check_at = CASE "
        "WHEN c.warn_at IS NOT NULL AND c.warn_at < c.due_at AND NOT EXISTS ("
        "SELECT 1 FROM mod_sla.sla_observations o WHERE o.tenant_id = c.tenant_id "
        "AND o.clock_id = c.id AND o.kind = 'WARNING' "
        "AND o.due_revision = c.due_revision) THEN c.warn_at ELSE c.due_at END "
        "WHERE c.status = 'RUNNING' AND c.breached_at IS NULL"
    )

    op.drop_constraint(
        "ck_sla_clocks_status", "sla_clocks", schema=_SCHEMA, type_="check"
    )
    op.create_check_constraint(
        "ck_sla_clocks_status",
        "sla_clocks",
        f"status IN ({_values(_NEW_STATUSES)})",
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_sla_clocks_due_source",
        "sla_clocks",
        "due_source IS NULL OR due_source IN "
        "('target', 'typed', 'changed', 'imported')",
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_sla_clocks_round_positive", "sla_clocks", "round >= 1", schema=_SCHEMA
    )
    op.create_check_constraint(
        "ck_sla_clocks_due_coherence",
        "sla_clocks",
        "(status = 'ENDED') OR (due_at IS NOT NULL) OR status IN "
        "('RUNNING', 'PAUSED', 'CANCELLED')",
        schema=_SCHEMA,
    )
    op.drop_index("uq_sla_clocks_live_subject_kind", "sla_clocks", schema=_SCHEMA)
    op.create_index(
        "uq_sla_clocks_live_subject_kind",
        "sla_clocks",
        ["tenant_id", "subject_type", "subject_reference", "kind"],
        schema=_SCHEMA,
        unique=True,
        postgresql_where=sa.text("status IN ('RUNNING', 'PAUSED')"),
    )
    op.create_unique_constraint(
        "uq_sla_clocks_subject_round",
        "sla_clocks",
        ["tenant_id", "subject_type", "subject_reference", "kind", "round"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_sla_clocks_next_check",
        "sla_clocks",
        ["tenant_id", "next_check_at"],
        schema=_SCHEMA,
        postgresql_where=sa.text(
            "next_check_at IS NOT NULL AND status IN ('RUNNING', 'PAUSED')"
        ),
    )


def _refuse(sql: str, why: str) -> None:
    if op.get_bind().execute(sa.text(sql)).scalar():
        raise RuntimeError(f"cannot downgrade ro_0002: {why}")


def downgrade() -> None:
    # FORCE row security would show a restricted table owner no rows when the
    # tenant setting is unset, and the checks and backfills below would read
    # "empty". With row_security off Postgres errors instead, so they fail
    # closed.
    op.get_bind().execute(
        sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)")
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_sla.sla_clocks WHERE round > 1 "
        "OR status = 'ENDED' OR due_at IS NULL OR target_id IS NULL)",
        "clocks exist that have rounds, no target or no due time",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_sla.sla_targets WHERE no_target "
        "OR NOT active OR match_kind IN ('subcategory', 'category', 'team'))",
        "targets exist that the first shape cannot hold",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_sla.sla_clock_pauses "
        f"WHERE reason NOT IN ({_values(_OLD_PAUSE_REASONS)}))",
        "waits exist with a reason the first shape cannot hold",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_sla.sla_policy_stops)",
        "stops exist; remove them first",
    )
    _refuse(
        "SELECT EXISTS (SELECT 1 FROM mod_sla.sla_policies WHERE warning_seconds "
        "IS NOT NULL OR measure_without_target OR retarget_on_change OR "
        "first_response_enabled OR typed_due_past_counts OR version <> 1 OR match_order <> "
        f"'{_DEFAULT_ORDER}'::jsonb)",
        "policies hold saved settings (a warning, order or switches); reset them first",
    )

    op.drop_index("ix_sla_clocks_next_check", "sla_clocks", schema=_SCHEMA)
    op.drop_constraint(
        "uq_sla_clocks_subject_round", "sla_clocks", schema=_SCHEMA, type_="unique"
    )
    op.drop_index("uq_sla_clocks_live_subject_kind", "sla_clocks", schema=_SCHEMA)
    op.create_index(
        "uq_sla_clocks_live_subject_kind",
        "sla_clocks",
        ["tenant_id", "subject_reference", "kind"],
        schema=_SCHEMA,
        unique=True,
        postgresql_where=sa.text("status IN ('RUNNING', 'PAUSED')"),
    )
    for name in (
        "ck_sla_clocks_due_coherence",
        "ck_sla_clocks_round_positive",
        "ck_sla_clocks_due_source",
        "ck_sla_clocks_status",
    ):
        op.drop_constraint(name, "sla_clocks", schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        "ck_sla_clocks_status",
        "sla_clocks",
        f"status IN ({_values(_OLD_STATUSES)})",
        schema=_SCHEMA,
    )
    op.alter_column("sla_clocks", "due_at", nullable=False, schema=_SCHEMA)
    op.alter_column("sla_clocks", "target_id", nullable=False, schema=_SCHEMA)
    op.execute("DROP TRIGGER sla_clocks_no_truncate ON mod_sla.sla_clocks")
    op.execute("DROP FUNCTION mod_sla.refuse_clock_truncate()")
    op.execute("DROP TRIGGER sla_clocks_finished_no_delete ON mod_sla.sla_clocks")
    op.execute("DROP FUNCTION mod_sla.refuse_finished_clock_delete()")
    op.execute("DROP TRIGGER sla_clocks_finished_facts ON mod_sla.sla_clocks")
    op.execute("DROP FUNCTION mod_sla.refuse_finished_clock_facts()")
    op.execute("DROP TRIGGER sla_observations_no_truncate ON mod_sla.sla_observations")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION mod_sla.refuse_observation_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'response obligation observations are append-only'
                USING ERRCODE = '55000';
        END;
        $$;
        """
    )
    for name in (
        "facts_kept_at",
        "category_ref",
        "team_ref",
        "paused_carry_us",
        "wait_from",
        "due_set_by",
        "next_check_at",
        "due_revision",
        "warning_seconds",
        "target_seconds",
        "due_source",
        "round",
    ):
        op.drop_column("sla_clocks", name, schema=_SCHEMA)

    op.drop_constraint(
        "uq_sla_observations_clock_kind_revision",
        "sla_observations",
        schema=_SCHEMA,
        type_="unique",
    )
    op.drop_column("sla_observations", "due_revision", schema=_SCHEMA)

    op.drop_column("sla_clock_pauses", "resumed_by_settlement", schema=_SCHEMA)
    op.alter_column(
        "sla_clock_pauses",
        "reason",
        type_=sa.String(30),
        existing_type=sa.String(130),
        existing_nullable=False,
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_sla_clock_pauses_reason",
        "sla_clock_pauses",
        f"reason IN ({_values(_OLD_PAUSE_REASONS)})",
        schema=_SCHEMA,
    )

    op.drop_index("uq_sla_targets_live_match", "sla_targets", schema=_SCHEMA)
    op.drop_constraint(
        "ck_sla_targets_match_kind", "sla_targets", schema=_SCHEMA, type_="check"
    )
    op.drop_constraint(
        "ck_sla_targets_target_or_none", "sla_targets", schema=_SCHEMA, type_="check"
    )
    op.alter_column("sla_targets", "target_seconds", nullable=False, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_sla_targets_target_positive",
        "sla_targets",
        "target_seconds > 0",
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_sla_targets_default_per_kind",
        "sla_targets",
        ["tenant_id", "policy_id", "kind"],
        schema=_SCHEMA,
        unique=True,
        postgresql_where=sa.text("priority IS NULL"),
    )
    op.create_unique_constraint(
        "uq_sla_targets_tenant_policy_kind_priority",
        "sla_targets",
        ["tenant_id", "policy_id", "kind", "priority"],
        schema=_SCHEMA,
    )
    for name in ("no_target", "match_ref", "match_kind", "list_code"):
        op.drop_column("sla_targets", name, schema=_SCHEMA)

    op.drop_table("sla_policy_stops", schema=_SCHEMA)

    op.drop_constraint(
        "ck_sla_policies_warning_positive",
        "sla_policies",
        schema=_SCHEMA,
        type_="check",
    )
    for name in (
        "version",
        "typed_due_past_counts",
        "first_response_enabled",
        "retarget_on_change",
        "measure_without_target",
        "warning_seconds",
        "match_order",
    ):
        op.drop_column("sla_policies", name, schema=_SCHEMA)

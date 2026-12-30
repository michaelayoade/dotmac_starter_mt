"""Assignment rules, team members' availability and weight, decisions.

Revision ID: wf_0002_assignment_rules
Revises: wf_0001_workforce
Create Date: 2026-12-20

Only adds: new columns are empty-able or carry a server default, so a writer
that does not know them (an importer writing the tables directly) keeps working.
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "wf_0002_assignment_rules"
down_revision = "wf_0001_workforce"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "idempotency_ledger.v1",
)
depends_on = resolve_depends_on(REQUIRES)
_SCHEMA = "mod_workforce"
_NEW_TABLES = (
    "assignment_settings",
    "assignment_rules",
    "assignment_rule_people",
    "assignment_rule_turns",
    "assignment_decisions",
    "assignment_outcomes",
)


def _base() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
    )


def _timestamps() -> tuple[sa.Column[datetime], sa.Column[datetime]]:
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


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"],
        ["public.tenants.id"],
        ondelete="CASCADE",
        name=f"fk_{table}_tenant",
    )


def _rule_fk(table: str, *, cascade: bool) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "rule_id"],
        [f"{_SCHEMA}.assignment_rules.tenant_id", f"{_SCHEMA}.assignment_rules.id"],
        ondelete="CASCADE" if cascade else None,
        name=f"fk_{table}_tenant_rule",
    )


def _decision_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "decision_id"],
        [
            f"{_SCHEMA}.assignment_decisions.tenant_id",
            f"{_SCHEMA}.assignment_decisions.id",
        ],
        name=f"fk_{table}_tenant_decision",
    )


def _json(name: str, default: str | None, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        postgresql.JSONB(),
        nullable=nullable,
        server_default=sa.text(f"'{default}'::jsonb") if default else None,
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    # -- new columns on the old tables (empty-able or defaulted) -------------
    op.add_column(
        "workforce_teams",
        sa.Column("description", sa.Text(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "workforce_teams",
        sa.Column("lead_reference", sa.String(160), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "workforce_teams",
        sa.Column(
            "auto_assign", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "workforce_teams",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        schema=_SCHEMA,
    )
    op.add_column(
        "team_memberships",
        sa.Column("role", sa.String(40), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "team_memberships",
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()),
        schema=_SCHEMA,
    )
    op.add_column(
        "team_memberships",
        sa.Column("weight", sa.Integer(), nullable=False, server_default="1"),
        schema=_SCHEMA,
    )
    op.add_column(
        "team_memberships",
        sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_team_memberships_weight",
        "team_memberships",
        "weight BETWEEN 0 AND 100",
        schema=_SCHEMA,
    )

    # -- new tables ----------------------------------------------------------
    op.create_table(
        "assignment_settings",
        *_base(),
        sa.Column("subject_type", sa.String(60), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("apply", sa.String(10), nullable=False, server_default="first"),
        sa.Column("max_open", sa.Integer(), nullable=True),
        _json("rerun_facts", "[]"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *_timestamps(),
        _tenant_fk("assignment_settings"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_assignment_settings_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "subject_type", name="uq_assignment_settings_tenant_subject"
        ),
        sa.CheckConstraint(
            "apply IN ('first', 'all')", name="ck_assignment_settings_apply"
        ),
        sa.CheckConstraint(
            "max_open IS NULL OR max_open >= 0", name="ck_assignment_settings_max_open"
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "assignment_rules",
        *_base(),
        sa.Column("name", sa.String(160), nullable=False),
        _json("subject_types", "[]"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        _json("conditions", "[]"),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("strategy", sa.String(20), nullable=False),
        sa.Column(
            "everyone_on_team", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "clear_earlier", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("max_open", sa.Integer(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("pick_role", sa.String(40), nullable=True),
        *_timestamps(),
        _tenant_fk("assignment_rules"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_assignment_rules_tenant_id_id"),
        sa.CheckConstraint(
            "strategy IN ('team_only', 'direct', 'round_robin', 'least_loaded')",
            name="ck_assignment_rules_strategy",
        ),
        sa.CheckConstraint(
            "max_open IS NULL OR max_open >= 0", name="ck_assignment_rules_max_open"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_assignment_rules_tenant_order",
        "assignment_rules",
        ["tenant_id", "active", "priority", "created_at"],
        schema=_SCHEMA,
    )
    op.create_table(
        "assignment_rule_people",
        *_base(),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        *_timestamps(),
        _tenant_fk("assignment_rule_people"),
        _rule_fk("assignment_rule_people", cascade=True),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_assignment_rule_people_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "rule_id",
            "role",
            "person_id",
            name="uq_assignment_rule_people_rule_role_person",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "assignment_rule_turns",
        *_base(),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("last_person_id", sa.Uuid(), nullable=True),
        sa.Column("given", sa.Integer(), nullable=False, server_default="0"),
        *_timestamps(),
        _tenant_fk("assignment_rule_turns"),
        _rule_fk("assignment_rule_turns", cascade=True),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_assignment_rule_turns_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "rule_id", name="uq_assignment_rule_turns_tenant_rule"
        ),
        sa.CheckConstraint("given >= 0", name="ck_assignment_rule_turns_given"),
        schema=_SCHEMA,
    )
    op.create_table(
        "assignment_decisions",
        *_base(),
        sa.Column("subject_type", sa.String(60), nullable=False),
        sa.Column("subject_reference", sa.String(180), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=True),
        sa.Column("rule_version", sa.Integer(), nullable=True),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        _json("people", None),
        _json("candidates", None),
        _json("trace", "[]"),
        # Plain JSON, not JSONB: the facts are kept as sent, in the order sent.
        sa.Column("facts", postgresql.JSON(), nullable=False),
        _json("rules", "[]"),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_reference", sa.String(160), nullable=True),
        *_timestamps(),
        _tenant_fk("assignment_decisions"),
        _rule_fk("assignment_decisions", cascade=False),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_assignment_decisions_tenant_id_id"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_assignment_decisions_tenant_subject",
        "assignment_decisions",
        ["tenant_id", "subject_type", "subject_reference", "at"],
        schema=_SCHEMA,
    )
    op.create_table(
        "assignment_outcomes",
        *_base(),
        sa.Column("decision_id", sa.Uuid(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=True),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        _tenant_fk("assignment_outcomes"),
        _decision_fk("assignment_outcomes"),
        sa.CheckConstraint(
            "(person_id IS NULL) <> (team_id IS NULL)",
            name="ck_assignment_outcomes_one_subject",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_assignment_outcomes_tenant_id_id"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_assignment_outcomes_tenant_decision",
        "assignment_outcomes",
        ["tenant_id", "decision_id", "at"],
        schema=_SCHEMA,
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_settings ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_settings FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY assignment_settings_tenant_isolation ON mod_workforce.assignment_settings "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_workforce.assignment_settings TO app_user;"
    )
    op.execute("ALTER TABLE mod_workforce.assignment_rules ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_workforce.assignment_rules FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY assignment_rules_tenant_isolation ON mod_workforce.assignment_rules "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_workforce.assignment_rules TO app_user;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_rule_people ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_rule_people FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY assignment_rule_people_tenant_isolation ON mod_workforce.assignment_rule_people "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_workforce.assignment_rule_people TO app_user;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_rule_turns ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_rule_turns FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY assignment_rule_turns_tenant_isolation ON mod_workforce.assignment_rule_turns "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_workforce.assignment_rule_turns TO app_user;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_decisions ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_decisions FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY assignment_decisions_tenant_isolation ON mod_workforce.assignment_decisions "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT ON mod_workforce.assignment_decisions TO app_user;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_outcomes ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_workforce.assignment_outcomes FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY assignment_outcomes_tenant_isolation ON mod_workforce.assignment_outcomes "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute("GRANT SELECT, INSERT ON mod_workforce.assignment_outcomes TO app_user;")
    # Append-only for every role, the owner included. The one way through is a
    # tenant being removed: the cascade deletes run nested inside the foreign
    # key's own trigger, and by then the tenant row itself is gone. TRUNCATE is
    # refused.
    op.execute(
        """
        CREATE FUNCTION mod_workforce.refuse_outcome_change() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
               AND NOT EXISTS (
                   SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id
               ) THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'assignment outcomes are append-only'
                USING ERRCODE = 'insufficient_privilege';
        END
        $fn$;
        """
    )
    op.execute(
        "CREATE TRIGGER assignment_outcomes_append_only "
        "BEFORE UPDATE OR DELETE ON mod_workforce.assignment_outcomes "
        "FOR EACH ROW EXECUTE FUNCTION mod_workforce.refuse_outcome_change();"
    )
    op.execute(
        "CREATE TRIGGER assignment_outcomes_no_truncate "
        "BEFORE TRUNCATE ON mod_workforce.assignment_outcomes "
        "FOR EACH STATEMENT EXECUTE FUNCTION mod_workforce.refuse_outcome_change();"
    )
    # Decisions are append-only in the same way, with the same one way through.
    op.execute(
        """
        CREATE FUNCTION mod_workforce.refuse_decision_change() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
               AND NOT EXISTS (
                   SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id
               ) THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'assignment decisions are append-only'
                USING ERRCODE = 'insufficient_privilege';
        END
        $fn$;
        """
    )
    op.execute(
        "CREATE TRIGGER assignment_decisions_append_only "
        "BEFORE UPDATE OR DELETE ON mod_workforce.assignment_decisions "
        "FOR EACH ROW EXECUTE FUNCTION mod_workforce.refuse_decision_change();"
    )
    op.execute(
        "CREATE TRIGGER assignment_decisions_no_truncate "
        "BEFORE TRUNCATE ON mod_workforce.assignment_decisions "
        "FOR EACH STATEMENT EXECUTE FUNCTION mod_workforce.refuse_decision_change();"
    )


def downgrade() -> None:
    bind = op.get_bind()
    # FORCE row security filters a table owner without BYPASSRLS to zero rows
    # when no tenant is set, so the probe below would read "empty". With
    # row_security off Postgres errors instead, and the probe fails closed.
    bind.execute(sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)"))
    for table, probe in (
        (
            "assignment_rules",
            "SELECT EXISTS (SELECT 1 FROM mod_workforce.assignment_rules)",
        ),
        (
            "assignment_decisions",
            "SELECT EXISTS (SELECT 1 FROM mod_workforce.assignment_decisions)",
        ),
        (
            "assignment_outcomes",
            "SELECT EXISTS (SELECT 1 FROM mod_workforce.assignment_outcomes)",
        ),
        (
            "assignment_settings",
            "SELECT EXISTS (SELECT 1 FROM mod_workforce.assignment_settings)",
        ),
    ):
        if bind.scalar(sa.text(probe)):
            raise RuntimeError(f"cannot downgrade wf_0002: {table} holds rows")
    for table in reversed(_NEW_TABLES):
        op.drop_table(table, schema=_SCHEMA)
    op.execute("DROP FUNCTION IF EXISTS mod_workforce.refuse_outcome_change();")
    op.execute("DROP FUNCTION IF EXISTS mod_workforce.refuse_decision_change();")
    op.drop_constraint(
        "ck_team_memberships_weight", "team_memberships", schema=_SCHEMA, type_="check"
    )
    for column in ("left_at", "weight", "available", "role"):
        op.drop_column("team_memberships", column, schema=_SCHEMA)
    for column in ("version", "auto_assign", "lead_reference", "description"):
        op.drop_column("workforce_teams", column, schema=_SCHEMA)

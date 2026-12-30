"""General layer: reports, recipients, profiles, mappings, runs and stored rows.

Every table: tenant_id not null, UNIQUE (tenant_id, id), links by (tenant_id, x),
row security enabled AND forced. Published profile content and the rows of a
run that left draft are protected by trigger, not only by grants.

Revision ID: rp_0001_reports
Revises: (lineage root)
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "rp_0001_reports"
down_revision = None
branch_labels = ("reporting",)
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)
S = "mod_reporting"

_COMMON = """
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
"""

TABLES = (
    "reports",
    "report_recipients",
    "report_profiles",
    "report_mappings",
    "report_runs",
    "report_rows",
)


def _fk(table: str, name: str, column: str, target: str, ondelete: str) -> str:
    return (
        f"ALTER TABLE {S}.{table} ADD CONSTRAINT {name} FOREIGN KEY (tenant_id, {column}) "
        f"REFERENCES {S}.{target} (tenant_id, id) ON DELETE {ondelete}"
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {S}")
    op.execute(f"GRANT USAGE ON SCHEMA {S} TO app_user, app_admin")

    op.execute(f"""CREATE TABLE {S}.reports ({_COMMON}
        code varchar(80) NOT NULL,
        title varchar(200) NOT NULL,
        source_kind varchar(60) NOT NULL,
        period varchar(10) NOT NULL,
        timezone varchar(64) NOT NULL,
        period_field varchar(60) NOT NULL DEFAULT 'opened_at',
        first_period date NOT NULL,
        due_after_days smallint NOT NULL DEFAULT 1,
        due_time varchar(5) NOT NULL DEFAULT '08:00',
        active boolean NOT NULL DEFAULT false,
        auto_finalize boolean NOT NULL DEFAULT false,
        deliver_on_finalize boolean NOT NULL DEFAULT false,
        allow_empty boolean NOT NULL DEFAULT false,
        sender_key varchar(80),
        subject varchar(200),
        body text,
        file_name varchar(200) NOT NULL,
        keep_months integer,
        week_starts_on smallint NOT NULL DEFAULT 0,
        permission_code varchar(120),
        source_filters jsonb NOT NULL DEFAULT '{{}}',
        version integer NOT NULL DEFAULT 1,
        CONSTRAINT uq_reports_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_reports_code UNIQUE (tenant_id, code),
        CONSTRAINT ck_reports_period CHECK (period IN ('week','month','quarter')),
        CONSTRAINT ck_reports_due CHECK (due_after_days BETWEEN 0 AND 60 AND due_time ~ '^[0-2][0-9]:[0-5][0-9]$'),
        CONSTRAINT ck_reports_weekday CHECK (week_starts_on BETWEEN 0 AND 6),
        CONSTRAINT ck_reports_keep CHECK (keep_months IS NULL OR keep_months > 0)
    )""")
    op.execute(f"""CREATE TABLE {S}.report_recipients ({_COMMON}
        report_id uuid NOT NULL,
        part varchar(3) NOT NULL,
        address varchar(320) NOT NULL,
        position integer NOT NULL,
        CONSTRAINT uq_report_recipients_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_report_recipients_address UNIQUE (tenant_id, report_id, address),
        CONSTRAINT ck_report_recipients_part CHECK (part IN ('to','cc','bcc'))
    )""")
    op.execute(
        _fk(
            "report_recipients",
            "fk_report_recipients_report",
            "report_id",
            "reports",
            "CASCADE",
        )
    )
    op.execute(f"""CREATE TABLE {S}.report_profiles ({_COMMON}
        report_id uuid NOT NULL,
        revision integer NOT NULL DEFAULT 1,
        state varchar(12) NOT NULL DEFAULT 'draft',
        effective_from date,
        layout jsonb NOT NULL DEFAULT '{{}}',
        options jsonb NOT NULL DEFAULT '{{}}',
        places jsonb NOT NULL DEFAULT '{{}}',
        checks jsonb NOT NULL DEFAULT '[]',
        date_style varchar(40) NOT NULL DEFAULT '',
        preview_period date,
        preview_digest varchar(64),
        published_at timestamptz,
        published_by varchar(320),
        command_key varchar(80),
        CONSTRAINT uq_report_profiles_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_report_profiles_effective UNIQUE (tenant_id, report_id, effective_from),
        CONSTRAINT uq_report_profiles_key UNIQUE (tenant_id, command_key),
        CONSTRAINT ck_report_profiles_state CHECK (state IN ('draft','published')),
        CONSTRAINT ck_report_profiles_published CHECK (state = 'draft' OR (
            effective_from IS NOT NULL AND preview_period IS NOT NULL
            AND preview_digest IS NOT NULL AND published_at IS NOT NULL AND published_by IS NOT NULL))
    )""")
    op.execute(
        _fk(
            "report_profiles",
            "fk_report_profiles_report",
            "report_id",
            "reports",
            "RESTRICT",
        )
    )
    op.execute(f"""CREATE TABLE {S}.report_mappings ({_COMMON}
        profile_id uuid NOT NULL,
        kind varchar(40) NOT NULL,
        source_value varchar(180) NOT NULL,
        target varchar(180) NOT NULL,
        CONSTRAINT uq_report_mappings_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_report_mappings_value UNIQUE (tenant_id, profile_id, kind, source_value)
    )""")
    op.execute(
        _fk(
            "report_mappings",
            "fk_report_mappings_profile",
            "profile_id",
            "report_profiles",
            "CASCADE",
        )
    )
    op.execute(f"""CREATE TABLE {S}.report_runs ({_COMMON}
        report_id uuid NOT NULL,
        profile_id uuid NOT NULL,
        period_start date NOT NULL,
        period_end date NOT NULL,
        subject_key varchar(120) NOT NULL DEFAULT '',
        revision integer NOT NULL DEFAULT 1,
        state varchar(12) NOT NULL DEFAULT 'draft',
        origin varchar(14) NOT NULL DEFAULT 'live',
        row_count integer NOT NULL DEFAULT 0,
        blocked_count integer NOT NULL DEFAULT 0,
        prepared_at timestamptz NOT NULL,
        finalized_at timestamptz,
        file_name varchar(200),
        file_ref varchar(240),
        file_sha256 varchar(64),
        file_size bigint,
        file_purged_at timestamptz,
        delivery_ref varchar(240),
        delivered_to jsonb,
        last_problem varchar(120),
        version integer NOT NULL DEFAULT 1,
        CONSTRAINT uq_report_runs_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_report_runs_period UNIQUE (tenant_id, report_id, period_start, subject_key, revision),
        CONSTRAINT ck_report_runs_state CHECK (state IN ('draft','final','discarded')),
        CONSTRAINT ck_report_runs_origin CHECK (origin IN ('live','imported','rebuilt')),
        CONSTRAINT ck_report_runs_period CHECK (period_end >= period_start),
        CONSTRAINT ck_report_runs_final CHECK (state <> 'final' OR (
            finalized_at IS NOT NULL AND (file_ref IS NOT NULL OR file_purged_at IS NOT NULL) AND file_sha256 IS NOT NULL
            AND file_size IS NOT NULL AND file_name IS NOT NULL))
    )""")
    op.execute(
        _fk("report_runs", "fk_report_runs_report", "report_id", "reports", "RESTRICT")
    )
    op.execute(
        _fk(
            "report_runs",
            "fk_report_runs_profile",
            "profile_id",
            "report_profiles",
            "RESTRICT",
        )
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_report_runs_one_draft ON {S}.report_runs "
        "(tenant_id, report_id, period_start, subject_key) WHERE state = 'draft'"
    )
    op.execute(f"""CREATE TABLE {S}.report_rows ({_COMMON}
        run_id uuid NOT NULL,
        position integer NOT NULL,
        source_ref varchar(180) NOT NULL,
        source_number varchar(80),
        inputs jsonb NOT NULL,
        file_values jsonb NOT NULL,
        problems jsonb NOT NULL DEFAULT '[]',
        purged_at timestamptz,
        CONSTRAINT uq_report_rows_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_report_rows_ref UNIQUE (tenant_id, run_id, source_ref),
        CONSTRAINT uq_report_rows_position UNIQUE (tenant_id, run_id, position)
    )""")
    op.execute(
        _fk("report_rows", "fk_report_rows_run", "run_id", "report_runs", "CASCADE")
    )

    # --- triggers: final content is protected by the database itself ---------
    op.execute(f"""
    CREATE FUNCTION {S}.rp_refuse_published_profile() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF OLD.state = 'published' THEN RAISE EXCEPTION 'a published profile cannot change'; END IF;
            RETURN OLD;
        END IF;
        IF OLD.state = 'published' THEN RAISE EXCEPTION 'a published profile cannot change'; END IF;
        RETURN NEW;
    END $$""")
    op.execute(
        f"CREATE TRIGGER rp_profile_frozen BEFORE UPDATE OR DELETE ON {S}.report_profiles "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_refuse_published_profile()"
    )
    # Children of a profile (any table with profile_id, this layer or the next).
    op.execute(f"""
    CREATE FUNCTION {S}.rp_refuse_published_child() RETURNS trigger LANGUAGE plpgsql
    SECURITY INVOKER AS $$
    DECLARE pid uuid; st text;
    BEGIN
        IF TG_OP = 'DELETE' THEN pid := OLD.profile_id; ELSE pid := NEW.profile_id; END IF;
        SELECT state INTO st FROM {S}.report_profiles WHERE id = pid;
        IF st = 'published' THEN RAISE EXCEPTION 'a published profile cannot change'; END IF;
        IF TG_OP = 'UPDATE' AND OLD.profile_id <> NEW.profile_id THEN
            SELECT state INTO st FROM {S}.report_profiles WHERE id = OLD.profile_id;
            IF st = 'published' THEN RAISE EXCEPTION 'a published profile cannot change'; END IF;
        END IF;
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END $$""")
    op.execute(
        f"CREATE TRIGGER rp_mapping_frozen BEFORE INSERT OR UPDATE OR DELETE ON {S}.report_mappings "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_refuse_published_child()"
    )
    # Rows (any table with run_id) belong to a draft run only.
    op.execute(f"""
    CREATE FUNCTION {S}.rp_refuse_final_rows() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE rid uuid; st text;
    BEGIN
        IF TG_OP = 'DELETE' THEN rid := OLD.run_id; ELSE rid := NEW.run_id; END IF;
        SELECT state INTO st FROM {S}.report_runs WHERE id = rid;
        IF st IS DISTINCT FROM 'draft' THEN RAISE EXCEPTION 'the rows of a run that left draft cannot change'; END IF;
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END $$""")
    # Stored rows: after the run leaves draft the only change allowed is the one-way
    # scrub of personal values (purged_at set, identity and counts untouched).
    # The scrub of personal values is allowed only once the report's keep_months
    # have passed since the period's end, and never when keep_months is empty.
    op.execute(f"""
    CREATE FUNCTION {S}.rp_retention_passed(rid uuid) RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT EXISTS (
            SELECT 1 FROM {S}.report_runs ru JOIN {S}.reports r ON r.id = ru.report_id
            WHERE ru.id = rid AND r.keep_months IS NOT NULL
              AND ru.period_end + make_interval(months => r.keep_months) < current_date)
    $$""")
    op.execute(f"""
    CREATE FUNCTION {S}.rp_guard_rows() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE rid uuid; st text;
    BEGIN
        IF TG_OP = 'DELETE' THEN rid := OLD.run_id; ELSE rid := NEW.run_id; END IF;
        SELECT state INTO st FROM {S}.report_runs WHERE id = rid;
        IF st IS NOT DISTINCT FROM 'draft' THEN
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END IF;
        IF TG_OP = 'UPDATE' AND OLD.purged_at IS NULL AND NEW.purged_at IS NOT NULL
           AND {S}.rp_retention_passed(NEW.run_id)
           AND NEW.run_id = OLD.run_id AND NEW.position = OLD.position AND NEW.source_ref = OLD.source_ref
           AND NEW.source_number IS NOT DISTINCT FROM OLD.source_number AND NEW.problems = OLD.problems
           AND NEW.inputs = '{{}}'::jsonb
           AND (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(NEW.file_values) k)
               IS NOT DISTINCT FROM (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(OLD.file_values) k)
           AND NOT EXISTS (
               SELECT 1 FROM jsonb_each_text(NEW.file_values) n
               WHERE n.value <> '' AND n.value IS DISTINCT FROM OLD.file_values ->> n.key) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'the rows of a run that left draft cannot change';
    END $$""")
    op.execute(
        f"CREATE TRIGGER rp_rows_frozen BEFORE INSERT OR UPDATE OR DELETE ON {S}.report_rows "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_guard_rows()"
    )
    op.execute(f"""
    CREATE FUNCTION {S}.rp_guard_run() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF OLD.state <> 'draft' THEN RAISE EXCEPTION 'a run that left draft cannot be deleted'; END IF;
            RETURN OLD;
        END IF;
        IF OLD.state <> 'draft' THEN
            IF NEW.state <> OLD.state OR NEW.report_id <> OLD.report_id OR NEW.profile_id <> OLD.profile_id
               OR NEW.period_start <> OLD.period_start OR NEW.period_end <> OLD.period_end
               OR NEW.revision <> OLD.revision OR NEW.origin <> OLD.origin OR NEW.subject_key <> OLD.subject_key
               OR NEW.row_count <> OLD.row_count OR NEW.blocked_count <> OLD.blocked_count
               OR NEW.prepared_at <> OLD.prepared_at
               OR NEW.finalized_at IS DISTINCT FROM OLD.finalized_at
               OR NEW.file_name IS DISTINCT FROM OLD.file_name
               OR (NEW.file_ref IS DISTINCT FROM OLD.file_ref
                   AND NOT (OLD.file_purged_at IS NULL AND NEW.file_purged_at IS NOT NULL AND NEW.file_ref IS NULL))
               OR (NEW.file_purged_at IS DISTINCT FROM OLD.file_purged_at AND OLD.file_purged_at IS NOT NULL)
               OR (OLD.file_purged_at IS NULL AND NEW.file_purged_at IS NOT NULL AND NOT {S}.rp_retention_passed(OLD.id))
               OR (OLD.delivery_ref IS NOT NULL AND NEW.delivery_ref IS DISTINCT FROM OLD.delivery_ref)
               OR (OLD.delivered_to IS NOT NULL AND NEW.delivered_to IS DISTINCT FROM OLD.delivered_to)
               OR (OLD.delivery_ref IS NULL AND NEW.delivery_ref IS NOT NULL AND NEW.delivered_to IS NULL AND NEW.origin = 'live')
               OR NEW.file_sha256 IS DISTINCT FROM OLD.file_sha256 OR NEW.file_size IS DISTINCT FROM OLD.file_size THEN
                RAISE EXCEPTION 'a run that left draft cannot change';
            END IF;
        END IF;
        RETURN NEW;
    END $$""")
    op.execute(
        f"CREATE TRIGGER rp_run_guard BEFORE UPDATE OR DELETE ON {S}.report_runs "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_guard_run()"
    )

    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {S}.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id())"
        )
    grants = {
        "reports": "SELECT, INSERT, UPDATE",
        "report_recipients": "SELECT, INSERT, UPDATE, DELETE",
        "report_profiles": "SELECT, INSERT, UPDATE",
        "report_mappings": "SELECT, INSERT, UPDATE, DELETE",
        "report_runs": "SELECT, INSERT, UPDATE",
        "report_rows": "SELECT, INSERT, DELETE",
    }
    for table, rights in grants.items():
        op.execute(f"GRANT {rights} ON {S}.{table} TO app_user, app_admin")
    op.execute(
        f"GRANT UPDATE (inputs, file_values, purged_at, updated_at) ON {S}.report_rows TO app_user, app_admin"
    )


def _refuse_while_data(tables) -> None:
    """A downgrade drops the tables, so it refuses while any of them holds a row.
    Row security is switched off for the count only; the migration is one
    transaction, so a refusal also undoes that."""
    for table in tables:
        op.execute(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    bind = op.get_bind()
    for table in tables:
        if bind.exec_driver_sql(f"SELECT EXISTS (SELECT 1 FROM {S}.{table})").scalar():
            raise RuntimeError(
                f"refusing to downgrade: {S}.{table} still holds rows; export them first"
            )


def downgrade() -> None:
    _refuse_while_data(TABLES)
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {S}.{table} CASCADE")
    for fn in (
        "rp_guard_run",
        "rp_guard_rows",
        "rp_retention_passed",
        "rp_refuse_final_rows",
        "rp_refuse_published_child",
        "rp_refuse_published_profile",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {S}.{fn}()")
    op.execute(f"DROP SCHEMA IF EXISTS {S}")

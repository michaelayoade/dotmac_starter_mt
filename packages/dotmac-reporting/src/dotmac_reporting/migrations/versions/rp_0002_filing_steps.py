"""Optional steps: classification, a person's review of a row, sign-off,
submission, acknowledgement and corrected versions of a filed period.

Own tables. The general layer does not know them. Forced row security on every
table; reviews and acknowledgements are append-only; a signed filing's content
cannot change, by trigger.

Revision ID: rp_0002_filing_steps
Revises: rp_0001_reports
"""

from __future__ import annotations

from alembic import op

revision = "rp_0002_filing_steps"
down_revision = "rp_0001_reports"
branch_labels = None
depends_on = None
S = "mod_reporting"

_COMMON = """
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
"""
TABLES = (
    "classify_categories",
    "classify_words",
    "classify_reviews",
    "classify_row_classes",
    "filing_settings",
    "filing_corrections",
    "filing_runs",
    "filing_sections",
    "filing_acknowledgements",
)


def _fk(table: str, name: str, column: str, target: str, ondelete: str) -> None:
    op.execute(
        f"ALTER TABLE {S}.{table} ADD CONSTRAINT {name} FOREIGN KEY (tenant_id, {column}) "
        f"REFERENCES {S}.{target} (tenant_id, id) ON DELETE {ondelete}"
    )


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {S}.classify_categories ({_COMMON}
        profile_id uuid NOT NULL,
        parent_id uuid,
        code varchar(20) NOT NULL,
        name varchar(200) NOT NULL,
        label varchar(255) NOT NULL,
        description text,
        position integer NOT NULL,
        is_fallback boolean NOT NULL DEFAULT false,
        hours_mode varchar(10) NOT NULL,
        hours integer,
        CONSTRAINT uq_classify_categories_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_classify_categories_code UNIQUE (tenant_id, profile_id, code),
        CONSTRAINT ck_classify_categories_mode CHECK (hours_mode IN ('inherit','clock','custom')),
        CONSTRAINT ck_classify_categories_hours CHECK (
            (hours_mode = 'custom' AND hours BETWEEN 1 AND 8760) OR (hours_mode <> 'custom' AND hours IS NULL)),
        CONSTRAINT ck_classify_categories_top CHECK (parent_id IS NOT NULL OR hours_mode <> 'inherit')
    )""")
    _fk(
        "classify_categories",
        "fk_classify_categories_profile",
        "profile_id",
        "report_profiles",
        "CASCADE",
    )
    _fk(
        "classify_categories",
        "fk_classify_categories_parent",
        "parent_id",
        "classify_categories",
        "CASCADE",
    )
    op.execute(f"""CREATE TABLE {S}.classify_words ({_COMMON}
        profile_id uuid NOT NULL,
        parent_id uuid,
        category_id uuid NOT NULL,
        words varchar(200) NOT NULL,
        match varchar(10) NOT NULL DEFAULT 'contains',
        position integer NOT NULL,
        CONSTRAINT uq_classify_words_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT ck_classify_words_match CHECK (match IN ('contains','whole_word','equals'))
    )""")
    _fk(
        "classify_words",
        "fk_classify_words_profile",
        "profile_id",
        "report_profiles",
        "CASCADE",
    )
    _fk(
        "classify_words",
        "fk_classify_words_parent",
        "parent_id",
        "classify_categories",
        "CASCADE",
    )
    _fk(
        "classify_words",
        "fk_classify_words_category",
        "category_id",
        "classify_categories",
        "CASCADE",
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_classify_words_top ON {S}.classify_words (tenant_id, profile_id, position) "
        "WHERE parent_id IS NULL"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_classify_words_inner ON {S}.classify_words (tenant_id, parent_id, position) "
        "WHERE parent_id IS NOT NULL"
    )
    op.execute(f"""CREATE TABLE {S}.classify_reviews ({_COMMON}
        report_id uuid NOT NULL,
        source_ref varchar(180) NOT NULL,
        category_code varchar(20),
        subcategory_code varchar(20),
        facts jsonb NOT NULL DEFAULT '{{}}',
        note text,
        reviewed_by varchar(320) NOT NULL,
        reviewed_at timestamptz NOT NULL,
        replaced_at timestamptz,
        origin varchar(10) NOT NULL DEFAULT 'person',
        command_key varchar(80),
        purged_at timestamptz,
        CONSTRAINT uq_classify_reviews_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_classify_reviews_key UNIQUE (tenant_id, command_key),
        CONSTRAINT ck_classify_reviews_origin CHECK (origin IN ('person','import'))
    )""")
    _fk(
        "classify_reviews",
        "fk_classify_reviews_report",
        "report_id",
        "reports",
        "RESTRICT",
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_classify_reviews_current ON {S}.classify_reviews "
        "(tenant_id, report_id, source_ref) WHERE replaced_at IS NULL"
    )
    op.execute(f"""CREATE TABLE {S}.classify_row_classes ({_COMMON}
        run_id uuid NOT NULL,
        row_id uuid NOT NULL,
        category_code varchar(20),
        subcategory_code varchar(20),
        chosen_by varchar(10) NOT NULL,
        review_id uuid,
        within_target varchar(3),
        CONSTRAINT uq_classify_row_classes_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_classify_row_classes_row UNIQUE (tenant_id, row_id),
        CONSTRAINT ck_classify_row_classes_by CHECK (chosen_by IN ('review','mapping','words','fallback','recorded','none')),
        CONSTRAINT ck_classify_row_classes_target CHECK (within_target IS NULL OR within_target IN ('Yes','No'))
    )""")
    _fk(
        "classify_row_classes",
        "fk_classify_row_classes_run",
        "run_id",
        "report_runs",
        "CASCADE",
    )
    _fk(
        "classify_row_classes",
        "fk_classify_row_classes_row",
        "row_id",
        "report_rows",
        "CASCADE",
    )
    _fk(
        "classify_row_classes",
        "fk_classify_row_classes_review",
        "review_id",
        "classify_reviews",
        "RESTRICT",
    )
    op.execute(f"""CREATE TABLE {S}.filing_settings ({_COMMON}
        report_id uuid NOT NULL,
        obligation_code varchar(120) NOT NULL,
        title varchar(240) NOT NULL,
        auto_sign_off boolean NOT NULL DEFAULT false,
        submit_on_delivery boolean NOT NULL DEFAULT false,
        version integer NOT NULL DEFAULT 1,
        CONSTRAINT uq_filing_settings_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_filing_settings_report UNIQUE (tenant_id, report_id)
    )""")
    _fk(
        "filing_settings",
        "fk_filing_settings_report",
        "report_id",
        "reports",
        "RESTRICT",
    )
    op.execute(f"""CREATE TABLE {S}.filing_corrections ({_COMMON}
        run_id uuid NOT NULL,
        corrects_run_id uuid NOT NULL,
        reason text NOT NULL,
        started_by varchar(320) NOT NULL,
        started_at timestamptz NOT NULL,
        CONSTRAINT uq_filing_corrections_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_filing_corrections_run UNIQUE (tenant_id, run_id),
        CONSTRAINT ck_filing_corrections_reason CHECK (length(btrim(reason)) > 0)
    )""")
    _fk(
        "filing_corrections",
        "fk_filing_corrections_run",
        "run_id",
        "report_runs",
        "RESTRICT",
    )
    _fk(
        "filing_corrections",
        "fk_filing_corrections_corrects",
        "corrects_run_id",
        "report_runs",
        "RESTRICT",
    )
    op.execute(f"""CREATE TABLE {S}.filing_runs ({_COMMON}
        run_id uuid NOT NULL,
        report_id uuid NOT NULL,
        state varchar(12) NOT NULL DEFAULT 'signed_off',
        pack_digest varchar(64) NOT NULL,
        signed_off_at timestamptz NOT NULL,
        signed_off_by varchar(320) NOT NULL,
        corrects_run_id uuid,
        reason text,
        submission_ref varchar(240),
        submitted_at timestamptz,
        CONSTRAINT uq_filing_runs_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_filing_runs_run UNIQUE (tenant_id, run_id),
        CONSTRAINT uq_filing_runs_ref UNIQUE (tenant_id, submission_ref),
        CONSTRAINT ck_filing_runs_state CHECK (state IN ('signed_off','submitted','accepted','rejected')),
        CONSTRAINT ck_filing_runs_submitted CHECK (state = 'signed_off' OR (submission_ref IS NOT NULL AND submitted_at IS NOT NULL))
    )""")
    _fk("filing_runs", "fk_filing_runs_run", "run_id", "report_runs", "RESTRICT")
    _fk("filing_runs", "fk_filing_runs_report", "report_id", "reports", "RESTRICT")
    _fk(
        "filing_runs",
        "fk_filing_runs_corrects",
        "corrects_run_id",
        "report_runs",
        "RESTRICT",
    )
    op.execute(f"""CREATE TABLE {S}.filing_sections ({_COMMON}
        filing_run_id uuid NOT NULL,
        section_code varchar(120) NOT NULL,
        source_owner varchar(120) NOT NULL,
        state varchar(20) NOT NULL,
        evidence_ref varchar(240),
        evidence_digest varchar(64),
        unavailable_reason text,
        CONSTRAINT uq_filing_sections_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_filing_sections_code UNIQUE (tenant_id, filing_run_id, section_code),
        CONSTRAINT ck_filing_sections_state CHECK (
            (state = 'present' AND evidence_ref IS NOT NULL AND evidence_digest IS NOT NULL AND unavailable_reason IS NULL)
            OR (state = 'missing' AND evidence_ref IS NULL AND evidence_digest IS NULL AND unavailable_reason IS NOT NULL))
    )""")
    _fk(
        "filing_sections",
        "fk_filing_sections_run",
        "filing_run_id",
        "filing_runs",
        "RESTRICT",
    )
    op.execute(f"""CREATE TABLE {S}.filing_acknowledgements ({_COMMON}
        filing_run_id uuid NOT NULL,
        acknowledgement_key varchar(200) NOT NULL,
        outcome varchar(10) NOT NULL,
        acknowledged_at timestamptz NOT NULL,
        evidence_ref varchar(240) NOT NULL,
        CONSTRAINT uq_filing_acknowledgements_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_filing_acknowledgements_key UNIQUE (tenant_id, acknowledgement_key),
        CONSTRAINT ck_filing_acknowledgements_outcome CHECK (outcome IN ('accepted','rejected'))
    )""")
    _fk(
        "filing_acknowledgements",
        "fk_filing_acknowledgements_run",
        "filing_run_id",
        "filing_runs",
        "RESTRICT",
    )

    # --- triggers -----------------------------------------------------------
    for table in ("classify_categories", "classify_words"):
        op.execute(
            f"CREATE TRIGGER rp_{table}_frozen BEFORE INSERT OR UPDATE OR DELETE ON {S}.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_refuse_published_child()"
        )
    op.execute(
        f"CREATE TRIGGER rp_class_rows_frozen BEFORE INSERT OR UPDATE OR DELETE ON {S}.classify_row_classes "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_refuse_final_rows()"
    )
    op.execute(f"""
    CREATE FUNCTION {S}.rp_review_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'a review is never deleted'; END IF;
        -- the one-way scrub of personal values: facts and note emptied, nothing else moves
        IF OLD.purged_at IS NULL AND NEW.purged_at IS NOT NULL AND NEW.facts = '{{}}'::jsonb AND NEW.note IS NULL
           AND EXISTS (SELECT 1 FROM {S}.reports r WHERE r.id = OLD.report_id AND r.keep_months IS NOT NULL
                       AND OLD.reviewed_at::date + make_interval(months => r.keep_months) < current_date)
           AND (to_jsonb(NEW) - 'facts' - 'note' - 'purged_at' - 'updated_at')
               = (to_jsonb(OLD) - 'facts' - 'note' - 'purged_at' - 'updated_at') THEN
            RETURN NEW;
        END IF;
        IF OLD.replaced_at IS NOT NULL OR NEW.replaced_at IS NULL
           OR (to_jsonb(NEW) - 'replaced_at' - 'updated_at') <> (to_jsonb(OLD) - 'replaced_at' - 'updated_at') THEN
            RAISE EXCEPTION 'a review is never overwritten; add a new one';
        END IF;
        RETURN NEW;
    END $$""")
    op.execute(
        f"CREATE TRIGGER rp_review_guard BEFORE UPDATE OR DELETE ON {S}.classify_reviews "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_review_append_only()"
    )
    op.execute(f"""
    CREATE FUNCTION {S}.rp_filing_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE st text;
    BEGIN
        IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'a filing is never deleted'; END IF;
        IF TG_OP = 'INSERT' THEN
            SELECT state INTO st FROM {S}.report_runs WHERE id = NEW.run_id;
            IF st IS DISTINCT FROM 'final' THEN RAISE EXCEPTION 'only a final run can be signed off'; END IF;
            IF NEW.state IN ('accepted','rejected') AND NOT EXISTS (
                SELECT 1 FROM {S}.report_runs WHERE id = NEW.run_id AND origin <> 'live') THEN
                RAISE EXCEPTION 'a filing starts as signed off';
            END IF;
            RETURN NEW;
        END IF;
        IF NEW.run_id <> OLD.run_id OR NEW.report_id <> OLD.report_id OR NEW.pack_digest <> OLD.pack_digest
           OR NEW.signed_off_at <> OLD.signed_off_at OR NEW.signed_off_by <> OLD.signed_off_by
           OR NEW.corrects_run_id IS DISTINCT FROM OLD.corrects_run_id OR NEW.reason IS DISTINCT FROM OLD.reason THEN
            RAISE EXCEPTION 'a signed filing cannot change';
        END IF;
        IF OLD.state IN ('accepted','rejected') THEN RAISE EXCEPTION 'a closed filing cannot change'; END IF;
        IF (CASE NEW.state WHEN 'signed_off' THEN 0 WHEN 'submitted' THEN 1 ELSE 2 END)
           < (CASE OLD.state WHEN 'signed_off' THEN 0 WHEN 'submitted' THEN 1 ELSE 2 END) THEN
            RAISE EXCEPTION 'a filing only moves forward';
        END IF;
        IF NEW.state IN ('accepted','rejected') AND NEW.state IS DISTINCT FROM OLD.state AND NOT EXISTS (
            SELECT 1 FROM {S}.filing_acknowledgements a
            WHERE a.filing_run_id = NEW.id AND a.outcome = NEW.state) THEN
            RAISE EXCEPTION 'accepted or rejected needs an acknowledgement';
        END IF;
        IF OLD.submitted_at IS NOT NULL AND NEW.submitted_at IS DISTINCT FROM OLD.submitted_at THEN
            RAISE EXCEPTION 'the submission time cannot change';
        END IF;
        IF OLD.submission_ref IS NOT NULL AND NEW.submission_ref IS DISTINCT FROM OLD.submission_ref THEN
            RAISE EXCEPTION 'a submission reference cannot change';
        END IF;
        RETURN NEW;
    END $$""")
    op.execute(
        f"CREATE TRIGGER rp_filing_guard BEFORE INSERT OR UPDATE OR DELETE ON {S}.filing_runs "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_filing_guard()"
    )
    op.execute(f"""
    CREATE FUNCTION {S}.rp_refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'this record is append-only'; END $$""")
    for table in ("filing_corrections", "filing_sections", "filing_acknowledgements"):
        op.execute(
            f"CREATE TRIGGER rp_{table}_append_only BEFORE UPDATE OR DELETE ON {S}.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION {S}.rp_refuse_change()"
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
        "classify_categories": "SELECT, INSERT, UPDATE, DELETE",
        "classify_words": "SELECT, INSERT, UPDATE, DELETE",
        "classify_reviews": "SELECT, INSERT",
        "classify_row_classes": "SELECT, INSERT, DELETE",
        "filing_settings": "SELECT, INSERT, UPDATE",
        "filing_corrections": "SELECT, INSERT",
        "filing_runs": "SELECT, INSERT, UPDATE",
        "filing_sections": "SELECT, INSERT",
        "filing_acknowledgements": "SELECT, INSERT",
    }
    for table, rights in grants.items():
        op.execute(f"GRANT {rights} ON {S}.{table} TO app_user, app_admin")
    op.execute(
        f"GRANT UPDATE (replaced_at, facts, note, purged_at, updated_at) ON {S}.classify_reviews TO app_user, app_admin"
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
    for fn in ("rp_refuse_change", "rp_filing_guard", "rp_review_append_only"):
        op.execute(f"DROP FUNCTION IF EXISTS {S}.{fn}()")

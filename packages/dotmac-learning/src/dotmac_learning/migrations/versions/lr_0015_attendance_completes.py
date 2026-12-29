"""A class may count towards a course: confirmed attendance completes it
(lr_0015).

A class names a course, or none. A person's confirmation that somebody attended
is one more basis of completion. ``recompute_completion_v1`` stays the only
writer: it is replaced with a body that differs from lr_0012 in reading that
confirmation; CREATE OR REPLACE keeps the grants a composition gave.

Revision ID: lr_0015_attendance_completes
Revises: lr_0014_announcement_withdrawn
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "lr_0015_attendance_completes"
down_revision = "lr_0014_announcement_withdrawn"
branch_labels = None
depends_on = None

_SCHEMA = "mod_learning"
_TABLE = "attendance_completions"


_RECOMPUTE = """
CREATE OR REPLACE FUNCTION mod_learning.recompute_completion_v1(
    p_tenant_id pg_catalog.uuid,
    p_person_id pg_catalog.uuid,
    p_course_id pg_catalog.uuid,
    p_now pg_catalog.timestamptz
)
RETURNS TABLE (
    completion_id pg_catalog.uuid,
    first_completion pg_catalog.bool,
    certificate_id pg_catalog.uuid,
    certificate_created pg_catalog.bool,
    cert_event_status pg_catalog.text,
    cert_event_id pg_catalog.uuid
)
LANGUAGE plpgsql
VOLATILE
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $func$
#variable_conflict error
DECLARE
    v_completion_id pg_catalog.uuid;
    v_prev_completed_at pg_catalog.timestamptz;
    v_total pg_catalog.int8;
    v_passed_count pg_catalog.int8;
    v_fraction_req pg_catalog.float8;
    v_auto_issue pg_catalog.bool;
    v_pct pg_catalog.float8;
    v_is_complete pg_catalog.bool;
    v_first pg_catalog.bool;
    v_new_status pg_catalog.text;
    v_new_completed_at pg_catalog.timestamptz;
    v_certificate_id pg_catalog.uuid := NULL;
    v_certificate_created pg_catalog.bool := false;
    v_cert_event_status pg_catalog.text := NULL;
    v_cert_event_id pg_catalog.uuid := NULL;
    v_issue_outcome pg_catalog.text;
    v_attended pg_catalog.bool;
BEGIN
    IF p_tenant_id IS NULL OR p_person_id IS NULL OR p_course_id IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = '22004',
            MESSAGE = 'completion arguments must not be null';
    END IF;

    INSERT INTO mod_learning.course_completions
        (id, tenant_id, person_id, course_id, pct, status)
    VALUES (
        pg_catalog.gen_random_uuid(), p_tenant_id, p_person_id,
        p_course_id, 0.0, 'in_progress'
    )
    ON CONFLICT ON CONSTRAINT uq_course_completions_person_course DO NOTHING;

    SELECT comp.id, comp.completed_at
    INTO v_completion_id, v_prev_completed_at
    FROM mod_learning.course_completions AS comp
    WHERE comp.tenant_id = p_tenant_id
        AND comp.person_id = p_person_id
        AND comp.course_id = p_course_id
    FOR UPDATE;

    SELECT pg_catalog.count(*) INTO v_total
    FROM mod_learning.activities AS act
    WHERE act.tenant_id = p_tenant_id AND act.course_id = p_course_id;

    WITH joined AS (
        SELECT act.id AS act_id,
            act.scoring_policy AS policy,
            scr.passed AS s_passed,
            scr.fraction AS s_fraction,
            scr.source AS s_source,
            scr.created_at AS s_created,
            sub.attempt_no AS s_attempt,
            scr.id AS s_id
        FROM mod_learning.activities AS act
        JOIN mod_learning.submissions AS sub
            ON sub.activity_id = act.id AND sub.tenant_id = act.tenant_id
        JOIN mod_learning.scores AS scr
            ON scr.submission_id = sub.id AND scr.tenant_id = sub.tenant_id
        WHERE act.tenant_id = p_tenant_id
            AND act.course_id = p_course_id
            AND sub.person_id = p_person_id
    ),
    winners AS (
        SELECT ranked.act_id, ranked.s_passed FROM (
            SELECT j.act_id, j.s_passed,
                pg_catalog.row_number() OVER (
                    PARTITION BY j.act_id
                    ORDER BY j.s_attempt ASC, j.s_created ASC, j.s_id ASC
                ) AS rn
            FROM joined AS j WHERE j.policy = 'first'
        ) AS ranked WHERE ranked.rn = 1
        UNION ALL
        SELECT ranked.act_id, ranked.s_passed FROM (
            SELECT j.act_id, j.s_passed,
                pg_catalog.row_number() OVER (
                    PARTITION BY j.act_id
                    ORDER BY j.s_attempt DESC, j.s_created DESC, j.s_id DESC
                ) AS rn
            FROM joined AS j WHERE j.policy = 'latest'
        ) AS ranked WHERE ranked.rn = 1
        UNION ALL
        SELECT ranked.act_id, ranked.s_passed FROM (
            SELECT j.act_id, j.s_passed,
                pg_catalog.row_number() OVER (
                    PARTITION BY j.act_id
                    ORDER BY j.s_fraction DESC, j.s_passed DESC,
                        (j.s_source = 'override') DESC, j.s_created DESC,
                        j.s_attempt ASC, j.s_id ASC
                ) AS rn
            FROM joined AS j WHERE j.policy NOT IN ('first', 'latest')
        ) AS ranked WHERE ranked.rn = 1
    )
    SELECT pg_catalog.count(*) INTO v_passed_count
    FROM winners AS win WHERE win.s_passed IS TRUE;

    SELECT crs.completion_fraction, crs.certificate_auto_issue
    INTO v_fraction_req, v_auto_issue
    FROM mod_learning.courses AS crs
    WHERE crs.tenant_id = p_tenant_id AND crs.id = p_course_id;
    IF NOT FOUND THEN
        v_fraction_req := 1.0;
        v_auto_issue := true;
    END IF;

    -- A person's confirmation of attendance completes the course by itself.
    v_attended := EXISTS (
        SELECT 1 FROM mod_learning.attendance_completions AS att
        WHERE att.tenant_id = p_tenant_id
            AND att.taken_back_at IS NULL
            AND att.person_id = p_person_id
            AND att.course_id = p_course_id
    );

    v_pct := CASE WHEN v_attended THEN 1.0 WHEN v_total > 0
        THEN v_passed_count::pg_catalog.float8 / v_total::pg_catalog.float8
        ELSE 0.0 END;
    v_is_complete := v_attended OR (v_total > 0
        AND v_passed_count::pg_catalog.float8 / v_total::pg_catalog.float8
            >= v_fraction_req);
    v_first := v_is_complete AND v_prev_completed_at IS NULL;
    IF v_is_complete THEN
        v_new_status := 'completed';
        v_new_completed_at := COALESCE(
            v_prev_completed_at, p_now, pg_catalog.clock_timestamp()
        );
    ELSE
        v_new_status := 'in_progress';
        v_new_completed_at := NULL;
    END IF;

    UPDATE mod_learning.course_completions AS comp
    SET pct = v_pct,
        status = v_new_status,
        completed_at = v_new_completed_at,
        updated_at = pg_catalog.clock_timestamp()
    WHERE comp.id = v_completion_id;

    IF v_first AND v_auto_issue THEN
        SELECT iss.outcome, iss.certificate_id, iss.certificate_created,
            iss.event_status, iss.event_id
        INTO v_issue_outcome, v_certificate_id, v_certificate_created,
            v_cert_event_status, v_cert_event_id
        FROM mod_learning.issue_certificate_v1(
            p_tenant_id, p_person_id, p_course_id, p_now
        ) AS iss;
        IF v_issue_outcome = 'not_eligible' THEN
            v_certificate_id := NULL;
            v_certificate_created := false;
            v_cert_event_status := NULL;
            v_cert_event_id := NULL;
        END IF;
    END IF;

    completion_id := v_completion_id;
    first_completion := v_first;
    certificate_id := v_certificate_id;
    certificate_created := v_certificate_created;
    cert_event_status := v_cert_event_status;
    cert_event_id := v_cert_event_id;
    RETURN NEXT;
END;
$func$;
"""

#: lr_0012's body, for going back.
_BEFORE = """
CREATE OR REPLACE FUNCTION mod_learning.recompute_completion_v1(
    p_tenant_id pg_catalog.uuid,
    p_person_id pg_catalog.uuid,
    p_course_id pg_catalog.uuid,
    p_now pg_catalog.timestamptz
)
RETURNS TABLE (
    completion_id pg_catalog.uuid,
    first_completion pg_catalog.bool,
    certificate_id pg_catalog.uuid,
    certificate_created pg_catalog.bool,
    cert_event_status pg_catalog.text,
    cert_event_id pg_catalog.uuid
)
LANGUAGE plpgsql
VOLATILE
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $func$
#variable_conflict error
DECLARE
    v_completion_id pg_catalog.uuid;
    v_prev_completed_at pg_catalog.timestamptz;
    v_total pg_catalog.int8;
    v_passed_count pg_catalog.int8;
    v_fraction_req pg_catalog.float8;
    v_auto_issue pg_catalog.bool;
    v_pct pg_catalog.float8;
    v_is_complete pg_catalog.bool;
    v_first pg_catalog.bool;
    v_new_status pg_catalog.text;
    v_new_completed_at pg_catalog.timestamptz;
    v_certificate_id pg_catalog.uuid := NULL;
    v_certificate_created pg_catalog.bool := false;
    v_cert_event_status pg_catalog.text := NULL;
    v_cert_event_id pg_catalog.uuid := NULL;
    v_issue_outcome pg_catalog.text;
BEGIN
    IF p_tenant_id IS NULL OR p_person_id IS NULL OR p_course_id IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = '22004',
            MESSAGE = 'completion arguments must not be null';
    END IF;

    INSERT INTO mod_learning.course_completions
        (id, tenant_id, person_id, course_id, pct, status)
    VALUES (
        pg_catalog.gen_random_uuid(), p_tenant_id, p_person_id,
        p_course_id, 0.0, 'in_progress'
    )
    ON CONFLICT ON CONSTRAINT uq_course_completions_person_course DO NOTHING;

    SELECT comp.id, comp.completed_at
    INTO v_completion_id, v_prev_completed_at
    FROM mod_learning.course_completions AS comp
    WHERE comp.tenant_id = p_tenant_id
        AND comp.person_id = p_person_id
        AND comp.course_id = p_course_id
    FOR UPDATE;

    SELECT pg_catalog.count(*) INTO v_total
    FROM mod_learning.activities AS act
    WHERE act.tenant_id = p_tenant_id AND act.course_id = p_course_id;

    WITH joined AS (
        SELECT act.id AS act_id,
            act.scoring_policy AS policy,
            scr.passed AS s_passed,
            scr.fraction AS s_fraction,
            scr.source AS s_source,
            scr.created_at AS s_created,
            sub.attempt_no AS s_attempt,
            scr.id AS s_id
        FROM mod_learning.activities AS act
        JOIN mod_learning.submissions AS sub
            ON sub.activity_id = act.id AND sub.tenant_id = act.tenant_id
        JOIN mod_learning.scores AS scr
            ON scr.submission_id = sub.id AND scr.tenant_id = sub.tenant_id
        WHERE act.tenant_id = p_tenant_id
            AND act.course_id = p_course_id
            AND sub.person_id = p_person_id
    ),
    winners AS (
        SELECT ranked.act_id, ranked.s_passed FROM (
            SELECT j.act_id, j.s_passed,
                pg_catalog.row_number() OVER (
                    PARTITION BY j.act_id
                    ORDER BY j.s_attempt ASC, j.s_created ASC, j.s_id ASC
                ) AS rn
            FROM joined AS j WHERE j.policy = 'first'
        ) AS ranked WHERE ranked.rn = 1
        UNION ALL
        SELECT ranked.act_id, ranked.s_passed FROM (
            SELECT j.act_id, j.s_passed,
                pg_catalog.row_number() OVER (
                    PARTITION BY j.act_id
                    ORDER BY j.s_attempt DESC, j.s_created DESC, j.s_id DESC
                ) AS rn
            FROM joined AS j WHERE j.policy = 'latest'
        ) AS ranked WHERE ranked.rn = 1
        UNION ALL
        SELECT ranked.act_id, ranked.s_passed FROM (
            SELECT j.act_id, j.s_passed,
                pg_catalog.row_number() OVER (
                    PARTITION BY j.act_id
                    ORDER BY j.s_fraction DESC, j.s_passed DESC,
                        (j.s_source = 'override') DESC, j.s_created DESC,
                        j.s_attempt ASC, j.s_id ASC
                ) AS rn
            FROM joined AS j WHERE j.policy NOT IN ('first', 'latest')
        ) AS ranked WHERE ranked.rn = 1
    )
    SELECT pg_catalog.count(*) INTO v_passed_count
    FROM winners AS win WHERE win.s_passed IS TRUE;

    SELECT crs.completion_fraction, crs.certificate_auto_issue
    INTO v_fraction_req, v_auto_issue
    FROM mod_learning.courses AS crs
    WHERE crs.tenant_id = p_tenant_id AND crs.id = p_course_id;
    IF NOT FOUND THEN
        v_fraction_req := 1.0;
        v_auto_issue := true;
    END IF;

    v_pct := CASE WHEN v_total > 0
        THEN v_passed_count::pg_catalog.float8 / v_total::pg_catalog.float8
        ELSE 0.0 END;
    v_is_complete := v_total > 0
        AND v_passed_count::pg_catalog.float8 / v_total::pg_catalog.float8
            >= v_fraction_req;
    v_first := v_is_complete AND v_prev_completed_at IS NULL;
    IF v_is_complete THEN
        v_new_status := 'completed';
        v_new_completed_at := COALESCE(
            v_prev_completed_at, p_now, pg_catalog.clock_timestamp()
        );
    ELSE
        v_new_status := 'in_progress';
        v_new_completed_at := NULL;
    END IF;

    UPDATE mod_learning.course_completions AS comp
    SET pct = v_pct,
        status = v_new_status,
        completed_at = v_new_completed_at,
        updated_at = pg_catalog.clock_timestamp()
    WHERE comp.id = v_completion_id;

    IF v_first AND v_auto_issue THEN
        SELECT iss.outcome, iss.certificate_id, iss.certificate_created,
            iss.event_status, iss.event_id
        INTO v_issue_outcome, v_certificate_id, v_certificate_created,
            v_cert_event_status, v_cert_event_id
        FROM mod_learning.issue_certificate_v1(
            p_tenant_id, p_person_id, p_course_id, p_now
        ) AS iss;
        IF v_issue_outcome = 'not_eligible' THEN
            v_certificate_id := NULL;
            v_certificate_created := false;
            v_cert_event_status := NULL;
            v_cert_event_id := NULL;
        END IF;
    END IF;

    completion_id := v_completion_id;
    first_completion := v_first;
    certificate_id := v_certificate_id;
    certificate_created := v_certificate_created;
    cert_event_status := v_cert_event_status;
    cert_event_id := v_cert_event_id;
    RETURN NEXT;
END;
$func$;
"""


def upgrade() -> None:
    op.add_column("cohorts", sa.Column("course_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_cohorts_tenant_course",
        "cohorts",
        "courses",
        ["tenant_id", "course_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )
    op.add_column(
        "courses",
        sa.Column(
            "attendance_completes",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )
    op.add_column("courses", sa.Column("skill_id", sa.Uuid()), schema=_SCHEMA)
    op.create_table(
        "attendance_completions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("cohort_id", sa.Uuid(), nullable=False),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=False),
        sa.Column("confirmed_by", sa.Uuid(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        *(
            sa.Column(name, sa.DateTime(timezone=True))
            for name in ("taken_back_at", "ended_at", "end_before")
        ),
        *(
            sa.Column(
                stamp,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for stamp in ("created_at", "updated_at")
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "cohort_id",
            "course_id",
            "person_id",
            name="uq_attendance_completions_once",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "cohort_id"],
            [f"{_SCHEMA}.cohorts.tenant_id", f"{_SCHEMA}.cohorts.id"],
            ondelete="CASCADE",
            name="fk_attendance_completions_cohort",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "course_id"],
            [f"{_SCHEMA}.courses.tenant_id", f"{_SCHEMA}.courses.id"],
            ondelete="CASCADE",
            name="fk_attendance_completions_course",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "person_id"],
            ["public.parties.tenant_id", "public.parties.id"],
            ondelete="CASCADE",
            name="fk_attendance_completions_person",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user, platform_api"
    )
    op.execute(_RECOMPUTE)


def downgrade() -> None:
    op.execute(_BEFORE)
    op.drop_table("attendance_completions", schema=_SCHEMA)
    op.drop_constraint("fk_cohorts_tenant_course", "cohorts", schema=_SCHEMA)
    op.drop_column("cohorts", "course_id", schema=_SCHEMA)
    op.drop_column("courses", "skill_id", schema=_SCHEMA)
    op.drop_column("courses", "attendance_completes", schema=_SCHEMA)

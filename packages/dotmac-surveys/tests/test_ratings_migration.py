# ruff: noqa: E501
"""sv_0002 over a database that already holds released (sv_0001) rows."""

from __future__ import annotations

from sqlalchemy.exc import DBAPIError
import uuid
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_surveys import (
    Answer,
    InvitationRequest,
    Question,
    QuestionType,
    ResponseSubmission,
    SurveyDefinition,
    SurveyStatus,
    SurveyUnavailable,
    create_survey,
    ensure_rating_survey,
    issue_invitation,
    rebuild_survey_metrics,
    submit_invited_response,
    transition_survey_status,
)
from pg_fixtures import add_tenant, migrate, scratch_database, tenant_session
from sqlalchemy import create_engine, text


def test_the_migration_only_adds_and_old_rows_keep_working() -> None:
    with scratch_database("s1_test_mig", target="sv_0001_surveys") as database:
        admin = create_engine(database.admin_url)
        app = create_engine(database.app_url)
        try:
            tenant = add_tenant(admin, "legacy")
            survey, invitation, response = (uuid.uuid4() for _ in range(3))
            with admin.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO mod_surveys.surveys (id, tenant_id, name, questions, status) "
                        "VALUES (:i, :t, 'Old feedback', '[]', 'draft')"
                    ),
                    {"i": survey, "t": tenant},
                )
                connection.execute(
                    text(
                        "INSERT INTO mod_surveys.survey_invitations (id, tenant_id, survey_id, "
                        "recipient_ref, token, source_owner, source_event_id, status) VALUES "
                        "(:i, :t, :s, 'r-1', 'plain-old-token', 'sub', 'e-1', 'pending')"
                    ),
                    {"i": invitation, "t": tenant, "s": survey},
                )
                connection.execute(
                    text(
                        "INSERT INTO mod_surveys.survey_responses (id, tenant_id, survey_id, "
                        "invitation_id, answers, rating, submitted_at) VALUES "
                        "(:i, :t, :s, :n, '{}', 4, now())"
                    ),
                    {"i": response, "t": tenant, "s": survey, "n": invitation},
                )
            migrate(database.admin_url, "heads")
            with admin.connect() as connection:
                purpose = connection.execute(
                    text("SELECT purpose FROM mod_surveys.surveys WHERE id = :i"),
                    {"i": survey},
                ).scalar()
                row = connection.execute(
                    text(
                        "SELECT token, token_digest, subject_type, cycle_key, finished_at, status "
                        "FROM mod_surveys.survey_invitations WHERE id = :i"
                    ),
                    {"i": invitation},
                ).one()
                kept = connection.execute(
                    text(
                        "SELECT rating, comment, submitted_by_kind FROM mod_surveys.survey_responses"
                    )
                ).one()
            assert purpose == "survey"
            assert tuple(row) == ("plain-old-token", None, None, None, None, "pending")
            assert tuple(kept) == (4, None, None)

            # The released writer shape still works: no new column is required.
            with admin.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO mod_surveys.survey_invitations (id, tenant_id, survey_id, "
                        "recipient_ref, token, source_owner, source_event_id) VALUES "
                        "(:i, :t, :s, 'r-2', 'tok-2', 'sub', 'e-2')"
                    ),
                    {"i": uuid.uuid4(), "t": tenant, "s": survey},
                )
            # Going back refuses while any rating survey exists: it would delete
            # ratings, and a downgrade is never how they are lost.
            session = tenant_session(app, tenant)
            ensure_rating_survey(session, scope=TenantScope(tenant))
            session.commit()
            session.close()
            from pg_fixtures import _alembic_config

            from alembic import command

            with pytest.raises(RuntimeError, match="refusing to downgrade"):
                command.downgrade(
                    _alembic_config(database.admin_url), "sv_0001_surveys"
                )
            with admin.connect() as connection:
                assert (
                    connection.execute(
                        text(
                            "SELECT count(*) FROM mod_surveys.surveys WHERE purpose = 'rating'"
                        )
                    ).scalar()
                    == 1
                )
            # Removed on purpose first (no request or rating hangs on it), it goes back.
            with admin.begin() as connection:
                connection.execute(
                    text("DELETE FROM mod_surveys.surveys WHERE purpose = 'rating'")
                )
            command.downgrade(_alembic_config(database.admin_url), "sv_0001_surveys")
            with admin.connect() as connection:
                assert (
                    connection.execute(
                        text("SELECT count(*) FROM mod_surveys.surveys")
                    ).scalar()
                    == 1
                )
                assert (
                    connection.execute(
                        text("SELECT count(*) FROM mod_surveys.survey_invitations")
                    ).scalar()
                    == 2
                )
        finally:
            app.dispose()
            admin.dispose()


def test_old_survey_flow_still_works_on_the_new_schema(
    app_engine, admin_engine
) -> None:  # type: ignore[no-untyped-def]
    tenant = add_tenant(admin_engine, "general")
    db = tenant_session(app_engine, tenant)
    survey = create_survey(
        db,
        tenant_id=tenant,
        definition=SurveyDefinition(
            name="Feedback",
            questions=(Question("rating", QuestionType.RATING, "Rate us"),),
        ),
    )
    transition_survey_status(
        db,
        tenant_id=tenant,
        survey_id=survey.id,
        expected=SurveyStatus.DRAFT,
        requested=SurveyStatus.ACTIVE,
    )
    issued = issue_invitation(
        db,
        tenant_id=tenant,
        request=InvitationRequest(
            survey_id=survey.id,
            recipient_ref="r-1",
            source_owner="owner",
            source_event_id="e-1",
        ),
    )
    submit_invited_response(
        db,
        tenant_id=tenant,
        token=issued.token,
        submission=ResponseSubmission(
            answers=(Answer("rating", "5"),), submitted_at=datetime.now(UTC)
        ),
    )
    metrics = rebuild_survey_metrics(db, tenant_id=tenant, survey_id=survey.id)
    assert (metrics.total_responses, metrics.avg_rating) == (1, 5)
    assert survey.purpose == "survey"
    db.close()


def test_the_general_invitation_path_refuses_the_rating_survey(
    db,
    scope,  # type: ignore[no-untyped-def]
) -> None:
    rating_survey = ensure_rating_survey(db, scope=scope)
    with pytest.raises(SurveyUnavailable):
        issue_invitation(
            db,
            tenant_id=scope.tenant_id,
            request=InvitationRequest(
                survey_id=rating_survey,
                recipient_ref="r",
                source_owner="o",
                source_event_id="e",
            ),
        )


def test_downgrade_refuses_while_a_request_or_a_setting_exists() -> None:
    from pg_fixtures import _alembic_config

    from alembic import command

    with scratch_database("s1_test_dg") as database:
        admin = create_engine(database.admin_url)
        app = create_engine(database.app_url)
        try:
            tenant = add_tenant(admin, "held")
            session = tenant_session(app, tenant)
            scope = TenantScope(tenant)
            from rating_support import ask, enable

            # A saved setting alone holds the downgrade.
            enable(session, scope)
            session.commit()
            session.close()
            with pytest.raises(RuntimeError, match="1 saved rating setting"):
                command.downgrade(
                    _alembic_config(database.admin_url), "sv_0001_surveys"
                )
            # And so does a request, with its survey.
            session = tenant_session(app, tenant)
            assert ask(session, scope) is not None
            session.commit()
            session.close()
            with admin.begin() as connection:
                connection.execute(text("DELETE FROM mod_surveys.rating_settings"))
            with pytest.raises(RuntimeError, match="1 rating request"):
                command.downgrade(
                    _alembic_config(database.admin_url), "sv_0001_surveys"
                )
            with admin.connect() as connection:
                assert (
                    connection.execute(
                        text("SELECT count(*) FROM mod_surveys.survey_invitations")
                    ).scalar()
                    == 1
                )
        finally:
            app.dispose()
            admin.dispose()


def test_downgrade_refuses_for_a_restricted_owner_too() -> None:
    """A table owner that row security still binds (no bypass) must get a refusal,
    not a false "nothing held" that lets the downgrade delete ratings."""
    from pg_fixtures import _alembic_config, _url_for, superuser_url

    from alembic import command

    with scratch_database("s1_test_rs") as database:
        admin = create_engine(database.admin_url)
        app = create_engine(database.app_url)
        try:
            tenant = add_tenant(admin, "restricted")
            session = tenant_session(app, tenant)
            from rating_support import ask, enable

            enable(session, TenantScope(tenant))
            assert ask(session, TenantScope(tenant)) is not None
            session.commit()
            session.close()
            role = "s1_restricted_owner"
            with admin.begin() as connection:
                connection.execute(text(f"DROP ROLE IF EXISTS {role}"))
                connection.execute(
                    text(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS")
                )
                connection.execute(
                    text(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {role}")
                )
                connection.execute(
                    text(f"GRANT USAGE, CREATE ON SCHEMA public, mod_surveys TO {role}")
                )
                for table in (
                    "surveys",
                    "survey_invitations",
                    "survey_responses",
                    "rating_settings",
                ):
                    connection.execute(
                        text(f"ALTER TABLE mod_surveys.{table} OWNER TO {role}")
                    )
            url = _url_for(superuser_url(), database.name, user=role)
            try:
                with pytest.raises((RuntimeError, DBAPIError)) as raised:
                    command.downgrade(_alembic_config(url), "sv_0001_surveys")
                message = str(raised.value)
                assert "row-level security" in message or "refusing" in message, message
            finally:
                with admin.begin() as connection:
                    for table in (
                        "surveys",
                        "survey_invitations",
                        "survey_responses",
                        "rating_settings",
                    ):
                        connection.execute(
                            text(
                                f"ALTER TABLE mod_surveys.{table} OWNER TO CURRENT_USER"
                            )
                        )
                    connection.execute(
                        text(f"REASSIGN OWNED BY {role} TO CURRENT_USER")
                    )
                    connection.execute(text(f"DROP OWNED BY {role}"))
                    connection.execute(text(f"DROP ROLE {role}"))
            with admin.connect() as connection:
                assert (
                    connection.execute(
                        text("SELECT count(*) FROM mod_surveys.survey_invitations")
                    ).scalar()
                    == 1
                )
        finally:
            app.dispose()
            admin.dispose()

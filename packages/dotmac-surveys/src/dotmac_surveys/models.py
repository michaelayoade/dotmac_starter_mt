"""Tenant-scoped persistence for reusable feedback mechanics."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.record_secrets import Secret
from sqlalchemy import (
    CHAR,
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("surveys")


class Survey(Base, TimestampMixin):
    __tablename__ = "surveys"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_surveys_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "public_slug", name="uq_surveys_tenant_public_slug"
        ),
        Index("ix_surveys_tenant_status", "tenant_id", "status"),
        Index(
            "uq_surveys_one_active_rating",
            "tenant_id",
            unique=True,
            postgresql_where=text("purpose = 'rating' AND status = 'active'"),
            sqlite_where=text("purpose = 'rating' AND status = 'active'"),
        ),
        CheckConstraint(
            "status IN ('draft', 'active', 'paused', 'closed')",
            name="ck_surveys_status",
        ),
        CheckConstraint("purpose IN ('survey', 'rating')", name="ck_surveys_purpose"),
        CheckConstraint("total_invited >= 0", name="ck_surveys_invited_nonnegative"),
        CheckConstraint(
            "total_responses >= 0", name="ck_surveys_responses_nonnegative"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    questions: Mapped[list[dict[str, object]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    anonymous: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: The event a named survey goes out on by itself.
    send_when: Mapped[str] = mapped_column(
        String(20), nullable=False, default="never", server_default="never"
    )
    #: The version in the shared questionnaire, set when first activated.
    form_version_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    public_slug: Mapped[str | None] = mapped_column(String(120), nullable=True)
    thank_you_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    total_invited: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_responses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avg_rating: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    nps_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    purpose: Mapped[str] = mapped_column(
        String(10), nullable=False, default="survey", server_default="survey"
    )


# also for a named survey: a history on some invitations would itself say which
# survey is anonymous (D-1055)
@audited(
    record=False,
    private=("token_secret_sealed", "token_digest"),
    because="An answer is tied to no moment and no address, so answering is not "
    "in the history.",
)
class SurveyInvitation(Base, TimestampMixin):
    __tablename__ = "survey_invitations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "survey_id"],
            [f"{SCHEMA}.surveys.tenant_id", f"{SCHEMA}.surveys.id"],
            name="fk_survey_invitations_survey",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_survey_invitations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "survey_id",
            "id",
            name="uq_survey_invitations_survey_id_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "survey_id",
            "recipient_ref",
            "source_owner",
            "source_event_id",
            name="uq_survey_invitations_source_recipient",
        ),
        UniqueConstraint(
            "tenant_id",
            "survey_id",
            "subject_type",
            "subject_id",
            "cycle_key",
            name="uq_survey_invitations_subject_cycle",
        ),
        UniqueConstraint(
            "tenant_id", "token_digest", name="uq_survey_invitations_token_digest"
        ),
        Index(
            "ix_survey_invitations_tenant_survey",
            "tenant_id",
            "survey_id",
            "status",
        ),
        Index(
            "ix_survey_invitations_tenant_subject",
            "tenant_id",
            "subject_type",
            "subject_id",
        ),
        Index("ix_survey_invitations_tenant_finished", "tenant_id", "finished_at"),
        Index("ix_survey_invitations_tenant_due", "tenant_id", "status", "expires_at"),
        CheckConstraint(
            "status IN ('pending', 'completed', 'expired', 'withdrawn')",
            name="ck_survey_invitations_status",
        ),
        CheckConstraint(
            "(subject_type IS NULL) = (subject_id IS NULL)",
            name="ck_survey_invitations_subject_pair",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    survey_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    recipient_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    # A survey link, sealed so that a repeated request answers with the same one.
    # Looked up by ``token_digest``; rating links keep the digest only.
    token_secret_sealed: Mapped[Any] = mapped_column(Secret(), nullable=True)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(200), nullable=False)
    subject_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Ratings. A subject is opaque: its owner chooses the type and id strings.
    # Names are copied at asking time and never follow a later rename.
    subject_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    subject_id: Mapped[str | None] = mapped_column(String(180), nullable=True)
    subject_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    cycle_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    customer_ref: Mapped[str | None] = mapped_column(String(180), nullable=True)
    customer_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Who or what was rated besides the subject: opaque kind and id from the owner.
    rated_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    rated_id: Mapped[str | None] = mapped_column(String(180), nullable=True)
    rated_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    team_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    team_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # A code from data saying how it was asked; never interpreted or sent here.
    asked_via: Mapped[str | None] = mapped_column(String(30), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    asked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # SHA-256 hex of the link token; the token itself is never stored.
    token_digest: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    # The scale and the "positive from" line the request was asked under. Later
    # changes to the settings never move a past answer (empty: not recorded).
    scale_at_ask: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    positive_from_at_ask: Mapped[int | None] = mapped_column(
        SmallInteger, nullable=True
    )


class SurveyResponse(Base, TimestampMixin):
    __tablename__ = "survey_responses"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "survey_id"],
            [f"{SCHEMA}.surveys.tenant_id", f"{SCHEMA}.surveys.id"],
            name="fk_survey_responses_survey",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "survey_id", "invitation_id"],
            [
                f"{SCHEMA}.survey_invitations.tenant_id",
                f"{SCHEMA}.survey_invitations.survey_id",
                f"{SCHEMA}.survey_invitations.id",
            ],
            name="fk_survey_responses_invitation",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_survey_responses_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "invitation_id",
            name="uq_survey_responses_tenant_invitation",
        ),
        Index("ix_survey_responses_tenant_survey", "tenant_id", "survey_id"),
        CheckConstraint(
            "rating IS NULL OR (rating >= 1 AND rating <= 5)",
            name="ck_survey_responses_rating",
        ),
        CheckConstraint(
            "nps_value IS NULL OR (nps_value >= 0 AND nps_value <= 10)",
            name="ck_survey_responses_nps",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    survey_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    invitation_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The questionnaire version that was answered (Forms; no key: history).
    form_version_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    answers: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    nps_value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    comment: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    submitted_by_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    submitted_via: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Who answered, as the owner's opaque reference (never an identity here).
    submitted_by: Mapped[str | None] = mapped_column(String(180), nullable=True)


class RatingSettingsRow(Base, TimestampMixin):
    """One row per tenant. Missing row means the defaults (off)."""

    __tablename__ = "rating_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_rating_settings_tenant_id_id"),
        UniqueConstraint("tenant_id", name="uq_rating_settings_tenant"),
        CheckConstraint("scale >= 2 AND scale <= 5", name="ck_rating_settings_scale"),
        CheckConstraint(
            "positive_from >= 1 AND positive_from <= scale",
            name="ck_rating_settings_positive_from",
        ),
        CheckConstraint(
            "expires_days IS NULL OR expires_days > 0",
            name="ck_rating_settings_expires_days",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    scale: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=5, server_default=text("5")
    )
    positive_from: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=4, server_default=text("4")
    )
    comment_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    expires_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subjects: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )


TENANT_MODELS = (Survey, SurveyInvitation, SurveyResponse, RatingSettingsRow)
TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)


table_words.say(
    SurveyResponse,
    read=("surveys.read",),
    written_by=(
        "dotmac_surveys.service:_record_response",
        "dotmac_surveys.ratings:answer_rating",
        "dotmac_surveys.ratings:import_rating",
    ),
    sees=table_words.STAFF,
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        SurveyInvitation,
        "team_id",
        reference(
            "Team",
            why=(
                "The team whose work is rated; ratings are filtered and counted by "
                "it."
            ),
        ),
    ),
    (
        SurveyResponse,
        "form_version_id",
        reference(
            "Form version",
            why="The version of the questions this answer was given to.",
        ),
    ),
    (
        Survey,
        "form_version_id",
        reference(
            "Form version",
            why="The published version of the survey's questions.",
        ),
    ),
    (
        Survey,
        "created_by_id",
        reference(
            "Made by",
            why="Who made the survey.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "SCHEMA",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "RatingSettingsRow",
    "Survey",
    "SurveyInvitation",
    "SurveyResponse",
]


# what a merge and a retiring do with each column that may name a person
says(SurveyInvitation.customer_ref, ignored("history, kept in the name it was made in"))
says(SurveyInvitation.subject_id, ignored("another record, not a person"))
says(SurveyInvitation.subject_ref, ignored("another record, not a person"))

table_words.say(
    RatingSettingsRow,
    written_by=("dotmac_surveys.ratings:save_rating_settings",),
    shown=False,
    goes=(
        "with the organisation; one row, overwritten, and the program may "
        "not delete it"
    ),
)

"""Rating commands: one store fed by any number of sources.

Every command takes ``(db, *, scope, ...)`` and a typed request object, flushes
and never commits, rolls back or opens a connection. A rating never locks or
recounts its survey row; totals are read with grouped queries (``rating_reads``).

A rating request is an invitation of the tenant's one active rating survey that
names an opaque subject. A link to answer it is stored as a SHA-256 digest only;
the token exists in the caller's hands once (``issue_rating_link``).
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from dotmac_kernel import rating_road
from dotmac_kernel.app_keys import given_before_restore
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.settings_resolver import resolve, upsert_by_key
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_surveys.contracts import (
    AnswerRating,
    AskRating,
    ImportRating,
    InvalidAnswer,
    InvalidSurveyDefinition,
    InvitationStatus,
    QuestionType,
    RatingAlreadyAnswered,
    RatingFacts,
    RatingSettings,
    RatingSubject,
    RatingUnavailable,
    RatingView,
    SaveRatingSettings,
    StaleSurveyState,
    SurveyConflict,
    SurveyStatus,
)
from dotmac_surveys.limits import (
    RATING_AFTER_CONVERSATION,
    RATING_AFTER_VISIT,
    RATING_COMMENT,
    RATING_ENABLED,
    RATING_EXPIRES_DAYS,
    RATING_MAIL,
    RATING_POSITIVE_FROM,
    RATING_SCALE,
    SEND_GAP_DAYS,
)
from dotmac_surveys.models import (
    RatingSettingsRow,
    Survey,
    SurveyInvitation,
    SurveyResponse,
)
from dotmac_surveys.rating_reads import view_of
from dotmac_surveys.rating_settings_read import read_rating_settings, settings_of
from dotmac_surveys.steps import step

_RATING_KEY = "rating"
RATING_REQUESTED = "surveys.rating.requested"
_PENDING = InvitationStatus.PENDING.value


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-surveys ratings require TenantScope")
    return scope.tenant_id


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _event_id(subject: RatingSubject, cycle_key: str) -> str:
    """Fits the released identity column whatever the subject and cycle lengths."""
    raw = f"{subject.subject_id}\x00{cycle_key}".encode()
    return "rating:" + hashlib.sha256(raw).hexdigest()


# --- settings ---------------------------------------------------------------


def rating_settings(db: Session, *, scope: TenantScope) -> RatingSettings:
    """The tenant's settings; the defaults (off, version 0) when none are saved."""
    return read_rating_settings(db, _tenant(scope))


def save_rating_settings(
    db: Session, *, scope: TenantScope, command: SaveRatingSettings
) -> RatingSettings:
    tenant_id = _tenant(scope)
    row = db.scalar(
        select(RatingSettingsRow)
        .where(RatingSettingsRow.tenant_id == tenant_id)
        .with_for_update()
    )
    if row is None:
        if command.expected_version not in (None, 0):
            raise StaleSurveyState("rating settings were not saved yet")
        row = RatingSettingsRow(tenant_id=tenant_id, version=1)
        _fill(row, command)
        try:
            with conflict_savepoint(db):
                db.add(row)
                db.flush()
        except IntegrityError as exc:
            raise StaleSurveyState("rating settings were saved meanwhile") from exc
        _set(db, tenant_id, command)
        return settings_of(row)
    if command.expected_version != row.version:
        raise StaleSurveyState(
            f"rating settings expected version {command.expected_version}, "
            f"found {row.version}"
        )
    _fill(row, command)
    row.version += 1
    db.flush()
    _set(db, tenant_id, command)
    return settings_of(row)


def _set(db: Session, tenant_id: UUID, command: SaveRatingSettings) -> None:
    """What the settings page shows."""
    for spec, value in (
        (RATING_ENABLED, command.enabled),
        (RATING_SCALE, command.scale),
        (RATING_EXPIRES_DAYS, command.expires_days or 0),
        (RATING_POSITIVE_FROM, command.positive_from),
        (RATING_COMMENT, command.comment_allowed),
    ):
        upsert_by_key(db, spec.domain, spec.key, value, tenant_id=tenant_id)


def _fill(row: RatingSettingsRow, command: SaveRatingSettings) -> None:
    row.enabled = command.enabled
    row.scale = command.scale
    row.positive_from = command.positive_from
    row.comment_allowed = command.comment_allowed
    row.expires_days = command.expires_days
    row.subjects = list(command.subjects)


# --- the survey ---------------------------------------------------------------


def _active_rating_survey(db: Session, tenant_id: UUID) -> UUID | None:
    return db.scalar(
        select(Survey.id).where(
            Survey.tenant_id == tenant_id,
            Survey.purpose == "rating",
            Survey.status == SurveyStatus.ACTIVE.value,
        )
    )


def ensure_rating_survey(
    db: Session, *, scope: TenantScope, question_label: str = "Rating"
) -> UUID:
    """The tenant's one active rating survey, created and activated if absent.

    Read without a lock: the row is never updated by a rating, so nothing waits
    on it. A concurrent creator loses on the one-active-rating unique index and
    reads the winner.
    """
    tenant_id = _tenant(scope)
    existing = _active_rating_survey(db, tenant_id)
    if existing is not None:
        return existing
    label = question_label.strip()
    if not label:
        raise InvalidAnswer("question_label must not be blank")
    row = Survey(
        tenant_id=tenant_id,
        name="Ratings",
        questions=[
            {
                "key": _RATING_KEY,
                "type": QuestionType.RATING.value,
                "label": label[:500],
                "required": True,
                "options": None,
            }
        ],
        status=SurveyStatus.ACTIVE.value,
        purpose="rating",
        total_invited=0,
        total_responses=0,
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        won = _active_rating_survey(db, tenant_id)
        if won is None:
            raise
        return won
    return row.id


# --- asking -----------------------------------------------------------------


def _find(
    db: Session,
    tenant_id: UUID,
    subject: RatingSubject,
    cycle_key: str | None,
    *,
    lock: bool = False,
    pending_first: bool = False,
) -> SurveyInvitation | None:
    """The request of a subject: the named cycle, else the latest one (a pending
    one before any other when ``pending_first``, which settles equal times)."""
    statement = (
        select(SurveyInvitation)
        .join(
            Survey,
            (Survey.tenant_id == SurveyInvitation.tenant_id)
            & (Survey.id == SurveyInvitation.survey_id),
        )
        .where(
            SurveyInvitation.tenant_id == tenant_id,
            Survey.purpose == "rating",
            SurveyInvitation.subject_type == subject.subject_type,
            SurveyInvitation.subject_id == subject.subject_id,
        )
    )
    if cycle_key is not None:
        statement = statement.where(SurveyInvitation.cycle_key == cycle_key)
    if pending_first:
        statement = statement.order_by((SurveyInvitation.status == _PENDING).desc())
    statement = statement.order_by(
        SurveyInvitation.asked_at.desc().nulls_last(),
        SurveyInvitation.created_at.desc(),
        SurveyInvitation.id.desc(),
    ).limit(1)
    if lock:
        statement = statement.with_for_update(of=SurveyInvitation)
    return db.scalar(statement)


def _apply_facts(row: SurveyInvitation, facts: RatingFacts) -> None:
    row.customer_ref = facts.customer_ref
    row.customer_label = facts.customer_label
    row.subject_label = facts.subject_label
    row.rated_kind = facts.rated_kind
    row.rated_id = facts.rated_id
    row.rated_label = facts.rated_label
    row.team_id = facts.team_id
    row.team_label = facts.team_label
    row.asked_via = facts.asked_via


def rated_lately(db: Session, tenant_id: UUID, person: str, at: datetime) -> bool:
    """Whether this person was asked for a rating within the pause; a request
    withdrawn before any link was made never reached them."""
    gap = int(resolve(db, SEND_GAP_DAYS, tenant_id=tenant_id))
    if not gap:
        return False
    return (
        db.scalar(
            select(SurveyInvitation.id)
            .where(
                SurveyInvitation.tenant_id == tenant_id,
                SurveyInvitation.recipient_ref == person,
                SurveyInvitation.subject_type.is_not(None),
                SurveyInvitation.asked_at > at - timedelta(days=gap),
                or_(
                    SurveyInvitation.status != InvitationStatus.WITHDRAWN.value,
                    SurveyInvitation.token_digest.is_not(None),
                ),
            )
            .limit(1)
        )
        is not None
    )


#: Subjects switched on by a setting of their own, and mailed with it.
_OWN_SWITCH = {
    "conversation": RATING_AFTER_CONVERSATION,
    "visit": RATING_AFTER_VISIT,
}


def ask_rating(db: Session, *, scope: TenantScope, command: AskRating) -> UUID | None:
    """Returns the request id, or None: off, subject type not listed, no
    customer, or already asked for this cycle.

    A cycle is asked once, whatever became of the request: a withdrawn or
    expired request still holds its cycle, so asking the same cycle again gives
    None and never a second request (the spec's "already asked for this
    cycle"). A reopened ticket is a new cycle, which has a new ``cycle_key``.
    The request keeps the scale and the positive line of the day it was asked."""
    tenant_id = _tenant(scope)
    settings = read_rating_settings(db, tenant_id)
    subject = command.subject
    # a conversation and a visit have switches of their own, apart from tickets'
    own = _OWN_SWITCH.get(subject.subject_type)
    if own is not None:
        asks = bool(resolve(db, own, tenant_id=tenant_id))
    else:
        asks = settings.enabled and subject.subject_type in settings.subjects
    if not asks:
        return None
    if command.facts.customer_ref is None:
        return None
    # a chat or a visit can come many times a week: not asked each time
    if own is not None and rated_lately(
        db, tenant_id, command.facts.customer_ref, command.at
    ):
        return None
    survey_id = ensure_rating_survey(db, scope=scope)
    taken = db.scalar(
        select(SurveyInvitation.id).where(
            SurveyInvitation.tenant_id == tenant_id,
            SurveyInvitation.survey_id == survey_id,
            SurveyInvitation.subject_type == subject.subject_type,
            SurveyInvitation.subject_id == subject.subject_id,
            SurveyInvitation.cycle_key == command.cycle_key,
        )
    )
    if taken is not None:
        return None
    expires_at = (
        command.at + timedelta(days=settings.expires_days)
        if settings.expires_days is not None
        else None
    )
    row = SurveyInvitation(
        tenant_id=tenant_id,
        survey_id=survey_id,
        recipient_ref=command.facts.customer_ref,
        source_owner=subject.subject_type,
        source_event_id=_event_id(subject, command.cycle_key),
        status=_PENDING,
        expires_at=expires_at,
        subject_type=subject.subject_type,
        subject_id=subject.subject_id,
        cycle_key=command.cycle_key,
        finished_at=command.finished_at,
        asked_at=command.at,
        # Kept on the request: a later change to the settings never moves it.
        scale_at_ask=settings.scale,
        positive_from_at_ask=settings.positive_from,
    )
    _apply_facts(row, command.facts)
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        # Lost a race with the same request: it is already asked.
        return None
    # their own switch was asked before we are here
    if own is not None or resolve(db, RATING_MAIL, tenant_id=tenant_id):
        # mailed after the save, however the request came to be made
        enqueue_event(
            db,
            tenant_id=tenant_id,
            event_type=RATING_REQUESTED,
            payload={
                "subject_type": subject.subject_type,
                "subject_id": subject.subject_id,
            },
        )
    return row.id


def issue_rating_link(
    db: Session, *, scope: TenantScope, subject: RatingSubject, at: datetime
) -> str | None:
    """Mint a link token for the latest pending request of a subject and store
    only its digest. The token is returned once and cannot be read again;
    issuing again replaces it. None when nothing is pending or it is due."""
    row = _find(db, _tenant(scope), subject, None, lock=True, pending_first=True)
    if row is None or row.status != _PENDING:
        return None
    if row.expires_at is not None and row.expires_at <= at:
        return None
    token = secrets.token_urlsafe(32)
    row.token_digest = token_digest(token)
    db.flush()
    return token


# --- answering ----------------------------------------------------------------


def _locked_by_token(
    db: Session, tenant_id: UUID, token: str
) -> SurveyInvitation | None:
    found = db.scalar(
        select(SurveyInvitation)
        .join(
            Survey,
            (Survey.tenant_id == SurveyInvitation.tenant_id)
            & (Survey.id == SurveyInvitation.survey_id),
        )
        .where(
            SurveyInvitation.tenant_id == tenant_id,
            Survey.purpose == "rating",
            SurveyInvitation.token_digest == token_digest(token.strip()),
        )
        .with_for_update(of=SurveyInvitation)
    )
    if found is not None and given_before_restore(
        db, found.asked_at or found.created_at
    ):
        return None
    return found


def answer_rating(
    db: Session, *, scope: TenantScope, command: AnswerRating
) -> RatingView:
    """Once only. Raises RatingAlreadyAnswered or RatingUnavailable. The request
    row is locked, never the survey row."""
    tenant_id = _tenant(scope)
    if command.token is not None:
        invitation = _locked_by_token(db, tenant_id, command.token)
    else:
        assert command.subject is not None
        invitation = _find(
            db,
            tenant_id,
            command.subject,
            command.cycle_key,
            lock=True,
            pending_first=True,
        )
    if invitation is None:
        raise RatingUnavailable("rating request is unavailable")
    if invitation.status == InvitationStatus.COMPLETED.value:
        raise RatingAlreadyAnswered("this rating was already given")
    if invitation.status != _PENDING:
        raise RatingUnavailable("rating request is unavailable")
    if invitation.expires_at is not None and invitation.expires_at <= command.at:
        raise RatingUnavailable("rating request is unavailable")
    settings = read_rating_settings(db, tenant_id)
    scale = invitation.scale_at_ask or settings.scale
    if not 1 <= command.rating <= scale:
        raise InvalidAnswer(f"rating must be a whole number from 1 through {scale}")
    if command.comment is not None and not settings.comment_allowed:
        raise InvalidAnswer("comments are not accepted")
    response = SurveyResponse(
        tenant_id=tenant_id,
        survey_id=invitation.survey_id,
        invitation_id=invitation.id,
        answers={_RATING_KEY: str(command.rating)},
        rating=command.rating,
        nps_value=None,
        submitted_at=command.at,
        comment=command.comment,
        submitted_by_kind=command.by_kind,
        submitted_via=command.via,
        submitted_by=command.by_ref,
    )
    try:
        with conflict_savepoint(db):
            db.add(response)
            with step(db, "answered", "response_received"):
                invitation.status = InvitationStatus.COMPLETED.value
                invitation.completed_at = command.at
    except IntegrityError as exc:
        raise RatingAlreadyAnswered("this rating was already given") from exc
    owner = rating_road.of(str(invitation.subject_type))
    if owner is not None and owner.answered is not None:
        owner.answered(
            db,
            tenant_id,
            str(invitation.subject_id),
            command.rating,
            command.at,
        )
    return view_of(invitation, response)


def open_rating(
    db: Session, *, scope: TenantScope, token: str, at: datetime
) -> tuple[SurveyInvitation, int, bool]:
    """What a link asks, for its page: the request, the top of the scale and
    whether a comment is taken. Changes nothing."""
    tenant_id = _tenant(scope)
    invitation = _locked_by_token(db, tenant_id, token)
    if invitation is None or invitation.status != _PENDING:
        raise RatingUnavailable("rating request is unavailable")
    if invitation.expires_at is not None and invitation.expires_at <= at:
        raise RatingUnavailable("rating request is unavailable")
    settings = read_rating_settings(db, tenant_id)
    scale = invitation.scale_at_ask or settings.scale
    return invitation, scale, settings.comment_allowed


# --- taking back, expiring -------------------------------------------------------


def withdraw_rating(
    db: Session,
    *,
    scope: TenantScope,
    subject_type: str,
    subject_id: str,
    at: datetime,
) -> int:
    """Withdraw every unanswered request of a subject; returns how many.

    The rows are locked: a concurrent answer holds its row, and once it finishes
    the request is no longer pending, so exactly one of the two wins.
    """
    subject = RatingSubject(subject_type, subject_id)
    rows = db.scalars(
        select(SurveyInvitation)
        .where(
            SurveyInvitation.tenant_id == _tenant(scope),
            SurveyInvitation.subject_type == subject.subject_type,
            SurveyInvitation.subject_id == subject.subject_id,
            SurveyInvitation.status == _PENDING,
        )
        .order_by(SurveyInvitation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    with step(db, "withdrawn", "subject_ended"):
        for row in rows:
            row.status = InvitationStatus.WITHDRAWN.value
            row.updated_at = at
    db.flush()
    return len(rows)


def expire_due(db: Session, *, scope: TenantScope, now: datetime, limit: int) -> int:
    """Expire pending rating requests whose time has passed, oldest first.
    Safe to run twice: the second run finds nothing."""
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if limit < 1:
        raise ValueError("limit must be at least 1")
    rows = db.scalars(
        select(SurveyInvitation)
        .where(
            SurveyInvitation.tenant_id == _tenant(scope),
            SurveyInvitation.status == _PENDING,
            SurveyInvitation.subject_type.is_not(None),
            SurveyInvitation.expires_at.is_not(None),
            SurveyInvitation.expires_at <= now,
        )
        .order_by(SurveyInvitation.expires_at, SurveyInvitation.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    with step(db, "expired", "link_ended"):
        for row in rows:
            row.status = InvitationStatus.EXPIRED.value
    db.flush()
    return len(rows)


# --- importing ------------------------------------------------------------------


def import_rating(db: Session, *, scope: TenantScope, command: ImportRating) -> UUID:
    """Keeps ids and dates. The same subject and cycle again returns the same
    request id; a different rating for it is a conflict. Written whether or not
    ratings are enabled today."""
    tenant_id = _tenant(scope)
    survey_id = ensure_rating_survey(db, scope=scope)
    subject = command.subject
    existing = _find(db, tenant_id, subject, command.cycle_key, lock=True)
    if existing is not None:
        answer = db.scalar(
            select(SurveyResponse.rating).where(
                SurveyResponse.tenant_id == tenant_id,
                SurveyResponse.invitation_id == existing.id,
            )
        )
        if existing.status != command.state.value or answer != command.rating:
            raise SurveyConflict("this rating was imported with different content")
        return existing.id
    # A new request: what it was asked under is checked as a whole, only now, so
    # a rerun of one already imported is answered whatever the settings became.
    current = read_rating_settings(db, tenant_id)
    scale = command.scale or current.scale
    positive_from = command.positive_from or min(current.positive_from, scale)
    if not 1 <= positive_from <= scale:
        raise InvalidSurveyDefinition("positive_from must lie within the scale")
    if command.rating is not None and command.rating > scale:
        raise InvalidAnswer(f"rating must be a whole number from 1 through {scale}")
    row = SurveyInvitation(
        id=command.invitation_id or uuid4(),
        tenant_id=tenant_id,
        survey_id=survey_id,
        recipient_ref=command.facts.customer_ref or "unrecorded",
        source_owner=subject.subject_type,
        source_event_id=_event_id(subject, command.cycle_key),
        status=command.state.value,
        expires_at=command.expires_at,
        completed_at=command.answered_at,
        subject_type=subject.subject_type,
        subject_id=subject.subject_id,
        cycle_key=command.cycle_key,
        finished_at=command.finished_at,
        asked_at=command.asked_at,
        scale_at_ask=scale,
        positive_from_at_ask=positive_from,
        created_at=command.asked_at,
        updated_at=command.answered_at or command.asked_at,
    )
    _apply_facts(row, command.facts)
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
            if command.state is InvitationStatus.COMPLETED:
                assert command.rating is not None and command.answered_at is not None
                db.add(
                    SurveyResponse(
                        id=command.response_id or uuid4(),
                        tenant_id=tenant_id,
                        survey_id=survey_id,
                        invitation_id=row.id,
                        answers={_RATING_KEY: str(command.rating)},
                        rating=command.rating,
                        nps_value=None,
                        submitted_at=command.answered_at,
                        comment=command.comment,
                        submitted_by_kind=command.by_kind,
                        submitted_via=command.via,
                        submitted_by=command.by_ref,
                        created_at=command.answered_at,
                        updated_at=command.answered_at,
                    )
                )
                db.flush()
    except IntegrityError as exc:
        raise SurveyConflict("an imported id or identity is already in use") from exc
    return row.id


__all__ = [
    "answer_rating",
    "ask_rating",
    "ensure_rating_survey",
    "expire_due",
    "import_rating",
    "issue_rating_link",
    "open_rating",
    "rating_settings",
    "save_rating_settings",
    "token_digest",
    "withdraw_rating",
]

"""Typed product-neutral Survey commands and values."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final, Literal
from uuid import UUID

_QUESTION_KEY_PATTERN: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_PUBLIC_SLUG_PATTERN: Final = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class SurveyError(ValueError):
    """Base class for product-neutral Survey refusals."""


class InvalidSurveyDefinition(SurveyError):
    """A definition cannot be represented by the shared contract."""


class InvalidAnswer(SurveyError):
    """A submitted answer does not satisfy the active definition."""


class InvalidSurveyTransition(SurveyError):
    """The requested lifecycle edge is not allowed."""


class StaleSurveyState(SurveyError):
    """The caller's expected state no longer matches the stored state."""


class SurveyUnavailable(SurveyError):
    """The requested survey is absent or not eligible for the operation."""


class InvitationUnavailable(SurveyError):
    """The invitation is absent, expired, completed, or otherwise unusable."""


class SurveyConflict(SurveyError):
    """A durable Survey identity conflicts with the requested content."""


class RatingUnavailable(SurveyError):
    """No pending rating request matches, or its link is unusable."""


class RatingAlreadyAnswered(RatingUnavailable):
    """The request was answered before; a rating is accepted once only."""


class QuestionType(StrEnum):
    RATING = "rating"
    NPS = "nps"
    MULTIPLE_CHOICE = "multiple_choice"
    FREE_TEXT = "free_text"


class SendWhen(StrEnum):
    NEVER = "never"
    TICKET_CLOSED = "ticket_closed"


class SurveyStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    CLOSED = "closed"


class InvitationStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    EXPIRED = "expired"
    WITHDRAWN = "withdrawn"


def _required_text(value: str, label: str, *, maximum: int) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise InvalidSurveyDefinition(f"{label} must not be blank")
    if len(cleaned) > maximum:
        raise InvalidSurveyDefinition(f"{label} cannot exceed {maximum} characters")
    return cleaned


def _optional_text(value: str | None, label: str, *, maximum: int) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > maximum:
        raise InvalidSurveyDefinition(f"{label} cannot exceed {maximum} characters")
    return cleaned


def _aware(value: datetime | None, label: str) -> datetime | None:
    if value is not None and value.utcoffset() is None:
        raise InvalidSurveyDefinition(f"{label} must be timezone-aware")
    return value


@dataclass(frozen=True)
class Question:
    key: str
    type: QuestionType
    label: str
    required: bool = True
    options: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        key = _required_text(self.key, "question key", maximum=80)
        if not _QUESTION_KEY_PATTERN.fullmatch(key):
            raise InvalidSurveyDefinition(
                "question key must start with a letter and contain only letters, "
                "numbers, hyphens, or underscores"
            )
        object.__setattr__(self, "key", key)
        object.__setattr__(
            self, "label", _required_text(self.label, "question label", maximum=500)
        )
        if self.type is not QuestionType.MULTIPLE_CHOICE:
            object.__setattr__(self, "options", ())
            return
        if not 2 <= len(self.options) <= 50:
            raise InvalidSurveyDefinition(
                "multiple-choice questions require 2 to 50 options"
            )
        cleaned: list[str] = []
        seen: set[str] = set()
        for option in self.options:
            value = _required_text(option, "choice option", maximum=200)
            duplicate_key = value.casefold()
            if duplicate_key in seen:
                raise InvalidSurveyDefinition("multiple-choice options must be unique")
            seen.add(duplicate_key)
            cleaned.append(value)
        object.__setattr__(self, "options", tuple(cleaned))


@dataclass(frozen=True)
class SurveyDefinition:
    name: str
    questions: tuple[Question, ...] = ()
    description: str | None = None
    public_slug: str | None = None
    thank_you_message: str | None = None
    expires_at: datetime | None = None
    created_by_id: UUID | None = None
    #: Who answered what is not kept. Chosen in draft, fixed after.
    anonymous: bool = False
    #: ``never``, or ``ticket_closed``.
    send_when: str = "never"

    def __post_init__(self) -> None:
        object.__setattr__(self, "questions", tuple(self.questions))
        object.__setattr__(
            self, "name", _required_text(self.name, "survey name", maximum=160)
        )
        object.__setattr__(
            self,
            "description",
            _optional_text(self.description, "description", maximum=10_000),
        )
        object.__setattr__(
            self,
            "thank_you_message",
            _optional_text(self.thank_you_message, "thank-you message", maximum=10_000),
        )
        slug = self.public_slug
        if slug is not None:
            slug = re.sub(r"[\s_]+", "-", slug.strip().lower()) or None
        if slug is not None and not _PUBLIC_SLUG_PATTERN.fullmatch(slug):
            raise InvalidSurveyDefinition(
                "public slug must use lowercase letters, numbers, and single hyphens"
            )
        object.__setattr__(self, "public_slug", slug)
        object.__setattr__(self, "expires_at", _aware(self.expires_at, "expires_at"))

        seen: set[str] = set()
        rating_count = 0
        nps_count = 0
        for question in self.questions:
            if question.key in seen:
                raise InvalidSurveyDefinition(
                    f'question key "{question.key}" is duplicated'
                )
            seen.add(question.key)
            rating_count += question.type is QuestionType.RATING
            nps_count += question.type is QuestionType.NPS
        if rating_count > 1 or nps_count > 1:
            raise InvalidSurveyDefinition(
                "a survey may define at most one aggregate rating and one NPS question"
            )


@dataclass(frozen=True)
class InvitationRequest:
    survey_id: UUID
    recipient_ref: str
    source_owner: str
    source_event_id: str
    subject_ref: str | None = None
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "recipient_ref",
            _required_text(self.recipient_ref, "recipient_ref", maximum=200),
        )
        object.__setattr__(
            self,
            "source_owner",
            _required_text(self.source_owner, "source_owner", maximum=120),
        )
        object.__setattr__(
            self,
            "source_event_id",
            _required_text(self.source_event_id, "source_event_id", maximum=200),
        )
        object.__setattr__(
            self,
            "subject_ref",
            _optional_text(self.subject_ref, "subject_ref", maximum=200),
        )
        object.__setattr__(self, "expires_at", _aware(self.expires_at, "expires_at"))


@dataclass(frozen=True)
class Answer:
    key: str
    value: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", self.key.strip())
        object.__setattr__(self, "value", self.value.strip())
        if not self.key:
            raise InvalidAnswer("answer key must not be blank")


@dataclass(frozen=True)
class ResponseSubmission:
    answers: tuple[Answer, ...]
    submitted_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "answers", tuple(self.answers))
        if self.submitted_at.utcoffset() is None:
            raise InvalidAnswer("submitted_at must be timezone-aware")


@dataclass(frozen=True)
class ValidatedResponse:
    answers: dict[str, str]
    rating: int | None
    nps_value: int | None


@dataclass(frozen=True)
class SurveyMetrics:
    total_responses: int
    avg_rating: Decimal | None
    nps_score: Decimal | None


# --- Ratings -----------------------------------------------------------------
# One rating store fed by any number of sources. A source is an opaque
# ``subject_type`` string the owner of the subject chooses and the tenant lists in
# its rating settings; this module knows no product subject.

RatingGroup = Literal["team", "rated", "asked_via", "source", "month"]
RatingPeriod = Literal["day", "month"]

MAX_COMMENT_LENGTH: Final = 2000
MAX_SCALE: Final = 5  # released ck_survey_responses_rating bounds a rating to 1..5
MIN_SCALE: Final = 2


def _bounded(value: str, label: str, *, maximum: int) -> str:
    return _required_text(value, label, maximum=maximum)


def _whole(value: object, label: str = "rating") -> int:
    """A rating is a whole number. 4.5 is refused, not rounded; 4.0 is 4."""
    if isinstance(value, bool):
        raise InvalidAnswer(f"{label} must be a whole number")
    if isinstance(value, int):
        return value
    if isinstance(value, float | Decimal) and value == int(value):
        return int(value)
    raise InvalidAnswer(f"{label} must be a whole number")


def _comment(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned[:MAX_COMMENT_LENGTH] or None


@dataclass(frozen=True)
class RatingSubject:
    """What is being rated: an opaque type and id given by the subject's owner."""

    subject_type: str
    subject_id: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "subject_type",
            _bounded(self.subject_type, "subject_type", maximum=40),
        )
        object.__setattr__(
            self, "subject_id", _bounded(self.subject_id, "subject_id", maximum=180)
        )


@dataclass(frozen=True)
class RatingFacts:
    """Names and ids copied at asking time so a later rename or reassignment
    cannot change what a past rating says. All optional, none validated against
    any other table."""

    customer_ref: str | None = None
    customer_label: str | None = None
    subject_label: str | None = None
    rated_kind: str | None = None
    rated_id: str | None = None
    rated_label: str | None = None
    team_id: UUID | None = None
    team_label: str | None = None
    asked_via: str | None = None

    def __post_init__(self) -> None:
        for name, maximum in (
            ("customer_ref", 180),
            ("customer_label", 200),
            ("subject_label", 200),
            ("rated_kind", 40),
            ("rated_id", 180),
            ("rated_label", 200),
            ("team_label", 200),
            ("asked_via", 30),
        ):
            object.__setattr__(
                self, name, _optional_text(getattr(self, name), name, maximum=maximum)
            )


@dataclass(frozen=True)
class RatingSettings:
    enabled: bool = False
    scale: int = 5
    positive_from: int = 4
    comment_allowed: bool = True
    expires_days: int | None = None
    subjects: tuple[str, ...] = ()
    version: int = 0  # 0: nothing saved yet, these are the defaults

    def __post_init__(self) -> None:
        object.__setattr__(self, "subjects", tuple(self.subjects))
        if not MIN_SCALE <= self.scale <= MAX_SCALE:
            raise InvalidSurveyDefinition(
                f"scale must be from {MIN_SCALE} through {MAX_SCALE}"
            )
        if not 1 <= self.positive_from <= self.scale:
            raise InvalidSurveyDefinition("positive_from must lie within the scale")
        if self.expires_days is not None and not 1 <= self.expires_days <= 3650:
            raise InvalidSurveyDefinition("expires_days must be 1 to 3650 or empty")
        if len(self.subjects) > 20 or len(set(self.subjects)) != len(self.subjects):
            raise InvalidSurveyDefinition("subjects must be at most 20 and unique")
        for value in self.subjects:
            _bounded(value, "subject type", maximum=40)


@dataclass(frozen=True)
class SaveRatingSettings:
    """Replace the tenant's rating settings. ``expected_version`` is None (or 0)
    only when nothing was saved yet."""

    enabled: bool
    scale: int = 5
    positive_from: int = 4
    comment_allowed: bool = True
    expires_days: int | None = None
    subjects: tuple[str, ...] = ()
    expected_version: int | None = None

    def __post_init__(self) -> None:
        # Same bounds as RatingSettings; build one to check them.
        RatingSettings(
            enabled=self.enabled,
            scale=self.scale,
            positive_from=self.positive_from,
            comment_allowed=self.comment_allowed,
            expires_days=self.expires_days,
            subjects=tuple(self.subjects),
        )
        object.__setattr__(self, "subjects", tuple(self.subjects))


@dataclass(frozen=True)
class AskRating:
    """Ask for one rating for one finishing of a subject.

    ``cycle_key`` names the finishing (a ticket's clock round, a job id); one
    request exists per (subject, cycle_key). ``finished_at`` is the finishing
    date every report filters by.
    """

    subject: RatingSubject
    cycle_key: str
    at: datetime
    finished_at: datetime
    facts: RatingFacts = field(default_factory=RatingFacts)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "cycle_key", _bounded(self.cycle_key, "cycle_key", maximum=120)
        )
        _aware(self.at, "at")
        _aware(self.finished_at, "finished_at")


@dataclass(frozen=True)
class AnswerRating:
    """One answer, by link (``token``) or by naming the subject (a signed-in
    customer, or staff entering it for them). Exactly one of the two."""

    rating: int
    at: datetime
    comment: str | None = None
    by_kind: str = "customer"
    via: str = "link"
    by_ref: str | None = None  # who answered, as the owner's opaque reference
    token: str | None = None
    subject: RatingSubject | None = None
    cycle_key: str | None = None

    def __post_init__(self) -> None:
        if (self.token is None) == (self.subject is None):
            raise InvalidAnswer("give either a token or a subject, not both or none")
        if self.token is not None and not self.token.strip():
            raise InvalidAnswer("token must not be blank")
        if self.at.utcoffset() is None:
            raise InvalidAnswer("at must be timezone-aware")
        object.__setattr__(self, "comment", _comment(self.comment))
        object.__setattr__(
            self, "by_kind", _bounded(self.by_kind, "by_kind", maximum=16)
        )
        object.__setattr__(self, "via", _bounded(self.via, "via", maximum=20))
        object.__setattr__(self, "rating", _whole(self.rating))
        if self.by_ref is not None:
            object.__setattr__(
                self, "by_ref", _bounded(self.by_ref, "by_ref", maximum=180)
            )
        if self.cycle_key is not None:
            object.__setattr__(
                self, "cycle_key", _bounded(self.cycle_key, "cycle_key", maximum=120)
            )


@dataclass(frozen=True)
class ImportRating:
    """A rating from an older system, with its own ids and dates kept.

    Written whether or not ratings are enabled today. An answered rating needs
    ``rating`` and ``answered_at``; any other state must have neither.
    """

    subject: RatingSubject
    cycle_key: str
    state: InvitationStatus
    asked_at: datetime
    finished_at: datetime | None = None
    facts: RatingFacts = field(default_factory=RatingFacts)
    invitation_id: UUID | None = None
    response_id: UUID | None = None
    rating: int | None = None
    comment: str | None = None
    answered_at: datetime | None = None
    by_kind: str | None = None
    via: str | None = None
    by_ref: str | None = None
    expires_at: datetime | None = None
    #: The scale and positive line it was asked under. Empty: the settings of
    #: the day it is imported are kept on it, so later changes never move it.
    scale: int | None = None
    positive_from: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "cycle_key", _bounded(self.cycle_key, "cycle_key", maximum=120)
        )
        if self.by_ref is not None:
            object.__setattr__(
                self, "by_ref", _bounded(self.by_ref, "by_ref", maximum=180)
            )
        if self.scale is not None and not MIN_SCALE <= self.scale <= MAX_SCALE:
            raise InvalidSurveyDefinition(
                f"scale must be from {MIN_SCALE} through {MAX_SCALE}"
            )
        if self.positive_from is not None and not (
            1 <= self.positive_from <= (self.scale or MAX_SCALE)
        ):
            raise InvalidSurveyDefinition("positive_from must lie within the scale")
        for label in ("asked_at", "finished_at", "answered_at", "expires_at"):
            value = getattr(self, label)
            if value is not None and value.utcoffset() is None:
                raise InvalidSurveyDefinition(f"{label} must be timezone-aware")
        if self.asked_at.utcoffset() is None:
            raise InvalidSurveyDefinition("asked_at must be timezone-aware")
        object.__setattr__(self, "comment", _comment(self.comment))
        answered = self.state is InvitationStatus.COMPLETED
        if answered:
            if self.rating is None or self.answered_at is None:
                raise InvalidAnswer("an answered rating needs rating and answered_at")
            object.__setattr__(self, "rating", _whole(self.rating))
            if not 1 <= self.rating <= (self.scale or MAX_SCALE):
                raise InvalidAnswer(
                    f"rating must be an integer from 1 through {MAX_SCALE}"
                )
        elif (
            self.rating is not None
            or self.answered_at is not None
            or self.comment is not None
        ):
            raise InvalidAnswer(
                "only an answered rating carries rating, comment or date"
            )
        if self.by_kind is not None:
            object.__setattr__(
                self, "by_kind", _bounded(self.by_kind, "by_kind", maximum=16)
            )
        if self.via is not None:
            object.__setattr__(self, "via", _bounded(self.via, "via", maximum=20))


@dataclass(frozen=True)
class RatingView:
    invitation_id: UUID
    response_id: UUID | None
    subject: RatingSubject
    cycle_key: str | None
    state: InvitationStatus
    facts: RatingFacts
    asked_at: datetime | None
    finished_at: datetime | None
    answered_at: datetime | None
    rating: int | None
    comment: str | None
    by_kind: str | None
    via: str | None
    by_ref: str | None
    expires_at: datetime | None
    #: The scale and positive line it was asked under (None: not recorded).
    scale: int | None = None
    positive_from: int | None = None


@dataclass(frozen=True)
class RatingFilter:
    """All narrowing is on the finishing date, as the support report does today."""

    subject_types: tuple[str, ...] = ()
    states: tuple[InvitationStatus, ...] = ()
    rating: int | None = None
    team_id: UUID | None = None
    rated_kind: str | None = None
    rated_id: str | None = None
    asked_via: str | None = None
    customer_ref: str | None = None
    finished_from: datetime | None = None  # inclusive
    finished_to: datetime | None = None  # exclusive

    def __post_init__(self) -> None:
        object.__setattr__(self, "subject_types", tuple(self.subject_types))
        object.__setattr__(self, "states", tuple(self.states))


@dataclass(frozen=True)
class RatingPage:
    limit: int = 50
    offset: int = 0

    def __post_init__(self) -> None:
        if not 1 <= self.limit <= 500 or self.offset < 0:
            raise ValueError("limit must be 1 to 500 and offset not negative")


@dataclass(frozen=True)
class RatingRows:
    rows: tuple[RatingView, ...]
    total: int


@dataclass(frozen=True)
class RatingSummary:
    """``asked`` ignores the ``rating`` and ``states`` narrowing, so the response
    rate stays honest when a list shows answered rows only. Withdrawn requests
    are not counted as asked; they are reported on their own."""

    asked: int
    answered: int
    withdrawn: int
    average: Decimal | None
    counts: Mapping[int, int]
    positive: int
    positive_percent: Decimal | None
    response_rate: Decimal | None


@dataclass(frozen=True)
class RatingBucket:
    key: str
    label: str | None
    asked: int
    answered: int
    average: Decimal | None
    positive: int
    positive_percent: Decimal | None
    response_rate: Decimal | None


@dataclass(frozen=True)
class RatingTrendPoint:
    period: str
    asked: int
    answered: int
    positive: int
    average: Decimal | None


__all__ = [
    "MAX_COMMENT_LENGTH",
    "MAX_SCALE",
    "MIN_SCALE",
    "Answer",
    "AnswerRating",
    "AskRating",
    "ImportRating",
    "InvalidAnswer",
    "InvalidSurveyDefinition",
    "InvalidSurveyTransition",
    "InvitationRequest",
    "InvitationStatus",
    "InvitationUnavailable",
    "Question",
    "QuestionType",
    "RatingAlreadyAnswered",
    "RatingBucket",
    "RatingFacts",
    "RatingFilter",
    "RatingGroup",
    "RatingPage",
    "RatingPeriod",
    "RatingRows",
    "RatingSettings",
    "RatingSubject",
    "RatingSummary",
    "RatingTrendPoint",
    "RatingUnavailable",
    "RatingView",
    "ResponseSubmission",
    "SaveRatingSettings",
    "StaleSurveyState",
    "SurveyConflict",
    "SurveyDefinition",
    "SurveyError",
    "SurveyMetrics",
    "SurveyStatus",
    "SurveyUnavailable",
    "ValidatedResponse",
]

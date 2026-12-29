"""Ratings imported from an older system keep their ids and dates."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_surveys import (
    ImportRating,
    InvalidAnswer,
    InvitationStatus,
    RatingFacts,
    RatingSubject,
    SurveyConflict,
    import_rating,
    rating_for,
    rating_settings,
)
from dotmac_surveys.models import SurveyInvitation, SurveyResponse
from rating_support import TICKET
from sqlalchemy.orm import Session

ASKED = datetime(2025, 6, 1, 8, 0, tzinfo=UTC)
FINISHED = datetime(2025, 6, 1, 7, 0, tzinfo=UTC)
ANSWERED = datetime(2025, 6, 2, 12, 30, tzinfo=UTC)
SUBJECT = RatingSubject(TICKET, "OLD-77")


def _answered(**changes: object) -> ImportRating:
    base: dict[str, object] = {
        "subject": SUBJECT,
        "cycle_key": "legacy-1",
        "state": InvitationStatus.COMPLETED,
        "asked_at": ASKED,
        "finished_at": FINISHED,
        "facts": RatingFacts(
            customer_ref="cust-old",
            customer_label="Old Customer",
            team_id=uuid.UUID(int=5),
            team_label="Old team",
        ),
        "invitation_id": uuid.UUID(int=0xA11),
        "response_id": uuid.UUID(int=0xB22),
        "rating": 4,
        "comment": "fine",
        "answered_at": ANSWERED,
        "by_kind": "customer",
        "via": "import",
    }
    base.update(changes)
    return ImportRating(**base)  # type: ignore[arg-type]


def test_import_keeps_ids_dates_and_names(db: Session, scope: TenantScope) -> None:
    assert rating_settings(db, scope=scope).enabled is False  # works while off
    request = import_rating(db, scope=scope, command=_answered())
    assert request == uuid.UUID(int=0xA11)
    invitation = db.get(SurveyInvitation, request)
    response = db.get(SurveyResponse, uuid.UUID(int=0xB22))
    assert invitation is not None and response is not None
    assert (invitation.created_at, invitation.asked_at) == (ASKED, ASKED)
    assert invitation.finished_at == FINISHED and invitation.completed_at == ANSWERED
    assert response.submitted_at == ANSWERED and response.created_at == ANSWERED
    view = rating_for(db, scope=scope, subject=SUBJECT)
    assert view is not None
    assert (view.rating, view.comment, view.by_kind, view.via) == (
        4,
        "fine",
        "customer",
        "import",
    )
    assert (
        view.facts.team_label == "Old team"
        and view.facts.customer_label == "Old Customer"
    )
    assert view.answered_at == ANSWERED and view.finished_at == FINISHED


def test_import_twice_is_the_same_request(db: Session, scope: TenantScope) -> None:
    first = import_rating(db, scope=scope, command=_answered())
    assert import_rating(db, scope=scope, command=_answered()) == first


def test_import_with_different_content_is_a_conflict(
    db: Session, scope: TenantScope
) -> None:
    import_rating(db, scope=scope, command=_answered())
    with pytest.raises(SurveyConflict):
        import_rating(db, scope=scope, command=_answered(rating=1))


def test_import_with_a_used_id_is_a_conflict(db: Session, scope: TenantScope) -> None:
    import_rating(db, scope=scope, command=_answered())
    with pytest.raises(SurveyConflict):
        import_rating(
            db,
            scope=scope,
            command=_answered(subject=RatingSubject(TICKET, "OTHER"), cycle_key="x"),
        )


@pytest.mark.parametrize(
    "state",
    [InvitationStatus.PENDING, InvitationStatus.EXPIRED, InvitationStatus.WITHDRAWN],
)
def test_import_keeps_unanswered_states(
    db: Session, scope: TenantScope, state: InvitationStatus
) -> None:
    command = ImportRating(
        subject=SUBJECT,
        cycle_key="c",
        state=state,
        asked_at=ASKED,
        finished_at=FINISHED,
    )
    import_rating(db, scope=scope, command=command)
    view = rating_for(db, scope=scope, subject=SUBJECT)
    assert view is not None and view.state is state and view.rating is None
    assert view.facts.customer_ref == "unrecorded" or view.facts.customer_ref is None


def test_an_answered_import_needs_its_answer() -> None:
    with pytest.raises(InvalidAnswer):
        ImportRating(
            subject=SUBJECT,
            cycle_key="c",
            state=InvitationStatus.COMPLETED,
            asked_at=ASKED,
        )
    with pytest.raises(InvalidAnswer):
        ImportRating(
            subject=SUBJECT,
            cycle_key="c",
            state=InvitationStatus.PENDING,
            asked_at=ASKED,
            rating=3,
        )
    with pytest.raises(InvalidAnswer):
        _answered(rating=6)


def test_an_import_keeps_who_answered_and_what_it_was_asked_under(
    db: Session, scope: TenantScope
) -> None:
    from rating_support import enable

    enable(db, scope, scale=5, positive_from=4)
    request = import_rating(
        db, scope=scope, command=_answered(by_ref="legacy-user-3", rating=4)
    )
    row = db.get(SurveyInvitation, request)
    assert (row.scale_at_ask, row.positive_from_at_ask) == (5, 4)  # the day's settings
    view = rating_for(db, scope=scope, subject=SUBJECT)
    assert view is not None and view.by_ref == "legacy-user-3"
    # An explicit line from the old system is kept as given.
    other = import_rating(
        db,
        scope=scope,
        command=_answered(
            subject=RatingSubject(TICKET, "OLD-78"),
            cycle_key="legacy-2",
            invitation_id=uuid.UUID(int=0xA12),
            response_id=uuid.UUID(int=0xB23),
            scale=3,
            positive_from=3,
            rating=3,
        ),
    )
    kept = db.get(SurveyInvitation, other)
    assert (kept.scale_at_ask, kept.positive_from_at_ask) == (3, 3)


def test_a_fractional_or_over_scale_import_is_refused(
    db: Session, scope: TenantScope
) -> None:
    with pytest.raises(InvalidAnswer):
        _answered(rating=4.5)
    with pytest.raises(InvalidAnswer):
        _answered(rating=4, scale=3)


def test_a_rerun_is_answered_whatever_the_settings_became(
    db: Session, scope: TenantScope
) -> None:
    from rating_support import enable

    enable(db, scope, scale=5, positive_from=4)
    first = import_rating(db, scope=scope, command=_answered(rating=5))
    enable(db, scope, scale=3, positive_from=3)  # the scale came down
    assert import_rating(db, scope=scope, command=_answered(rating=5)) == first
    # A new one is held to the scale it would be asked under.
    with pytest.raises(InvalidAnswer):
        import_rating(
            db,
            scope=scope,
            command=_answered(
                subject=RatingSubject(TICKET, "OLD-80"),
                cycle_key="legacy-9",
                invitation_id=uuid.UUID(int=0xA19),
                response_id=uuid.UUID(int=0xB29),
                rating=5,
            ),
        )


def test_positive_from_is_checked_against_the_final_scale(
    db: Session, scope: TenantScope
) -> None:
    from dotmac_surveys import InvalidSurveyDefinition
    from rating_support import enable

    with pytest.raises(InvalidSurveyDefinition):
        _answered(scale=3, positive_from=5)
    enable(db, scope, scale=3, positive_from=3)
    with pytest.raises(InvalidSurveyDefinition):  # five against today's three
        import_rating(db, scope=scope, command=_answered(positive_from=5, rating=3))
    ok = import_rating(
        db, scope=scope, command=_answered(scale=5, positive_from=5, rating=5)
    )
    view = rating_for(db, scope=scope, subject=SUBJECT)
    assert view is not None and (view.scale, view.positive_from) == (5, 5)
    assert ok == view.invitation_id

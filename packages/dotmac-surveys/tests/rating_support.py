"""Small helpers shared by the rating tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from dotmac_kernel.cache import TenantScope
from dotmac_surveys import (
    AskRating,
    RatingFacts,
    RatingSubject,
    SaveRatingSettings,
    ask_rating,
    rating_settings,
    save_rating_settings,
)
from sqlalchemy.orm import Session

T0 = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
TICKET = "ticket"
CONVERSATION = "conversation"
WORK_ORDER = "work_order"


def enable(
    db: Session,
    scope: TenantScope,
    *,
    subjects: tuple[str, ...] = (TICKET, CONVERSATION, WORK_ORDER),
    **changes: object,
) -> None:
    current = rating_settings(db, scope=scope)
    values: dict[str, object] = {
        "enabled": True,
        "scale": current.scale,
        "positive_from": current.positive_from,
        "comment_allowed": current.comment_allowed,
        "expires_days": current.expires_days,
        "subjects": subjects,
    }
    values.update(changes)
    save_rating_settings(
        db,
        scope=scope,
        command=SaveRatingSettings(
            expected_version=current.version or None,
            **values,  # type: ignore[arg-type]
        ),
    )


def facts(**changes: object) -> RatingFacts:
    base: dict[str, object] = {
        "customer_ref": f"cust-{uuid.uuid4().hex[:8]}",
        "customer_label": "Customer One",
        "subject_label": "Subject",
        "team_id": uuid.UUID(int=1),
        "team_label": "North team",
        "rated_kind": "staff",
        "rated_id": str(uuid.UUID(int=2)),
        "rated_label": "Agent Ada",
        "asked_via": "portal",
    }
    base.update(changes)
    return RatingFacts(**base)  # type: ignore[arg-type]


def ask(
    db: Session,
    scope: TenantScope,
    subject_id: str = "T-1",
    *,
    subject_type: str = TICKET,
    cycle: str = "1",
    at: datetime = T0,
    finished: datetime | None = None,
    **fact_changes: object,
) -> uuid.UUID | None:
    return ask_rating(
        db,
        scope=scope,
        command=AskRating(
            subject=RatingSubject(subject_type, subject_id),
            cycle_key=cycle,
            at=at,
            finished_at=finished or at - timedelta(hours=1),
            facts=facts(**fact_changes),
        ),
    )

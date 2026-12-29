"""Rating reads. Plain grouped queries; nothing here writes or locks.

A rating request is an invitation of the tenant's rating survey that names a
subject. Reports narrow on the finishing date. ``asked`` never counts withdrawn
requests and ignores the ``states`` and ``rating`` narrowing, so the response
rate stays true when a list is cut down to answered rows.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotmac_kernel.cache import TenantScope
from sqlalchemy import ColumnElement, Select, Text, and_, cast, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session

from dotmac_surveys.contracts import (
    InvitationStatus,
    RatingBucket,
    RatingFacts,
    RatingFilter,
    RatingGroup,
    RatingPage,
    RatingPeriod,
    RatingRows,
    RatingSubject,
    RatingSummary,
    RatingTrendPoint,
    RatingView,
)
from dotmac_surveys.models import Survey, SurveyInvitation, SurveyResponse
from dotmac_surveys.rating_settings_read import read_rating_settings

_INV = SurveyInvitation
_RESP = SurveyResponse
_DONE = InvitationStatus.COMPLETED.value
_WITHDRAWN = InvitationStatus.WITHDRAWN.value


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-surveys ratings require TenantScope")
    return scope.tenant_id


def _from(
    statement: Select[Any], tenant_id: UUID, *, outer: bool = True
) -> Select[Any]:
    joined = statement.select_from(_INV).join(
        Survey, and_(Survey.tenant_id == _INV.tenant_id, Survey.id == _INV.survey_id)
    )
    on = and_(_RESP.tenant_id == _INV.tenant_id, _RESP.invitation_id == _INV.id)
    joined = joined.outerjoin(_RESP, on) if outer else joined.join(_RESP, on)
    return joined.where(
        _INV.tenant_id == tenant_id,
        Survey.purpose == "rating",
        _INV.subject_type.is_not(None),
    )


def view_of(
    invitation: SurveyInvitation, response: SurveyResponse | None
) -> RatingView:
    if invitation.subject_type is None or invitation.subject_id is None:
        raise ValueError("not a rating request")
    return RatingView(
        invitation_id=invitation.id,
        response_id=response.id if response is not None else None,
        subject=RatingSubject(invitation.subject_type, invitation.subject_id),
        cycle_key=invitation.cycle_key,
        state=InvitationStatus(invitation.status),
        facts=RatingFacts(
            customer_ref=invitation.customer_ref,
            customer_label=invitation.customer_label,
            subject_label=invitation.subject_label,
            rated_kind=invitation.rated_kind,
            rated_id=invitation.rated_id,
            rated_label=invitation.rated_label,
            team_id=invitation.team_id,
            team_label=invitation.team_label,
            asked_via=invitation.asked_via,
        ),
        asked_at=invitation.asked_at,
        finished_at=invitation.finished_at,
        answered_at=response.submitted_at if response is not None else None,
        rating=response.rating if response is not None else None,
        comment=response.comment if response is not None else None,
        by_kind=response.submitted_by_kind if response is not None else None,
        via=response.submitted_via if response is not None else None,
        by_ref=response.submitted_by if response is not None else None,
        expires_at=invitation.expires_at,
        scale=invitation.scale_at_ask,
        positive_from=invitation.positive_from_at_ask,
    )


def _narrow(
    statement: Select[Any], filter: RatingFilter, *, answers: bool
) -> Select[Any]:
    if filter.subject_types:
        statement = statement.where(_INV.subject_type.in_(filter.subject_types))
    if filter.team_id is not None:
        statement = statement.where(_INV.team_id == filter.team_id)
    if filter.rated_kind:
        statement = statement.where(_INV.rated_kind == filter.rated_kind)
    if filter.rated_id:
        statement = statement.where(_INV.rated_id == filter.rated_id)
    if filter.asked_via:
        statement = statement.where(_INV.asked_via == filter.asked_via)
    if filter.customer_ref:
        statement = statement.where(_INV.customer_ref == filter.customer_ref)
    if filter.finished_from is not None:
        statement = statement.where(_INV.finished_at >= filter.finished_from)
    if filter.finished_to is not None:
        statement = statement.where(_INV.finished_at < filter.finished_to)
    if answers:
        if filter.states:
            statement = statement.where(
                _INV.status.in_([state.value for state in filter.states])
            )
        if filter.rating is not None:
            statement = statement.where(_RESP.rating == filter.rating)
    return statement


def rating_for(
    db: Session, *, scope: TenantScope, subject: RatingSubject
) -> RatingView | None:
    """The latest request of a subject, answered or not."""
    row = db.execute(
        _from(select(_INV, _RESP), _tenant(scope))
        .where(
            _INV.subject_type == subject.subject_type,
            _INV.subject_id == subject.subject_id,
        )
        .order_by(
            _INV.asked_at.desc().nulls_last(),
            _INV.created_at.desc(),
            _INV.id.desc(),
        )
        .limit(1)
    ).first()
    return view_of(row[0], row[1]) if row is not None else None


def rated_ends(
    db: Session, *, scope: TenantScope, subject: RatingSubject
) -> tuple[datetime, ...]:
    """When the work of each answered request of a subject was finished."""
    found = db.scalars(
        select(_INV.finished_at).where(
            _INV.tenant_id == _tenant(scope),
            _INV.subject_type == subject.subject_type,
            _INV.subject_id == subject.subject_id,
            _INV.status == InvitationStatus.COMPLETED.value,
            _INV.finished_at.is_not(None),
        )
    )
    return tuple(found)


def rating_rows(
    db: Session, *, scope: TenantScope, filter: RatingFilter, page: RatingPage
) -> RatingRows:
    tenant_id = _tenant(scope)
    total = db.scalar(
        _narrow(_from(select(func.count(_INV.id)), tenant_id), filter, answers=True)
    )
    rows = db.execute(
        _narrow(_from(select(_INV, _RESP), tenant_id), filter, answers=True)
        .order_by(
            _RESP.submitted_at.desc().nulls_last(),
            _INV.finished_at.desc().nulls_last(),
            _INV.id.desc(),
        )
        .limit(page.limit)
        .offset(page.offset)
    ).all()
    return RatingRows(
        rows=tuple(view_of(inv, resp) for inv, resp in rows), total=int(total or 0)
    )


def _percent(part: int, whole: int) -> Decimal | None:
    return Decimal(part * 100) / Decimal(whole) if whole else None


def _decimal(value: object) -> Decimal | None:
    return Decimal(str(value)) if value is not None else None


def _measures(positive_from: int) -> tuple[ColumnElement[Any], ...]:
    """asked, answered, average, positive: the same four everywhere. An answer is
    positive by the line its request was asked under; ``positive_from`` (today's
    setting) is used only for a request that did not record one."""
    line = func.coalesce(_INV.positive_from_at_ask, positive_from)
    return (
        func.count(_INV.id).filter(_INV.status != _WITHDRAWN),
        func.count(_RESP.id).filter(_INV.status == _DONE),
        func.avg(_RESP.rating).filter(_INV.status == _DONE),
        func.count(_RESP.id).filter(_INV.status == _DONE, _RESP.rating >= line),
    )


def rating_summary(
    db: Session, *, scope: TenantScope, filter: RatingFilter
) -> RatingSummary:
    tenant_id = _tenant(scope)
    settings = read_rating_settings(db, tenant_id)
    asked, answered, average, positive, withdrawn, asked_top = db.execute(
        _narrow(
            _from(
                select(
                    *_measures(settings.positive_from),
                    func.count(_INV.id).filter(_INV.status == _WITHDRAWN),
                    func.max(_INV.scale_at_ask),
                ),
                tenant_id,
            ),
            filter,
            answers=False,
        )
    ).one()
    counted = {
        int(score): int(count)
        for score, count in db.execute(
            _narrow(
                _from(
                    select(_RESP.rating, func.count(_RESP.id)),
                    tenant_id,
                    outer=False,
                )
                .where(_INV.status == _DONE, _RESP.rating.is_not(None))
                .group_by(_RESP.rating),
                filter,
                answers=False,
            )
        )
    }
    top = max(settings.scale, int(asked_top or 0), max(counted, default=0), 1)
    return RatingSummary(
        asked=int(asked),
        answered=int(answered),
        withdrawn=int(withdrawn),
        average=_decimal(average),
        counts={score: counted.get(score, 0) for score in range(1, top + 1)},
        positive=int(positive),
        positive_percent=_percent(int(positive), int(answered)),
        response_rate=_percent(int(answered), int(asked)),
    )


def _zone(tz: str) -> str:
    """A known IANA zone name; anything else is refused before it reaches SQL."""
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone {tz!r}") from exc
    return tz


def _month(column: Any, tz: str) -> ColumnElement[str]:
    return func.to_char(func.timezone(_zone(tz), column), "YYYY-MM")


def _newest(column: Any) -> ColumnElement[Any]:
    """The value on the most recent request, so a rename shows from then on while
    older rows keep what they were asked with."""
    return func.array_agg(
        aggregate_order_by(column, _INV.asked_at.desc().nulls_last())
    )[1]


def rating_by(
    db: Session,
    *,
    scope: TenantScope,
    group: RatingGroup,
    filter: RatingFilter,
    tz: str = "UTC",
) -> tuple[RatingBucket, ...]:
    """``tz`` decides which month a finishing date falls in (``month`` group)."""
    tenant_id = _tenant(scope)
    settings = read_rating_settings(db, tenant_id)
    key: ColumnElement[Any]
    label: ColumnElement[Any]
    if group == "team":
        key, label = (
            func.coalesce(cast(_INV.team_id, Text()), ""),
            _newest(_INV.team_label),
        )
    elif group == "rated":
        key, label = (
            func.coalesce(_INV.rated_kind, "") + ":" + func.coalesce(_INV.rated_id, ""),
            _newest(_INV.rated_label),
        )
    elif group == "asked_via":
        key, label = func.coalesce(_INV.asked_via, ""), cast(None, Text())
    elif group == "source":
        key, label = cast(_INV.subject_type, Text()), cast(None, Text())
    elif group == "month":
        key, label = func.coalesce(_month(_INV.finished_at, tz), ""), cast(None, Text())
    else:
        raise ValueError(f"unknown group {group!r}")
    statement = (
        _narrow(
            _from(
                select(
                    key.label("k"), label.label("l"), *_measures(settings.positive_from)
                ),
                tenant_id,
            ),
            filter,
            answers=False,
        )
        .group_by(key)
        .order_by(key if group == "month" else func.count(_INV.id).desc(), key)
    )
    if group == "month":
        # A month where only withdrawn requests finished asked nobody: no row.
        statement = statement.having(
            func.count(_INV.id).filter(_INV.status != _WITHDRAWN) > 0
        )
    rows = db.execute(statement).all()
    return tuple(
        RatingBucket(
            key=str(k),
            label=label_value,
            asked=int(asked),
            answered=int(answered),
            average=_decimal(average),
            positive=int(positive),
            positive_percent=_percent(int(positive), int(answered)),
            response_rate=_percent(int(answered), int(asked)),
        )
        for k, label_value, asked, answered, average, positive in rows
    )


def rating_trend(
    db: Session,
    *,
    scope: TenantScope,
    filter: RatingFilter,
    period: RatingPeriod = "day",
    tz: str = "UTC",
) -> tuple[RatingTrendPoint, ...]:
    """``tz`` decides which day or month a finishing date falls in."""
    tenant_id = _tenant(scope)
    settings = read_rating_settings(db, tenant_id)
    if period == "month":
        bucket = _month(_INV.finished_at, tz)
    elif period == "day":
        bucket = func.to_char(func.timezone(_zone(tz), _INV.finished_at), "YYYY-MM-DD")
    else:
        raise ValueError(f"unknown period {period!r}")
    rows = db.execute(
        _narrow(
            _from(
                select(bucket.label("p"), *_measures(settings.positive_from)),
                tenant_id,
            ),
            filter,
            answers=False,
        )
        .where(_INV.finished_at.is_not(None))
        .group_by(bucket)
        # A period where only withdrawn requests finished asked nobody: no point.
        .having(func.count(_INV.id).filter(_INV.status != _WITHDRAWN) > 0)
        .order_by(bucket)
    ).all()
    return tuple(
        RatingTrendPoint(
            period=str(p),
            asked=int(asked),
            answered=int(answered),
            positive=int(positive),
            average=_decimal(average),
        )
        for p, asked, answered, average, positive in rows
    )


__all__ = [
    "rating_by",
    "rating_for",
    "rating_rows",
    "rating_summary",
    "rating_trend",
]

"""What has been used and is left this month, on the allowance itself, and a
message when a set share of it is passed. Counted, never charged here."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.display import settings_display
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_usage_rating.models import TopUpState, UsageAllowance, UsageTopUp
from dotmac_usage_rating.periods import GIGABYTE, month_of, use_port
from dotmac_usage_rating.settings import WARN_AT

USED_SHARE: Final = NoticeDeclaration(
    code="usage_rating.share_used",
    label="Much of the month's data is used",
    variables=("share",),
    audiences=("customer",),
    outside=("customer",),
    sample={"share": "80"},
)
USED_SHARE_TEXT: Final = MessageText(
    USED_SHARE.code,
    "{share}% of this month's data is used",
    "You have used {share}% of the data included this month.",
)

#: ``(db, tenant_id, customer_id) -> the people to tell``; the app binds it.
PeopleOf = Callable[[Session, UUID, UUID], "Sequence[UUID]"]
_PEOPLE: list[PeopleOf] = []


def bind_people(port: PeopleOf | None) -> None:
    _PEOPLE[:] = [] if port is None else [port]


@dataclass(frozen=True, slots=True)
class MonthUse:
    used: int
    #: Included plus what was bought for this month.
    held: int

    @property
    def left(self) -> int:
        return max(0, self.held - self.used)


def month_use(db: Session, row: UsageAllowance, today: date) -> MonthUse | None:
    """``None``: the use is not known, which is not the same as none."""
    port = use_port()
    if port is None:
        return None
    first, _ = month_of(today)
    # use of days that were another customer's (the service was taken over) is
    # neither shown to this one nor counted against them
    theirs = port.others_days(
        db, row.tenant_id, row.service_id, row.customer_id, first, today
    )
    if theirs:
        first = max(theirs) + timedelta(days=1)
    used = (
        0
        if first > today
        else port.used_bytes(db, row.tenant_id, row.service_id, first, today)
    )
    if used is None:
        return None
    first, _ = month_of(today)
    bought = db.scalar(
        select(func.coalesce(func.sum(UsageTopUp.bytes), 0)).where(
            UsageTopUp.tenant_id == row.tenant_id,
            UsageTopUp.service_id == row.service_id,
            UsageTopUp.period_start == first,
            UsageTopUp.state == TopUpState.usable,
        )
    )
    return MonthUse(used, row.included_bytes + int(bought or 0))


def current_allowances(
    db: Session, tenant_id: UUID, today: date
) -> list[UsageAllowance]:
    """One per service: the newest that has begun."""
    rows = db.scalars(
        select(UsageAllowance)
        .where(
            UsageAllowance.tenant_id == tenant_id,
            UsageAllowance.effective_from <= today,
        )
        .order_by(UsageAllowance.effective_from)
    )
    newest = {row.service_id: row for row in rows}
    return [
        row for row in newest.values() if row.ends_from is None or today < row.ends_from
    ]


def _today(db: Session, tenant_id: UUID, now: datetime) -> date:
    return now.astimezone(settings_display(db, tenant_id).timezone).date()


def _column(db: Any, scope: Any, ids: Any, said: str) -> dict[Any, str]:
    out: dict[Any, str] = {}
    now = datetime.now(UTC)
    for row in db.scalars(select(UsageAllowance).where(UsageAllowance.id.in_(ids))):
        today = _today(db, row.tenant_id, now)
        current = {held.id for held in current_allowances(db, row.tenant_id, today)}
        if row.id not in current:
            continue
        found = month_use(db, row, today)
        out[row.id] = (
            ("not set up" if use_port() is None else "not known")
            if found is None
            else f"{getattr(found, said) / 1_000_000_000:.1f} GB"
        )
    return out


def _gigabytes(count: int) -> str:
    return f"{Decimal(count) / GIGABYTE:.1f}".removesuffix(".0") + " GB"


def words_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The running month in a sentence, for the customer and for staff."""
    out: dict[Any, str] = {}
    port = use_port()
    if port is None:
        return out
    now = datetime.now(UTC)
    for row in db.scalars(select(UsageAllowance).where(UsageAllowance.id.in_(ids))):
        today = _today(db, row.tenant_id, now)
        current = {held.id for held in current_allowances(db, row.tenant_id, today)}
        found = month_use(db, row, today) if row.id in current else None
        if found is None:
            continue
        extra = max(found.used - found.held, 0)
        if row.most_extra_bytes is not None:
            extra = min(extra, row.most_extra_bytes)
        said = (
            f"Used {_gigabytes(found.used)}, included {_gigabytes(found.held)}, "
            f"extra {_gigabytes(extra)}."
        )
        first, _ = month_of(today)
        theirs = port.others_days(
            db, row.tenant_id, row.service_id, row.customer_id, first, today
        )
        if theirs:
            first = max(theirs) + timedelta(days=1)
        if first <= today and (
            port.unclear_bytes(db, row.tenant_id, row.service_id, first, today)
            or port.unread_days(db, row.tenant_id, row.service_id, first, today)
        ):
            said += " Some use could not be confirmed and is not charged."
        out[row.id] = said
    return out


def used_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return _column(db, scope, ids, "used")


def left_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return _column(db, scope, ids, "left")


def shares(said: str) -> list[int]:
    """The shares to tell at; anything unreadable is left out."""
    return sorted(
        {
            int(word)
            for word in (part.strip() for part in said.split(","))
            if word.isdigit() and 0 < int(word) <= 100
        }
    )


def warn_usage(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    if running_job() is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        said = resolve_value(db, WARN_AT.domain, WARN_AT.key, tenant_id=tenant_id)
        steps = shares(str(said or ""))
        today = _today(db, tenant_id, now)
        ids = [row.id for row in current_allowances(db, tenant_id, today)]
    if not steps or not _PEOPLE:
        return JobOutcome(counters={"told": 0, "failed": 0})
    told, failed, codes = 0, 0, set()
    for allowance_id in ids:
        try:
            with sessions.transaction() as db:
                row = db.get(UsageAllowance, allowance_id)
                found = None if row is None else month_use(db, row, today)
                if row is None or found is None or found.held <= 0:
                    continue
                port = use_port()
                if port is not None and port.others_days(
                    db,
                    tenant_id,
                    row.service_id,
                    row.customer_id,
                    month_of(today)[0],
                    today,
                ):
                    continue  # another's use is in the figure: not theirs to read
                passed = [s for s in steps if found.used * 100 >= s * found.held]
                if not passed:
                    continue
                people = list(_PEOPLE[0](db, tenant_id, row.customer_id))
                if people:
                    told += raise_notice(
                        db,
                        tenant_id,
                        USED_SHARE.code,
                        key=f"usage:{row.service_id}:{month_of(today)[0]}:{passed[-1]}",
                        values={"share": str(passed[-1])},
                        audiences={"customer": people},
                        now=now,
                    )
        except Exception as error:  # listed; the other services are done
            failed += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    return JobOutcome(
        detail=" ".join(sorted(codes)) or None,
        counters={"told": told, "failed": failed},
    )


__all__ = [
    "USED_SHARE",
    "USED_SHARE_TEXT",
    "MonthUse",
    "bind_people",
    "left_column",
    "month_use",
    "shares",
    "used_column",
    "warn_usage",
    "words_column",
]

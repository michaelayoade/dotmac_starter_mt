"""Billing a project's time: approved hours, each at the rate of the day it was
worked, become an invoice draft that a person then looks at and issues.

A draft owes nothing and books nothing. Each entry remembers the draft line it
went into, so it is billed once; if that line is no longer there it may be
billed again. Hours a person billed by hand, or won't bill, they mark so, and
may take the mark back. Hours that are on a draft or marked are not sent back:
a correction is a credit, or a new line on the next invoice, made by a person.
Whoever holds the invoices makes the draft
(``bind_time_billing``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import TimeStatus
from dotmac_projects.definitions import PROJECT_CHANGE, TimeEntry
from dotmac_projects.models import Project, ProjectBillingRate


@dataclass(frozen=True, slots=True)
class TimeLine:
    description: str
    hours: Decimal
    rate: Decimal
    first: date
    last: date


@dataclass(frozen=True, slots=True)
class TimeBill:
    """What is asked of the invoices: one line for each rate."""

    customer_party: UUID
    currency: str
    tax_category: str
    lines: tuple[TimeLine, ...]
    #: The project's name, for the draft's note.
    project: str = ""


@dataclass(frozen=True, slots=True)
class TimeBilling:
    #: ``draft(ctx, asked) -> the id of each line, in order``; refusals are
    #: ``ActionRefused``.
    draft: Callable[[ListContext, TimeBill], Sequence[UUID]]
    #: ``gone(db, tenant, line ids)``: those that are no longer there.
    gone: Callable[[Session, UUID, set[UUID]], set[UUID]]


_BILLING: list[TimeBilling] = []


def bind_time_billing(billing: TimeBilling | None) -> None:
    _BILLING[:] = [] if billing is None else [billing]


def on_a_draft(db: Session, tenant_id: UUID, held: set[UUID]) -> set[UUID]:
    """Of these draft lines, those still there. With nobody to ask, all are."""
    if not held or not _BILLING:
        return held
    return held - _BILLING[0].gone(db, tenant_id, held)


def _priced_already(entry: Any, there: set[UUID], rates: Sequence[Any]) -> bool:
    """Billed: on a draft line, or marked where a rate held on its day."""
    return entry.billed_line_id in there or (
        entry.closed_note is not None and rate_on(rates, entry.worked_on) is not None
    )


def waiting(entries: Sequence[Any], there: set[UUID]) -> list[Any]:
    """The approved hours a next draft would take: on no draft line that is
    still there, and not marked."""
    return [
        e for e in entries if e.closed_note is None and e.billed_line_id not in there
    ]


def lines_for(
    name: str, groups: Sequence[tuple[Decimal, Sequence[tuple[date, Decimal]]]]
) -> tuple[TimeLine, ...]:
    """One line for each rate, from ``(rate, [(day, hours)])``. The lines of an
    invoice are for one period, so each carries the whole of it and names its
    own days."""
    days = [day for _, found in groups for day, _ in found]
    first, last = min(days), max(days)
    return tuple(
        TimeLine(
            description=(
                f"Time on {name}"[:440]
                + f", {min(d for d, _ in found).isoformat()}"
                + f" to {max(d for d, _ in found).isoformat()}"
            ),
            hours=sum((h for _, h in found), Decimal(0)),
            rate=rate,
            first=first,
            last=last,
        )
        for rate, found in groups
    )


def billed_lines(db: Session, tenant_id: UUID, lines: set[UUID]) -> set[UUID]:
    """Of these draft lines, those recorded time was billed on."""
    return set(
        db.scalars(
            select(TimeEntry.billed_line_id).where(
                TimeEntry.tenant_id == tenant_id, TimeEntry.billed_line_id.in_(lines)
            )
        )
    )


def rate_on(rates: Sequence[Any], day: date) -> Any | None:
    """The rate that holds on ``day``: the newest from that day or before."""
    found = [r for r in rates if r.holds_from <= day]
    return max(found, key=lambda r: r.holds_from) if found else None


def reprices(
    rates: Sequence[Any],
    hours: Sequence[tuple[date, bool]],
    holds_from: date,
    today: date,
) -> bool:
    """Whether a rate from ``holds_from`` would change what hours already worked
    cost. ``hours`` is ``(day, billed)``. Hours before today that have a price
    keep it, and so does everything billed."""
    later = min(
        (r.holds_from for r in rates if r.holds_from > holds_from), default=None
    )
    return any(
        holds_from <= day
        and (later is None or day < later)
        and (billed or (day < today and rate_on(rates, day) is not None))
        for day, billed in hours
    )


_NOT_HERE: Final = T("projects.bill.not_here", "Time can't be billed here.")
_NO_RATE: Final = T(
    "projects.bill.no_rate", "Set the customer and an agreed hourly rate first."
)
_OLDER: Final = T(
    "projects.bill.older", "Some approved hours are older than the first rate."
)
_NOTHING: Final = T("projects.bill.nothing", "No approved hours wait to be billed.")
_NOT_MARKED: Final = T("projects.bill.not_marked", "These hours carry no mark.")
_PAST: Final = T(
    "projects.rate.past",
    "That date would change the price of hours already worked. Choose a later one.",
)
_CURRENCY: Final = T("projects.rate.currency", "A project has one currency.")
_RATE: Final = T(
    "projects.rate.bad", "Give a rate above zero and a three-letter currency."
)


def _project(ctx: ListContext, record_id: UUID) -> Project:
    """Locked: one rate or one bill at a time for a project."""
    project = ctx.db.scalar(
        select(Project)
        .where(Project.tenant_id == ctx.tenant_id, Project.id == record_id)
        .with_for_update()
    )
    if project is None:
        raise ActionRefused(_NOT_HERE)
    return project


def _rates(ctx: ListContext, record_id: UUID) -> list[ProjectBillingRate]:
    return list(
        ctx.db.scalars(
            select(ProjectBillingRate)
            .where(
                ProjectBillingRate.tenant_id == ctx.tenant_id,
                ProjectBillingRate.project_id == record_id,
            )
            .order_by(ProjectBillingRate.holds_from)
        )
    )


def _set_rate(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    holds_from = values.get("holds_from")
    if isinstance(holds_from, str):
        holds_from = date.fromisoformat(holds_from)
    code = str(values.get("rate_currency") or "").strip().upper()
    rate = Decimal(str(values.get("hourly_rate") or 0))
    if holds_from is None or rate <= 0 or len(code) != 3 or not code.isalpha():
        raise ActionRefused(_RATE)
    _project(ctx, record_id)
    rates = _rates(ctx, record_id)
    if any(r.currency != code for r in rates):
        raise ActionRefused(_CURRENCY)
    entries = ctx.db.scalars(
        select(TimeEntry)
        .where(
            TimeEntry.tenant_id == ctx.tenant_id,
            TimeEntry.project_id == record_id,
        )
        .with_for_update()
    ).all()
    held = {e.billed_line_id for e in entries if e.billed_line_id is not None}
    there = on_a_draft(ctx.db, ctx.tenant_id, held)
    hours = [(e.worked_on, _priced_already(e, there, rates)) for e in entries]
    if reprices(rates, hours, holds_from, company_day(ctx.db, ctx.tenant_id, ctx.now)):
        raise ActionRefused(_PAST)
    row = next((r for r in rates if r.holds_from == holds_from), None)
    if row is None:
        row = ProjectBillingRate(
            tenant_id=ctx.tenant_id, project_id=record_id, holds_from=holds_from
        )
        ctx.db.add(row)
    row.currency, row.rate = code, rate
    ctx.db.flush()


def _rates_shown(ctx: ListContext, record_id: UUID) -> list[tuple[T, str | None]]:
    return [
        (
            T("projects.rate.held", "Rate"),
            f"{r.currency} {r.rate.normalize():f} from {r.holds_from.isoformat()}",
        )
        for r in _rates(ctx, UUID(str(record_id)))
    ]


def _may(ctx: ListContext) -> bool:
    """Somebody holds the invoices; the right is the action's own."""
    return bool(_BILLING)


def _approved(ctx: ListContext, record_id: UUID, *, lock: bool) -> list[Any]:
    """The approved hours still waiting, in the order of the days."""
    query = (
        select(TimeEntry)
        .where(
            TimeEntry.tenant_id == ctx.tenant_id,
            TimeEntry.project_id == record_id,
            TimeEntry.status == TimeStatus.APPROVED.value,
        )
        .order_by(TimeEntry.worked_on, TimeEntry.id)
    )
    entries = ctx.db.scalars(query.with_for_update() if lock else query).all()
    held = {e.billed_line_id for e in entries if e.billed_line_id is not None}
    return waiting(entries, on_a_draft(ctx.db, ctx.tenant_id, held))


def _by_rate(
    rates: Sequence[Any], entries: Sequence[Any]
) -> list[tuple[Any, list[Any]]]:
    """``(rate or None, entries)``; in the order of the days, so each rate's
    hours stand together."""
    return [
        (rate, [entry for entry, _ in found])
        for rate, found in groupby(
            ((e, rate_on(rates, e.worked_on)) for e in entries),
            key=lambda pair: pair[1],
        )
    ]


def _waiting_shown(ctx: ListContext, record_id: UUID) -> list[tuple[T, str | None]]:
    """Before either press: the hours, rate and amount of each rate."""
    project_id = UUID(str(record_id))  # a form gives the id as text
    rates = _rates(ctx, project_id)
    shown = []
    for rate, found in _by_rate(rates, _approved(ctx, project_id, lock=False)):
        hours = sum((e.hours for e in found), Decimal(0))
        said = (
            f"{found[0].worked_on.isoformat()} to "
            f"{found[-1].worked_on.isoformat()}: {hours.normalize():f} h"
        )
        if rate is not None:
            said += (
                f" at {rate.currency} {rate.rate.normalize():f}"
                f" = {(hours * rate.rate).normalize():f}"
            )
        shown.append((T("projects.bill.waiting", "Waiting"), said))
    return shown


def _bill(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not _may(ctx):
        raise ActionRefused(_NOT_HERE)
    project = _project(ctx, record_id)
    rates = _rates(ctx, record_id)
    if project.customer_id is None or not rates:
        raise ActionRefused(_NO_RATE)
    entries = _approved(ctx, record_id, lock=True)
    if not entries:
        raise ActionRefused(_NOTHING)
    groups = _by_rate(rates, entries)
    if any(rate is None for rate, _ in groups):
        raise ActionRefused(_OLDER)
    made = _BILLING[0].draft(
        ctx,
        TimeBill(
            customer_party=project.customer_id,
            currency=rates[0].currency,
            tax_category=str(values.get("tax_category") or "").strip(),
            project=project.name,
            lines=lines_for(
                project.name,
                [
                    (rate.rate, [(e.worked_on, e.hours) for e in found])
                    for rate, found in groups
                ],
            ),
        ),
    )
    for (_, found), line_id in zip(groups, made, strict=True):
        for entry in found:
            entry.billed_line_id = line_id
    ctx.db.flush()


def _covered(entries: Sequence[Any]) -> dict[str, str]:
    """What an opened form has seen: each waiting entry and its hours. One more,
    or one changed, and the press is refused and the form drawn again."""
    return {str(e.id): f"{e.hours.normalize():f}" for e in entries}


def _waiting_covers(ctx: ListContext, record_id: UUID) -> dict[str, str]:
    return _covered(_approved(ctx, record_id, lock=False))


def _close_now(ctx: ListContext, record_id: UUID) -> dict[str, Any]:
    found = _approved(ctx, record_id, lock=False)
    # the reason is typed; the day is the last one waiting
    return {"billed_as": "", "up_to": found[-1].worked_on if found else None}


def _close(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The approved hours waiting up to a day are billed elsewhere, or not to be
    billed."""
    if not _may(ctx):
        raise ActionRefused(_NOT_HERE)
    said = str(values.get("billed_as") or "").strip()[:200]
    up_to = values.get("up_to")
    if isinstance(up_to, str):
        up_to = date.fromisoformat(up_to) if up_to else None
    _project(ctx, record_id)
    entries = [
        e
        for e in _approved(ctx, record_id, lock=True)
        if up_to is not None and e.worked_on <= up_to
    ]
    if not said or not entries:
        raise ActionRefused(_NOTHING)
    for entry in entries:
        entry.closed_note = said
    ctx.db.flush()


def _take_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not _may(ctx):
        raise ActionRefused(_NOT_HERE)
    found = ctx.db.scalar(
        select(TimeEntry.project_id).where(
            TimeEntry.tenant_id == ctx.tenant_id, TimeEntry.id == record_id
        )
    )
    if found is None:
        raise ActionRefused(_NOT_HERE)
    _project(ctx, found)  # in the order of every other press: project, hours
    entry = ctx.db.scalar(
        select(TimeEntry)
        .where(TimeEntry.tenant_id == ctx.tenant_id, TimeEntry.id == record_id)
        .with_for_update()
    )
    if entry is None or entry.closed_note is None:
        raise ActionRefused(_NOT_MARKED)
    entry.closed_note = None
    ctx.db.flush()


AGREED_RATE: Final = action(
    "billing_rate",
    T("projects.action.billing_rate", "Agreed hourly rate"),
    PROJECT_CHANGE,
    _set_rate,
    ask=(
        ActionField(
            "holds_from",
            T("projects.rate.from", "Holds from"),
            "date",
            required=True,
        ),
        ActionField(
            "rate_currency",
            T("projects.rate.currency_code", "Currency"),
            "text",
            required=True,
            max_length=3,
        ),
        ActionField(
            "hourly_rate",
            T("projects.rate.rate", "Rate per hour"),
            "number",
            required=True,
            min_value=0,
        ),
    ),
    shows=_rates_shown,
    more=True,
    refusals=(_NOT_HERE, _PAST, _CURRENCY, _RATE),
)

BILL_TIME: Final = action(
    "bill_time",
    T("projects.action.bill_time", "Bill the time"),
    PROJECT_CHANGE,
    _bill,
    ask=(
        ActionField(
            "tax_category",
            T("projects.bill.tax_category", "Tax category"),
            "text",
            required=True,
            max_length=80,
        ),
    ),
    confirm=T(
        "projects.action.bill_time.effect",
        "Approved hours not billed yet become an invoice draft, not issued.",
    ),
    covers=_waiting_covers,
    shows=_waiting_shown,
    when=_may,
    refusals=(_NOT_HERE, _NO_RATE, _OLDER, _NOTHING),
)

CLOSE_TIME: Final = action(
    "close_time",
    T("projects.action.close_time", "Billed elsewhere or not billed"),
    PROJECT_CHANGE,
    _close,
    ask=(
        ActionField(
            "billed_as",
            T("projects.bill.billed_as", "Invoice number, or why not billed"),
            "text",
            required=True,
            max_length=200,
        ),
        ActionField(
            "up_to",
            T("projects.bill.up_to", "Up to and including"),
            "date",
            required=True,
        ),
    ),
    now=_close_now,
    covers=_waiting_covers,
    shows=_waiting_shown,
    when=_may,
    more=True,
    refusals=(_NOT_HERE, _NOTHING),
)

TAKE_BACK_TIME: Final = action(
    "not_billed_after_all",
    T("projects.action.take_back", "Not billed after all"),
    PROJECT_CHANGE,
    _take_back,
    confirm=T(
        "projects.action.take_back.effect",
        "These hours go into the next draft again.",
    ),
    applies_to=lambda row: bool(row.get("closed_note")),
    when=_may,
    bulk=True,
    refusals=(_NOT_HERE, _NOT_MARKED),
)

__all__ = [
    "AGREED_RATE",
    "BILL_TIME",
    "CLOSE_TIME",
    "TAKE_BACK_TIME",
    "TimeBill",
    "TimeBilling",
    "TimeLine",
    "billed_lines",
    "bind_time_billing",
    "lines_for",
    "on_a_draft",
    "waiting",
]

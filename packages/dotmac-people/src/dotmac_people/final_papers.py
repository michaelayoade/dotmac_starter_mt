"""Somebody who has left reads their last payslip and letters by a link, with a
code to a private address they confirmed themselves while employed. They sign
in nowhere and get no rights. Switched off until the company switches it on.

Each paper comes from the module that owns it, with its own link purpose and its
own right to send it; a button on the staff record makes those the person
pressing may make, and says which it leaves out."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import access_links
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.doctype_resource import OwnLink
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.outside_switches import link_open
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.record_actions import ShownOnce, give
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.web_surfaces import WebRouteRef
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.models import Employee
from dotmac_people.records import EmploymentPeriod, LeavingNotice
from dotmac_people.settings import (
    COMPANY_MAIL_DOMAINS,
    FINAL_PAPERS_ADDRESS,
    FINAL_PAPERS_BY_LINK,
)

FINAL_PAPERS: Final = "people.final_papers"

#: ``(db, tenant_id, party_id)`` -> what the person confirmed themselves and
#: nobody changed since, ``(address, since)``, the oldest first.
Confirmed = Callable[[Session, UUID, UUID], Sequence[tuple[str, datetime]]]


@dataclass(frozen=True, slots=True)
class FinalPaper:
    code: str
    label: str
    purpose: access_links.LinkPurpose
    #: ``(db, tenant_id, period_id)``: there is something to read.
    ready: Callable[[Session, UUID, UUID], bool]
    confirmed: Confirmed
    #: ``(db, tenant_id, period_id)``: each thing that would be read, by name.
    listed: Callable[[Session, UUID, UUID], Sequence[str]] | None = None


#: The page where a person adds an address, or stops using one.
ADDRESS_PAGE: Final = OwnLink(
    "Your private addresses", WebRouteRef("access_admin", "access", "account")
)


OFF: Final = T("people.papers.off", "Sending by link is switched off")
SELF: Final = T("people.papers.self", "Somebody else sends your papers")
NOT_ENDED: Final = T("people.papers.not_ended", "Their sign-in has not ended yet")
NO_ADDRESS: Final = T(
    "people.papers.no_address",
    "No private address they confirmed: give the papers on paper",
)
TOO_NEW: Final = T(
    "people.papers.too_new", "The address was confirmed too recently; try later"
)
NO_BASE: Final = T(
    "people.papers.no_base", "Set the web address and the company's mail domains"
)
NOTHING: Final = T("people.papers.nothing", "Nothing could be sent")
LINKS_OFF: Final = T(
    "people.papers.links_off",
    "Links to these papers are switched off under 'What people outside can do'",
)
REFUSALS: Final = (
    OFF,
    SELF,
    NOT_ENDED,
    NO_ADDRESS,
    TOO_NEW,
    NO_BASE,
    NOTHING,
    LINKS_OFF,
)


def _said(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve(db, spec, tenant_id=tenant_id)


def switched_on(db: Session, tenant_id: UUID) -> bool:
    return bool(_said(db, tenant_id, FINAL_PAPERS_BY_LINK))


def company_domains(db: Session, tenant_id: UUID) -> frozenset[str]:
    said = str(_said(db, tenant_id, COMPANY_MAIL_DOMAINS) or "")
    return frozenset(
        part.strip().lstrip("@").lower()
        for part in said.replace(",", " ").split()
        if part.strip().lstrip("@")
    )


def private_address(
    found: Sequence[tuple[str, datetime]], domains: frozenset[str], signs_in: str
) -> tuple[str, datetime] | None:
    """The first confirmed address that is not the company's. With no company
    domain said, none can be told apart, so there is none."""
    if not domains:
        return None
    for address, since in found:
        domain = address.rpartition("@")[2].lower()
        theirs = any(domain == own or domain.endswith(f".{own}") for own in domains)
        if not theirs and address.lower() != signs_in.strip().lower():
            return address, since
    return None


def private_of(db: Session, tenant_id: UUID, party_id: UUID) -> str:
    """The private address this person confirmed, as whichever composed paper
    reads it; "" where there is none, or no module here can say."""
    try:
        papers = _papers()
    except ContributionError:  # nothing composed
        return ""
    if not papers:
        return ""
    found = held(db, tenant_id, party_id, papers[0].confirmed)
    return "" if found is None else found[0]


def masked(address: str) -> str:
    name, _, domain = address.partition("@")
    head, dot, end = domain.rpartition(".")
    return f"{name[:1]}***@{head[:1]}***{dot}{end}"


def period_of(db: Session, tenant_id: UUID, employee_id: UUID) -> Any:
    return db.scalar(
        select(EmploymentPeriod)
        .where(
            EmploymentPeriod.tenant_id == tenant_id,
            EmploymentPeriod.employee_id == employee_id,
            EmploymentPeriod.taken_back_at.is_(None),
        )
        .order_by(EmploymentPeriod.ended_on.desc())
        .limit(1)
    )


def ended(db: Session, tenant_id: UUID, period_id: UUID) -> tuple[Any, Any] | None:
    """``(period, employee)`` while that ended employment is the person's last
    word: access ended and not taken on again."""
    period = db.get(EmploymentPeriod, period_id)
    if period is None or period.tenant_id != tenant_id or period.closed_at is None:
        return None
    employee = db.get(Employee, period.employee_id)
    latest = period_of(db, tenant_id, period.employee_id)
    if (
        employee is None
        or latest is None
        or latest.id != period.id
        or period.ended_on < period.started_on  # never started: no papers
        or employee.date_of_leaving != period.ended_on
        or employee.status not in work.ENDED
    ):
        return None
    return period, employee


def held(
    db: Session, tenant_id: UUID, party_id: UUID, confirmed: Confirmed
) -> tuple[str, datetime] | None:
    person = db.get(Party, party_id)
    return private_address(
        confirmed(db, tenant_id, party_id),
        company_domains(db, tenant_id),
        "" if person is None else person.email or "",
    )


def address_of(confirmed: Confirmed) -> Callable[..., Any]:
    """For a link purpose whose record is an ended employment."""

    def of(db: Session, tenant_id: UUID, period_id: UUID) -> Any:
        found = ended(db, tenant_id, period_id)
        if found is None:
            return None
        address = held(db, tenant_id, found[1].party_id, confirmed)
        if address is None:
            return None
        return access_links.HeldAddress(*address)

    return of


def show(db: Session, tenant_id: UUID, period_id: UUID) -> dict[str, object] | None:
    found = ended(db, tenant_id, period_id) if switched_on(db, tenant_id) else None
    return None if found is None else {"ended_on": found[0].ended_on}


def letters_since(
    db: Session, tenant_id: UUID, employee_id: UUID, ended_on: date
) -> date:
    """From the notice they left on; without one, from the last day."""
    given = db.scalar(
        select(LeavingNotice.given_on)
        .where(
            LeavingNotice.tenant_id == tenant_id,
            LeavingNotice.employee_id == employee_id,
            LeavingNotice.taken_on.is_not(None),
        )
        .order_by(LeavingNotice.given_on.desc())
        .limit(1)
    )
    return ended_on if given is None else min(given, ended_on)


def _leaving(db: Session, tenant_id: UUID, person: UUID) -> bool:
    employee = work.staff_of(db, tenant_id, person)
    if employee is None or not switched_on(db, tenant_id):
        return False
    if employee.date_of_leaving is not None:
        return True
    return (
        db.scalar(
            select(LeavingNotice.id).where(
                LeavingNotice.tenant_id == tenant_id,
                LeavingNotice.employee_id == employee.id,
                LeavingNotice.withdrawn_on.is_(None),
            )
        )
        is not None
    )


def goes_to(
    confirmed: Confirmed,
) -> Callable[[Session, UUID, UUID], list[tuple[str, str]]]:
    """From the notice on the person sees which address it is, so that one they
    gave up can be stopped while they still can."""

    def lines(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
        if not _leaving(db, tenant_id, person):
            return []
        address = held(db, tenant_id, person, confirmed)
        if address is None:
            return []
        return [("Your final papers go to", masked(address[0]))]

    return lines


def missing(
    confirmed: Confirmed,
) -> Callable[[ListContext, UUID], list[tuple[str, str]]]:
    """Asked on "My details" from the notice on: after the last day nobody can
    add an address."""

    def lines(ctx: ListContext, person: UUID) -> list[tuple[str, str]]:
        db, tenant_id = ctx.db, ctx.tenant_id
        if not _leaving(db, tenant_id, person):
            return []
        if held(db, tenant_id, person, confirmed) is not None:
            return []
        return [
            (
                "Private e-mail for your final papers",
                "add it under your private addresses",
            )
        ]

    return lines


# ── the buttons ─────────────────────────────────────────────────────────────


def _papers() -> list[FinalPaper]:
    return [p for p in active_contributions(FINAL_PAPERS) if isinstance(p, FinalPaper)]


def _may(ctx: ListContext, right: str) -> bool:
    if ctx.can(right):
        return True
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    if tenant is None or not isinstance(ctx.actor, Party):
        return False
    try:
        return authorize_party(ctx.db, tenant=tenant, party=ctx.actor, code=right)
    except UndeclaredPermissionError:
        return False


def _person(ctx: ListContext, employee_id: UUID) -> Any:
    employee = ctx.db.get(Employee, employee_id)
    if employee is None or employee.tenant_id != ctx.tenant_id:
        raise ActionRefused(NOT_ENDED)
    return employee


def _hours(ctx: ListContext, paper: FinalPaper) -> int:
    return int(_said(ctx.db, ctx.tenant_id, paper.purpose.settings()[1]))


def _usable_from(ctx: ListContext, paper: FinalPaper, since: datetime) -> datetime:
    return since + timedelta(hours=_hours(ctx, paper))


def preview(ctx: ListContext, record_id: str) -> list[tuple[T, str]]:
    """What the sender sees before pressing."""
    employee = _person(ctx, UUID(record_id))
    papers = _papers()
    if not switched_on(ctx.db, ctx.tenant_id):
        return [(T("people.papers.sending", "Sending by link"), "switched off")]
    if not papers:
        return [(T("people.papers.sending", "Sending by link"), "nothing to send")]
    address = held(ctx.db, ctx.tenant_id, employee.party_id, papers[0].confirmed)
    said = "no private address: on paper" if address is None else masked(address[0])
    lines = [(T("people.papers.to", "Sent to"), said)]
    if address is not None:
        day = _usable_from(ctx, papers[0], address[1])
        if day > ctx.now:
            lines.append(
                (T("people.papers.from", "Can be sent from"), f"{day:%Y-%m-%d}")
            )
    period = period_of(ctx.db, ctx.tenant_id, employee.id)
    for paper in papers:
        if not _may(ctx, paper.purpose.right):
            state = "left out: you may not send it"
        elif period is None or not paper.ready(ctx.db, ctx.tenant_id, period.id):
            state = "left out: nothing to read yet"
        else:
            state = "will be sent"
            if paper.listed is not None:
                names = paper.listed(ctx.db, ctx.tenant_id, period.id)
                state = f"will be sent: {'; '.join(names)}"
        lines.append((T(f"people.papers.{paper.purpose.code}", paper.label), state))
    return lines


def send(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    db, tenant_id = ctx.db, ctx.tenant_id
    if not switched_on(db, tenant_id):
        raise ActionRefused(OFF)
    employee = _person(ctx, record_id)
    actor = UUID(ctx.actor_id)
    if employee.party_id == actor:
        raise ActionRefused(SELF)
    period = period_of(db, tenant_id, employee.id)
    if period is None or ended(db, tenant_id, period.id) is None:
        raise ActionRefused(NOT_ENDED)
    base = str(_said(db, tenant_id, FINAL_PAPERS_ADDRESS) or "").strip().rstrip("/")
    if not base.startswith("https://") or not company_domains(db, tenant_id):
        raise ActionRefused(NO_BASE)
    sent = 0
    off: list[Any] = []
    for paper in _papers():
        purpose = paper.purpose
        if not _may(ctx, purpose.right) or not paper.ready(db, tenant_id, period.id):
            continue
        if not link_open(db, tenant_id, purpose):
            off.append(purpose)  # one paper's switch never stops the others
            continue
        address = held(db, tenant_id, employee.party_id, paper.confirmed)
        if address is None:
            raise ActionRefused(NO_ADDRESS)
        if _usable_from(ctx, paper, address[1]) > ctx.now:
            raise ActionRefused(TOO_NEW)
        # one live link for each paper
        access_links.end_links(
            db, tenant_id=tenant_id, purpose=purpose.code, record_id=period.id
        )
        try:
            path = access_links.make_link(
                db,
                tenant_id=tenant_id,
                purpose=purpose.code,
                record_id=period.id,
                by=actor,
            )
        except access_links.LinkError:
            raise ActionRefused(NOTHING) from None
        days = int(_said(db, tenant_id, purpose.settings()[0]))
        where, _, token = path.partition("#")
        create_dispatch(
            db,
            tenant_id,
            idempotency_key=f"final-paper:{purpose.code}:{period.id}:{ctx.key}",
            on_conflict="return_existing",
            channel="email",
            category="account.access",
            address=address[0],
            subject=paper.label,
            text=(
                "Open this link; a code is then sent to this address.\n"
                f"{base}{where}#{{secret}}\n"
            ),
            secret=token,
            secret_until=datetime.now(UTC) + timedelta(days=days),
            template_provenance="people:final_papers",
        )
        sent += 1
    if not sent:
        raise ActionRefused(LINKS_OFF if off else NOTHING)
    if off:
        _say_left_out(ctx, ", ".join(purpose.title.default for purpose in off))


def _say_left_out(ctx: ListContext, names: str) -> None:
    """The answer to the send names what didn't go. A road that takes no answer
    (the API) has sent the others and says nothing."""
    with suppress(ActionForbidden):
        give(
            "send_final_papers",
            lambda: ShownOnce("Not sent, its link is switched off", names),
        )


def take_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    employee = _person(ctx, record_id)
    period = period_of(ctx.db, ctx.tenant_id, employee.id)
    if period is None:
        raise ActionRefused(NOTHING)
    for paper in _papers():
        if _may(ctx, paper.purpose.right):
            access_links.end_links(
                ctx.db,
                tenant_id=ctx.tenant_id,
                purpose=paper.purpose.code,
                record_id=period.id,
            )


__all__ = [
    "ADDRESS_PAGE",
    "FINAL_PAPERS",
    "REFUSALS",
    "Confirmed",
    "FinalPaper",
    "address_of",
    "ended",
    "goes_to",
    "letters_since",
    "masked",
    "missing",
    "preview",
    "private_address",
    "send",
    "show",
    "take_back",
]

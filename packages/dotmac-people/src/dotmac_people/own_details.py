"""What is still missing about a staff member: shown to the person on "My
details" and to staff on the person's record. Never a value, only what there is
to give."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from hashlib import sha256
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype_resource import OwnDetail, OwnDo, OwnLink, OwnTable
from dotmac_kernel.lists import ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import number_changes, planning, work
from dotmac_people.models import Employee
from dotmac_people.records import (
    EmployeePrivate,
    HandbookAcknowledgement,
    HandbookDocument,
    JobDescription,
    JobDescriptionRead,
)

DETAILS_MISSING = "people.details_missing"

_NUMBERS = (
    ("tax_secret_sealed", "Tax number"),
    ("pension_secret_sealed", "Pension number"),
    ("identity_secret_sealed", "Identity number"),
)


@dataclass(frozen=True, slots=True)
class DetailsMissing:
    """What another module still needs from a person."""

    code: str
    #: ``(ctx, person_party)`` -> ``(what, what is wrong with it)``; "" where
    #: ``what`` is the whole line. The giver asks its own right.
    missing: Callable[[Any, UUID], Sequence[tuple[str, str]]]
    #: Said on the person's own page only: nothing is missing.
    shown: Callable[[Session, UUID, UUID], Sequence[tuple[str, str]]] | None = None
    #: Said on their staff record only, to those who keep it.
    told: Callable[[Session, UUID, UUID], Sequence[tuple[str, str]]] | None = None
    #: Where they see to it, offered while either has something to say.
    link: OwnLink | None = None
    #: The rights ``missing`` asks, so that the page knows who holds them.
    asks_rights: tuple[str, ...] = ()


def _unread(db: Session, tenant_id: UUID, employee_id: UUID) -> list[HandbookDocument]:
    read = select(HandbookAcknowledgement.document_id).where(
        HandbookAcknowledgement.tenant_id == tenant_id,
        HandbookAcknowledgement.employee_id == employee_id,
    )
    return list(
        db.scalars(
            select(HandbookDocument)
            .where(
                HandbookDocument.tenant_id == tenant_id,
                HandbookDocument.status == "published",
                HandbookDocument.id.not_in(read),
            )
            .order_by(HandbookDocument.title, HandbookDocument.edition)
        )
    )


def read_rows(
    confirmed: Sequence[tuple[HandbookDocument, datetime]],
    published: Sequence[HandbookDocument],
    zone: tzinfo = UTC,
) -> tuple[tuple[str, str, str, str], ...]:
    """``(title, edition, which, text)``: each edition the person confirmed, and
    beside it the one of that title in force now where that is another.
    ``published`` is newest first."""
    now: dict[str, HandbookDocument] = {}
    for doc in published:
        now.setdefault(doc.title, doc)
    seen = {doc.id for doc, _ in confirmed}
    rows: list[tuple[str, str, str, str]] = []
    said: set[str] = set()
    for doc, at in sorted(confirmed, key=lambda one: (one[0].title, one[1])):
        current = now.get(doc.title)
        which = f"confirmed on {at.astimezone(zone).date().isoformat()}"
        if current is not None and current.id == doc.id:
            which += ", in force"
        rows.append((doc.title, doc.edition, which, doc.body))
        if current is not None and current.id not in seen and doc.title not in said:
            said.add(doc.title)
            rows.append((current.title, current.edition, "in force now", current.body))
    return tuple(rows)


def _read(
    db: Session, tenant_id: UUID, employee_id: UUID
) -> tuple[tuple[str, str, str, str], ...]:
    confirmed = db.execute(
        select(HandbookDocument, HandbookAcknowledgement.read_at)
        .join(
            HandbookAcknowledgement,
            HandbookAcknowledgement.document_id == HandbookDocument.id,
        )
        .where(
            HandbookAcknowledgement.tenant_id == tenant_id,
            HandbookAcknowledgement.employee_id == employee_id,
            HandbookDocument.tenant_id == tenant_id,
        )
    ).all()
    if not confirmed:
        return ()
    published = db.scalars(
        select(HandbookDocument)
        .where(
            HandbookDocument.tenant_id == tenant_id,
            HandbookDocument.status == "published",
        )
        .order_by(HandbookDocument.created_at.desc())
    ).all()
    return read_rows(
        [(row[0], row[1]) for row in confirmed],
        published,
        company_zone(db, tenant_id),
    )


def missing(ctx: Any, employee: Employee) -> list[tuple[str, str]]:
    db, tenant_id = ctx.db, ctx.tenant_id
    row = db.scalar(
        select(EmployeePrivate).where(
            EmployeePrivate.tenant_id == tenant_id,
            EmployeePrivate.employee_id == employee.id,
        )
    )
    waiting = number_changes.waiting(db, tenant_id, employee.id)
    found = [(words, "waits for HR") for words in waiting.values()]
    found += [
        (words, "not given")
        for column, words in _NUMBERS
        if column not in waiting and (row is None or getattr(row, column) is None)
    ]
    found += [
        (f"{doc.title} ({doc.edition})", "not read")
        for doc in _unread(db, tenant_id, employee.id)
    ]
    for source in active_contributions(DETAILS_MISSING):
        found += source.missing(  # type: ignore[attr-defined]
            ctx, employee.party_id
        )
    return found


def own_record(ctx: ListContext, record_id: UUID) -> OwnDetail:
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if mine is None:
        return OwnDetail()
    unread = _unread(ctx.db, ctx.tenant_id, mine.id)
    said = number_changes.refused(ctx.db, ctx.tenant_id, mine.id)
    links: list[OwnLink] = []
    for source in active_contributions(DETAILS_MISSING):
        if not isinstance(source, DetailsMissing):
            continue
        more = (
            list(source.shown(ctx.db, ctx.tenant_id, mine.party_id))
            if source.shown
            else []
        )
        said += more
        if source.link and (more or source.missing(ctx, mine.party_id)):
            links.append(source.link)
    tables: list[OwnTable] = []
    if unread:
        tables.append(
            OwnTable(
                "To read",
                ("Title", "Edition", "Text"),
                tuple((doc.title, doc.edition, doc.body) for doc in unread),
            )
        )
    if read := _read(ctx.db, ctx.tenant_id, mine.id):
        tables.append(
            OwnTable("Read before", ("Title", "Edition", "Version", "Text"), read)
        )
    if (description := _description_due(ctx.db, ctx.tenant_id, mine)) is not None:
        tables.append(
            OwnTable(
                "My job description",
                ("Edition", "Text"),
                ((description.edition, description.body),),
            )
        )
    return OwnDetail(
        figures=(*missing(ctx, mine), *said),
        links=tuple(links),
        tables=tuple(tables),
    )


def _version_of(doc: HandbookDocument) -> str:
    said = f"{doc.title}\n{doc.edition}\n{doc.body}".encode()
    return f"{doc.id}.{sha256(said).hexdigest()[:16]}"


def _to_read_shown(ctx: ListContext) -> str:
    """The versions under "To read" on the page."""
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if mine is None:
        return ""
    return " ".join(map(_version_of, _unread(ctx.db, ctx.tenant_id, mine.id)))


def _read_all(ctx: ListContext, shown: str) -> None:
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if mine is None:
        return
    seen = set(shown.split())
    for doc in _unread(ctx.db, ctx.tenant_id, mine.id):
        if _version_of(doc) not in seen:
            continue
        planning.acknowledge(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            document_id=doc.id,
            now=datetime.now(UTC),
        )


def _description_due(
    db: Session, tenant_id: UUID, employee: Employee
) -> JobDescription | None:
    """The published description of their job title they have not said they read."""
    if employee.designation_id is None:
        return None
    return db.scalar(
        select(JobDescription).where(
            JobDescription.tenant_id == tenant_id,
            JobDescription.designation_id == employee.designation_id,
            JobDescription.status == "published",
            JobDescription.id.not_in(
                select(JobDescriptionRead.description_id).where(
                    JobDescriptionRead.tenant_id == tenant_id,
                    JobDescriptionRead.employee_id == employee.id,
                )
            ),
        )
    )


def _description_version(doc: JobDescription) -> str:
    said = f"{doc.edition}\n{doc.body}".encode()
    return f"{doc.id}.{sha256(said).hexdigest()[:16]}"


def _mine_due(ctx: ListContext) -> tuple[Employee | None, JobDescription | None]:
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if mine is None:
        return None, None
    return mine, _description_due(ctx.db, ctx.tenant_id, mine)


def _description_shown(ctx: ListContext) -> str:
    _, doc = _mine_due(ctx)
    return "" if doc is None else _description_version(doc)


def _description_read(ctx: ListContext, shown: str) -> None:
    mine, doc = _mine_due(ctx)
    if mine is None or doc is None or shown != _description_version(doc):
        return
    ctx.db.add(
        JobDescriptionRead(
            tenant_id=ctx.tenant_id,
            description_id=doc.id,
            employee_id=mine.id,
            read_at=datetime.now(UTC),
        )
    )
    ctx.db.flush()


def _description_waits(ctx: ListContext) -> bool:
    return _mine_due(ctx)[1] is not None


def _something_to_read(ctx: ListContext) -> bool:
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    return mine is not None and bool(_unread(ctx.db, ctx.tenant_id, mine.id))


def _no_row(ctx: ListContext) -> bool:
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    return (
        mine is not None
        and ctx.db.scalar(
            select(EmployeePrivate.id).where(
                EmployeePrivate.tenant_id == ctx.tenant_id,
                EmployeePrivate.employee_id == mine.id,
            )
        )
        is None
    )


def _add_row(ctx: ListContext) -> None:
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if mine is not None:
        make_private_row(ctx.db, ctx.tenant_id, mine.id)


def _mine_is(ctx: ListContext, quiet: bool) -> bool:
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    return mine is not None and bool(mine.dates_quiet) is quiet


def _heard(ctx: ListContext) -> bool:
    return _mine_is(ctx, False)


def _hushed(ctx: ListContext) -> bool:
    return _mine_is(ctx, True)


def _say(ctx: ListContext, quiet: bool) -> None:
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if mine is not None:
        mine.dates_quiet = quiet
        ctx.db.flush()


def _quiet(ctx: ListContext) -> None:
    _say(ctx, True)


def _hear(ctx: ListContext) -> None:
    _say(ctx, False)


OWN_DO: tuple[OwnDo, ...] = (
    OwnDo(
        "handbook_read",
        "I have read them",
        _read_all,
        _something_to_read,
        shows=_to_read_shown,
    ),
    OwnDo(
        "description_read",
        "I have read my job description",
        _description_read,
        _description_waits,
        shows=_description_shown,
    ),
    # for staff taken on before this page, or by an import
    OwnDo("add_details", "Add my details", _add_row, _no_row),
    OwnDo(
        "dates_quiet",
        "Do not tell colleagues my birthday and anniversary",
        _quiet,
        _heard,
    ),
    OwnDo("dates_heard", "Let colleagues hear my dates again", _hear, _hushed),
)


def make_private_row(db: Session, tenant_id: UUID, employee_id: UUID) -> None:
    """Empty, so that the person has a page to give their own details on."""
    if db.scalar(
        select(EmployeePrivate.id).where(
            EmployeePrivate.tenant_id == tenant_id,
            EmployeePrivate.employee_id == employee_id,
        )
    ):
        return
    db.add(EmployeePrivate(tenant_id=tenant_id, employee_id=employee_id))
    db.flush()


def section_lines(ctx: Any, record_id: str) -> list[str]:
    employee = ctx.db.get(Employee, UUID(record_id))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return []
    said = list(missing(ctx, employee))
    for source in active_contributions(DETAILS_MISSING):
        if isinstance(source, DetailsMissing) and source.told:
            said += source.told(ctx.db, ctx.tenant_id, employee.party_id)
    return [f"{what}: {wrong}" if wrong else what for what, wrong in said]


__all__ = [
    "DETAILS_MISSING",
    "OWN_DO",
    "DetailsMissing",
    "make_private_row",
    "missing",
    "own_record",
    "section_lines",
]

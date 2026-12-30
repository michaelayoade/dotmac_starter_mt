"""Who has not read the handbook: shown on each published document, and each of
them reminded every so many days until they say they have."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.models import Employee
from dotmac_people.records import HandbookAcknowledgement, HandbookDocument
from dotmac_people.settings import HANDBOOK_DAYS
from dotmac_people.still_here import still_employed

UNREAD: Final = NoticeDeclaration(
    code="people.handbook_unread",
    label="Handbook still to read",
    variables=("name", "what"),
    audiences=("person",),
    outside=(),
    sample={"name": "A. Person", "what": "Made up"},
)


TEXT: Final = MessageText(
    UNREAD.code,
    "Handbook to read: {what}",
    "{name}, please read {what}. It is under My work.",
)


def _staff(db: Session, tenant_id: UUID, today: datetime) -> Sequence[Employee]:
    """Who is on the staff and has started."""
    return db.scalars(
        select(Employee)
        .where(
            Employee.tenant_id == tenant_id,
            still_employed(today.date()),
            Employee.date_of_joining <= today.date(),
        )
        .order_by(Employee.employee_name)
    ).all()


def _published(db: Session, tenant_id: UUID) -> Sequence[HandbookDocument]:
    return db.scalars(
        select(HandbookDocument)
        .where(
            HandbookDocument.tenant_id == tenant_id,
            HandbookDocument.status == "published",
        )
        .order_by(HandbookDocument.title, HandbookDocument.edition)
    ).all()


def _readers(db: Session, tenant_id: UUID, document_id: UUID) -> set[UUID]:
    return set(
        db.scalars(
            select(HandbookAcknowledgement.employee_id).where(
                HandbookAcknowledgement.tenant_id == tenant_id,
                HandbookAcknowledgement.document_id == document_id,
            )
        )
    )


def remind(db: Session, tenant_id: UUID, now: datetime) -> None:
    """One message a person each period, naming all they have still to read."""
    every = resolve(db, HANDBOOK_DAYS, tenant_id=tenant_id)
    if not every:
        return
    read = [(doc, _readers(db, tenant_id, doc.id)) for doc in _published(db, tenant_id)]
    if not read:
        return
    period = company_day(db, tenant_id, now).toordinal() // every
    for person in _staff(db, tenant_id, now):
        owed = [
            f"{doc.title} ({doc.edition})"
            for doc, readers in read
            if person.id not in readers
        ]
        if not owed:
            continue
        raise_notice(
            db,
            tenant_id,
            UNREAD.code,
            key=f"{UNREAD.code}:{person.id}:{period}",
            values={"name": person.employee_name, "what": ", ".join(owed)},
            audiences={"person": [person.party_id]},
            now=now,
        )


def _not_read(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    document = ctx.db.get(HandbookDocument, UUID(record_id))
    if (
        document is None
        or document.tenant_id != ctx.tenant_id
        or document.status != "published"
    ):
        return []
    readers = _readers(ctx.db, ctx.tenant_id, document.id)
    owed = [
        person
        for person in _staff(ctx.db, ctx.tenant_id, ctx.now)
        if person.id not in readers
    ]
    return [
        Entry(str(person.id), ctx.now, "", person.employee_name)
        for person in owed[offset : offset + limit]
    ]


NOT_READ: Final = EntriesSection(
    "not_read",
    T("people.section.handbook_unread", "Not read yet"),
    _not_read,
    read="people.handbook_acknowledgement.read",
)

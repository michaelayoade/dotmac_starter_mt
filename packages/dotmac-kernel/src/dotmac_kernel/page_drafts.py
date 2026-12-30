"""A person's half-finished step-by-step page: one per person and page.

Every read and write names the person, so a draft is only ever its owner's. An
expired one is never read, and ``purge`` removes them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from dotmac_kernel.models import PageDraft


@dataclass(frozen=True, slots=True)
class Draft:
    reached: int
    answers: Mapping[str, str]


def _own(tenant_id: UUID, person_id: UUID, page: str):
    return (
        PageDraft.tenant_id == tenant_id,
        PageDraft.party_id == person_id,
        PageDraft.page == page,
    )


def _row(
    db: Session, tenant_id: UUID, person_id: UUID, page: str, *, lock: bool
) -> PageDraft | None:
    statement = select(PageDraft).where(*_own(tenant_id, person_id, page))
    if lock:
        statement = statement.with_for_update()
    return db.scalar(statement.execution_options(populate_existing=True))


def load(
    db: Session,
    tenant_id: UUID,
    person_id: UUID,
    page: str,
    *,
    lock: bool = False,
) -> Draft | None:
    """The person's own draft, never an expired one; ``lock`` holds its row."""
    row = _row(db, tenant_id, person_id, page, lock=lock)
    if row is None:
        return None
    expires = row.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if expires <= datetime.now(UTC):
        discard(db, tenant_id, person_id, page)
        return None
    return Draft(row.reached, dict(row.answers))


def save(
    db: Session,
    tenant_id: UUID,
    person_id: UUID,
    page: str,
    draft: Draft,
    *,
    keep_days: int,
) -> None:
    row = _row(db, tenant_id, person_id, page, lock=True)
    if row is None:
        row = PageDraft(tenant_id=tenant_id, party_id=person_id, page=page)
        db.add(row)
    row.reached = draft.reached
    row.answers = dict(draft.answers)
    row.expires_at = datetime.now(UTC) + timedelta(days=keep_days)
    db.flush()


def keep_until(
    db: Session, tenant_id: UUID, person_id: UUID, page: str, until: datetime
) -> None:
    """A mark of one's own that lapses by itself: an empty draft until then."""
    save(db, tenant_id, person_id, page, Draft(0, {}), keep_days=1)
    row = _row(db, tenant_id, person_id, page, lock=True)
    assert row is not None
    row.expires_at = until
    db.flush()


def kept(
    db: Session, tenant_id: UUID, person_id: UUID, prefix: str, now: datetime
) -> frozenset[str]:
    """What follows ``prefix`` in the person's own marks that still hold."""
    found = db.scalars(
        select(PageDraft.page).where(
            PageDraft.tenant_id == tenant_id,
            PageDraft.party_id == person_id,
            PageDraft.page.startswith(prefix, autoescape=True),
            PageDraft.expires_at > now,
        )
    )
    return frozenset(page[len(prefix) :] for page in found)


def discard(db: Session, tenant_id: UUID, person_id: UUID, page: str) -> None:
    db.execute(delete(PageDraft).where(*_own(tenant_id, person_id, page)))


def purge(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Remove the organisation's expired drafts; returns how many."""
    result = db.execute(
        delete(PageDraft).where(
            PageDraft.tenant_id == tenant_id, PageDraft.expires_at <= now
        )
    )
    return result.rowcount or 0


__all__ = ["Draft", "discard", "keep_until", "kept", "load", "purge", "save"]

"""How long business papers are kept, and what a release needs.

A module says on its `IssuedAccess` that a kind of paper may ever be released:
the administrator's time for it (**0 = always**, how every kind starts) and
which source records still need their paper. A kind that says neither is never
listed. Nothing is released by the program: a person releases one paper with
their own code. The disposal itself is another module's (`Disposal`, the link
``document_rendering_keeping``); without it nothing is listed.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.settings_resolver import SettingSpec
from sqlalchemy.orm import Session

from dotmac_document_rendering.models import IssuedDocument

KEEPING_POINT: Final = "document_rendering.keeping"


def nobody_told(
    db: Session, tenant_id: UUID, record_ids: Sequence[UUID]
) -> dict[UUID, frozenset[UUID]]:
    """A kind that can't say whom a paper is about."""
    return {}


def series_code(record_type: str) -> str:
    """The record series a released paper of this kind is kept under."""
    return f"keeping:{record_type}"


@dataclass(frozen=True, slots=True)
class Keeping:
    #: Whole months from the day the paper was issued; 0 keeps it always.
    months: SettingSpec[Any]
    #: ``(db, tenant_id, record ids) -> those whose paper is still needed``: a
    #: dispute, an open duty. A kind with no source record says it needs none.
    needed: Callable[[Session, UUID, Sequence[UUID]], Collection[UUID]]
    #: ``(db, tenant_id, record ids) -> the persons and companies each paper is
    #: about``; one left out can't be told, and any hold on people covers it.
    about: Callable[[Session, UUID, Sequence[UUID]], Mapping[UUID, frozenset[UUID]]] = (
        field(default=nobody_told)
    )


@dataclass(frozen=True, slots=True)
class Released:
    at: datetime
    by: UUID
    #: The keeping time it was released under.
    months: int
    #: The file is really gone; until then its removal is only asked.
    gone: bool


class Disposal:
    """What releases a paper's file and remembers that it did."""

    code: str = ""

    def ready(self, db: Session, tenant_id: UUID) -> bool:
        """Whether a released file would really be removed."""
        raise NotImplementedError

    def released(
        self, db: Session, tenant_id: UUID, document_ids: Sequence[UUID]
    ) -> Mapping[UUID, Released]:
        raise NotImplementedError

    def held(
        self, db: Session, tenant_id: UUID, documents: Sequence[IssuedDocument]
    ) -> Collection[UUID]:
        """Those whose file something else holds or uses."""
        raise NotImplementedError

    def release(
        self,
        db: Session,
        tenant_id: UUID,
        document: IssuedDocument,
        *,
        months: int,
        about: frozenset[UUID] | None,
        actor_id: UUID,
        now: datetime,
    ) -> None:
        raise NotImplementedError


def disposal() -> Disposal | None:
    found = [
        entry
        for entry in active_contributions(KEEPING_POINT)
        if isinstance(entry, Disposal)
    ]
    # two answers would be a guess
    return found[0] if len(found) == 1 else None


def months_before(now: datetime, months: int) -> datetime:
    year, month = divmod(now.year * 12 + now.month - 1 - months, 12)
    month += 1
    return now.replace(
        year=year, month=month, day=min(now.day, monthrange(year, month)[1])
    )


def nothing_needs(
    db: Session, tenant_id: UUID, record_ids: Sequence[UUID]
) -> set[UUID]:
    """For a kind of paper with no source record that could still need it."""
    return set()


__all__ = [
    "KEEPING_POINT",
    "Disposal",
    "Keeping",
    "Released",
    "disposal",
    "months_before",
    "nobody_told",
    "nothing_needs",
    "series_code",
]

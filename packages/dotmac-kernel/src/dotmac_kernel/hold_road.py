"""Between a case's own page and whoever nags about it, without either
importing the other: "I have it".

The action is the case's own, under the case's own work right. Whoever tells of
waiting cases binds the taking; with nothing bound, nothing waits."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

#: ``(db, tenant_id, subject_type, reference, actor_id, at)`` -> how many
#: reminders this ended.
Take = Callable[[Session, UUID, str, str, UUID, datetime], int]

#: ``(db, tenant_id, subject_type, references)`` -> those a reminder waits on.
Waiting = Callable[[Session, UUID, str, Sequence[str]], set[str]]

_TAKE: list[Take] = []
_WAITING: list[Waiting] = []


def bind(take: Take, waiting: Waiting) -> None:
    _TAKE[:] = [take]
    _WAITING[:] = [waiting]


def waiting(
    db: Session, tenant_id: UUID, subject_type: str, references: Sequence[str]
) -> set[str]:
    if not _WAITING:
        return set()
    return _WAITING[0](db, tenant_id, subject_type, references)


def take(
    db: Session,
    tenant_id: UUID,
    subject_type: str,
    reference: str,
    actor_id: UUID,
    at: datetime,
) -> int:
    if not _TAKE:
        return 0
    return _TAKE[0](db, tenant_id, subject_type, reference, actor_id, at)


__all__ = ["Take", "Waiting", "bind", "take", "waiting"]

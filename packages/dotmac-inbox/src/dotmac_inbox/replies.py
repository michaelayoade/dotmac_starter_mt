"""A reply said by a timer or another module. Inbox's screens say how one goes
out and bind it here (`screens.commands`), so asking loads no screens and no
files. Without them nothing is sent: each call refuses."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

_BOUND: list[tuple[Callable[..., Any], ...]] = []


def bind_replies(
    said_already: Callable[..., bool],
    why_not: Callable[..., str | None],
    send_reply: Callable[..., None],
) -> None:
    _BOUND[:] = [(said_already, why_not, send_reply)]


def _bound() -> tuple[Callable[..., Any], ...]:
    if not _BOUND:
        raise RuntimeError("inbox's screens are not composed: no reply can be sent")
    return _BOUND[0]


def said_already(db: Session, tenant_id: UUID, row: Any, ref: str) -> bool:
    """Whether a reply with this reference is already in the conversation."""
    return bool(_bound()[0](db, tenant_id, row, ref))


def why_not(db: Session, tenant_id: UUID, row: Any, at: datetime) -> str | None:
    """What stops a reply now; none when it may go."""
    said: str | None = _bound()[1](db, tenant_id, row, at)
    return said


def send_reply(
    db: Session,
    tenant_id: UUID,
    row: Any,
    body: str,
    *,
    ref: str,
    author: UUID | None,
    at: datetime,
) -> None:
    """A reply of words only. The caller has asked `why_not`."""
    _bound()[2](db, tenant_id, row, body, ref=ref, author=author, at=at)

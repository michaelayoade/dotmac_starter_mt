"""What web chat asks of modules that hang on it. Each is optional."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

#: ``(db, tenant_id, code, channel, address, values, key, secret, until)``:
#: queue one message in its text; False where it is switched off.
Mailer = Callable[
    [Session, UUID, str, str, str, Mapping[str, str], str, str, datetime | None], bool
]
#: ``(db, tenant_id, conversation_id) -> the team's name, or empty``.
TeamName = Callable[[Session, UUID, UUID], str]

#: ``(db, tenant_id, conversation_id) -> its place in the queue, or None``.
QueuePlace = Callable[[Session, UUID, UUID], "int | None"]

#: ``(db, tenant_id) -> whether any website can be answered now``.
Reachable = Callable[[Session, UUID], bool]

_reachable: list[Reachable] = []
_mailer: list[Mailer] = []
_team: list[TeamName] = []
_place: list[QueuePlace] = []
_door: list[Any] = []


def install_door(door: Any | None) -> None:
    """The integrator's visitor door: ``VisitorRefused``, ``VisitorAnswer``,
    ``decoded`` and ``origin_of``. Composed by ``door.with_web_chat``."""
    _door[:] = [door] if door else []


def door() -> Any:
    """Refused without one: nothing serves a visitor then."""
    if not _door:
        raise RuntimeError("web chat is served only where its door is composed")
    return _door[0]


def install_mailer(mailer: Mailer | None) -> None:
    _mailer[:] = [mailer] if mailer else []


def install_team_names(team: TeamName | None) -> None:
    _team[:] = [team] if team else []


def install_queue_place(place: QueuePlace | None) -> None:
    _place[:] = [place] if place else []


def queue_place(db: Session, tenant_id: UUID, conversation_id: UUID) -> int | None:
    return _place[0](db, tenant_id, conversation_id) if _place else None


def install_reachable(reachable: Reachable | None) -> None:
    _reachable[:] = [reachable] if reachable else []


def reachable(db: Session, tenant_id: UUID) -> bool:
    """Without a door composed, no visitor can be answered."""
    return bool(_reachable) and _reachable[0](db, tenant_id)


def mailer() -> Mailer | None:
    return _mailer[0] if _mailer else None


def team_name(db: Session, tenant_id: UUID, conversation_id: UUID) -> str:
    return _team[0](db, tenant_id, conversation_id) if _team else ""

"""Between whoever asks for a rating and whoever owns what is rated, without
either importing the other: where the link may go, and who is told the score.

Bound by the owner of a subject type. Nothing bound: the link goes by mail.
Everything is asked again at the moment of sending."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session


@dataclass(frozen=True, slots=True)
class Rated:
    #: ``(db, tenant_id, subject_id)`` -> ``(channel, address, connection_id)``,
    #: the channel the person used, where it may be written to now; else None.
    road: Callable[[Session, UUID, str], tuple[str, str, UUID | None] | None]
    #: ``(db, tenant_id, subject_id, score, at)``, in the save of the answer.
    answered: Callable[[Session, UUID, str, int, datetime], None] | None = None
    #: Without a road nothing is sent: never by mail instead.
    only_road: bool = False
    #: ``(db, tenant_id, subject_id)``: asked for elsewhere, so nothing is sent.
    done: Callable[[Session, UUID, str], bool] | None = None
    #: ``(db, tenant_id, subject_id, at, ends)``: whether the round that ``at``
    #: falls in was rated; ``ends`` are when the answered requests' rounds ended.
    rated_in_round: (
        Callable[[Session, UUID, str, datetime, Sequence[datetime]], bool] | None
    ) = None


_BOUND: dict[str, Rated] = {}


def bind(subject_type: str, rated: Rated) -> None:
    _BOUND[subject_type] = rated


def of(subject_type: str) -> Rated | None:
    return _BOUND.get(subject_type)


#: One scale for every rating; bound by whoever keeps the setting.
_SCALE: list[Callable[[Session, UUID], int]] = []


def bind_scale(read: Callable[[Session, UUID], int]) -> None:
    _SCALE[:] = [read]


def scale(db: Session, tenant_id: UUID) -> int:
    """The top of the scale; 5 where nobody keeps one."""
    return _SCALE[0](db, tenant_id) if _SCALE else 5


__all__ = ["Rated", "bind", "bind_scale", "of", "scale"]

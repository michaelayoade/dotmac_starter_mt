"""What asking another application's store needs of the integrator and of the
staff links, given by the link module where one is composed. Without it no
application answers, and nothing can be asked (``Road``) or taken (``Taker``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Road:
    """For the application that asks."""

    #: ``(db, tenant_id)`` -> the applications whose answers are read here.
    answering: Callable[[Any, UUID], set[str]]
    #: ``(db, tenant_id, application, party_id)`` -> that person's staff id in
    #: that application, else None. Never a name or an address.
    staff_id: Callable[[Any, UUID, str, UUID], str | None]


@dataclass(frozen=True, slots=True)
class Taker:
    """For the application that is asked."""

    #: ``(db, tenant_id, connection, kind, own_id, other_id)``: the pair of our
    #: record and their request, in this save.
    link: Callable[[Any, UUID, UUID, str, str, str], None]
    #: ``(db, tenant_id, application, their project id)`` -> our project of the
    #: same pair, else None.
    project: Callable[[Any, UUID, str, str], UUID | None]


_ROAD: list[Road] = []
_TAKER: list[Taker] = []


def install(road: Road | None) -> None:
    _ROAD[:] = [] if road is None else [road]


def install_taker(taker: Taker | None) -> None:
    _TAKER[:] = [] if taker is None else [taker]


def taker() -> Taker | None:
    return _TAKER[0] if _TAKER else None


def answering(db: Any, tenant_id: UUID) -> set[str]:
    return set() if not _ROAD else _ROAD[0].answering(db, tenant_id)


def staff_id(db: Any, tenant_id: UUID, application: str, party: UUID) -> str | None:
    return None if not _ROAD else _ROAD[0].staff_id(db, tenant_id, application, party)


__all__ = [
    "Road",
    "Taker",
    "answering",
    "install",
    "install_taker",
    "staff_id",
    "taker",
]

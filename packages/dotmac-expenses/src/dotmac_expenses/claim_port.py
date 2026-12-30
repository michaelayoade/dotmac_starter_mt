"""What a claim between two applications asks of the integrator and of the staff
links, given by ``claim_feed`` where they are composed. Nothing else in expenses
knows either. Without it nothing can be sent: no application answers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Payer:
    #: ``(db, tenant_id)`` -> the applications whose answers have been read here.
    answering: Callable[[Any, UUID], set[str]]
    #: ``(db, tenant_id, application, party_id)`` -> that person's own staff id
    #: in that application, from "Staff from another system", else None.
    staff_id: Callable[[Any, UUID, str, UUID], str | None]


_PAYER: list[Payer] = []


def install_payer(payer: Payer) -> None:
    _PAYER[:] = [payer]


def payer() -> Payer | None:
    return _PAYER[0] if _PAYER else None


@dataclass(frozen=True, slots=True)
class Receiver:
    """What the side that pays asks of the integrator."""

    #: ``(db, tenant_id)`` -> ``(mark, a restore is not confirmed yet)``.
    restore_state: Callable[[Any, UUID], tuple[str, bool]]
    #: ``(db, tenant_id, application, their_project_id)`` -> our own project,
    #: else None.
    project: Callable[[Any, UUID, str, str], UUID | None]
    #: ``(db, tenant_id)`` -> applications whose claims a connection reads here.
    reading: Callable[[Any, UUID], set[str]]


_RECEIVER: list[Receiver] = []


def install_receiver(receiver: Receiver) -> None:
    _RECEIVER[:] = [receiver]


def receiver() -> Receiver | None:
    return _RECEIVER[0] if _RECEIVER else None


__all__ = [
    "Payer",
    "Receiver",
    "install_payer",
    "install_receiver",
    "payer",
    "receiver",
]

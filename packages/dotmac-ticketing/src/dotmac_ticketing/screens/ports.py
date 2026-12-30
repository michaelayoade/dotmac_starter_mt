"""What the application supplies to the ticket SCREENS, beyond the core's ports.

* ``entities``: the product's :class:`~dotmac_ui.entities.EntityTable`, which
  decides whether a record reference becomes a link for this viewer;
* ``subjects``: the customer side of a ticket (who it is about).

Needs a kernel and UI newer than the core's floor.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_ui.entities import EntityKindSpec, EntityRef, EntityTable
from dotmac_ui.previews import PreviewViewer, RecordPreview
from sqlalchemy import Select
from sqlalchemy.orm import Session

from dotmac_ticketing import (
    TICKET_KIND,
)
from dotmac_ticketing.hours import WorkingHours, bind_working_hours, working_hours
from dotmac_ticketing.screens.told import recipient_of

#: At most this many customer choices are offered for one search text.
MAX_SUBJECT_OPTIONS = 20


@runtime_checkable
class SubjectPort(Protocol):
    """The customer (or other subject) a ticket is about. Product-owned storage."""

    #: What the subject is called on screen, for example ``Customer``.
    label: str

    def options(
        self, db: Session, scope: TenantScope, text: str, viewer: PreviewViewer
    ) -> Sequence[EntityRef]:
        """Subjects matching ``text`` that the viewer may see; at most 20."""

    def attach(
        self, db: Session, scope: TenantScope, ticket_id: UUID, subject_id: UUID
    ) -> None:
        """Link a ticket to a subject of the same tenant; refuse any other."""

    def for_tickets(
        self,
        db: Session,
        scope: TenantScope,
        ticket_ids: Sequence[UUID],
        viewer: PreviewViewer,
    ) -> Mapping[UUID, EntityRef]:
        """The subject of each ticket that has one AND the viewer may see.

        A ticket whose subject is withheld, or that has none, is simply absent;
        the ticket itself is then shown normally without a name or link."""

    def ticket_ids(self, scope: TenantScope, subject_id: UUID) -> Select:
        """A SELECT of the ids of one subject's tickets (never used alone)."""

    def panel(
        self, db: Session, scope: TenantScope, subject_id: UUID, viewer: PreviewViewer
    ) -> RecordPreview | None:
        """The read-only facts about the subject, or None when not visible."""


@dataclass(frozen=True, slots=True)
class ScreenPorts:
    entities: EntityTable
    subjects: SubjectPort
    #: ``atomic(db)``: a context manager that undoes only what is written inside
    #: it and leaves the session usable (the kernel's conflict savepoint). The
    #: commands save nothing of their own; a page that shows a refusal needs this.
    atomic: Callable[[Session], AbstractContextManager[object]]

    def __post_init__(self) -> None:
        if not isinstance(self.entities, EntityTable):
            raise TypeError("entities must be a dotmac_ui EntityTable")
        if not isinstance(self.subjects, SubjectPort):
            raise TypeError("subjects must implement SubjectPort")
        if not callable(self.atomic):
            raise TypeError("atomic must be callable")


class ScreenPortsNotInstalled(RuntimeError):
    """The product did not install the screen ports before serving a page."""


_PORTS: ScreenPorts | None = None


def install_screen_ports(ports: ScreenPorts) -> None:
    global _PORTS
    if not isinstance(ports, ScreenPorts):
        raise TypeError("install_screen_ports takes a ScreenPorts")
    _PORTS = ports


def clear_screen_ports() -> None:
    global _PORTS
    _PORTS = None


def screen_ports() -> ScreenPorts:
    if _PORTS is None:
        raise ScreenPortsNotInstalled(
            "screen ports are not installed; call install_screen_ports() "
            "when the application is composed"
        )
    return _PORTS


#: ``send(db, tenant_id, ticket_id, token, expires_at)``: mails the person who
#: asked for the ticket the one-time link of a confirmation. Raises
#: ``NoAddress`` when nobody can be told. Bound by whatever serves the page.
ConfirmationMail = Callable[[Session, UUID, UUID, str, datetime], None]


#: ``road(db, tenant_id, ticket)`` -> ``(channel, address, connection_id)``: the
#: channel the ticket came from, where the link may go there now; None: by mail.
#: Bound by whoever keeps those channels (an inbox).
LinkRoad = Callable[[Session, UUID, Any], "tuple[str, str, UUID | None] | None"]
_ROADS: list[LinkRoad] = []


def bind_link_road(road: LinkRoad) -> None:
    _ROADS[:] = [road]


def link_road(
    db: Session, tenant_id: UUID, ticket: Any
) -> tuple[str, str, UUID | None] | None:
    return _ROADS[0](db, tenant_id, ticket) if _ROADS else None


class NoAddress(Exception):
    """The ticket has nobody whose address is known."""


_MAIL: list[ConfirmationMail] = []


def bind_confirmation_mail(send: ConfirmationMail) -> None:
    _MAIL[:] = [send]


def confirmation_mail() -> ConfirmationMail | None:
    return _MAIL[0] if _MAIL else None


#: ``carry(db, tenant_id, ticket, comment, files)``: puts an answer where the
#: ticket came from (a conversation) and says whether it did. Bound by whoever
#: keeps that place.
AnswerCarrier = Callable[[Session, UUID, Any, Any, Sequence[Any]], bool]
_CARRIERS: list[AnswerCarrier] = []


def bind_answer_carrier(carry: AnswerCarrier) -> None:
    _CARRIERS[:] = [carry]


#: ``carried(db, tenant_id, ticket_id)``: the answers said in conversations, as
#: ``(key of the queued message or "", words for the history)``.
CarriedAnswers = Callable[[Session, UUID, UUID], Sequence[tuple[str, str]]]
_CARRIED: list[CarriedAnswers] = []


def bind_carried_answers(carried: CarriedAnswers) -> None:
    _CARRIED[:] = [carried]


def carried_answers() -> CarriedAnswers | None:
    return _CARRIED[0] if _CARRIED else None


def answer_carrier() -> AnswerCarrier | None:
    return _CARRIERS[0] if _CARRIERS else None


#: ``reaches(db, tenant_id, ticket_id, file_id)``: whether a file sent with a
#: reply would reach the customer. Bound by whatever sends the reply on.
FileReach = Callable[[Session, UUID, UUID, UUID], bool]
_REACH: list[FileReach] = []
_TO_CUSTOMER: list[str] = []


def bind_file_reach(reaches: FileReach) -> None:
    _REACH[:] = [reaches]


def file_reach() -> FileReach | None:
    return _REACH[0] if _REACH else None


def bind_customer_messages(codes: Sequence[str]) -> None:
    _TO_CUSTOMER[:] = codes


def customer_messages() -> tuple[str, ...]:
    """The codes of the messages a ticket sends its customer."""
    return tuple(_TO_CUSTOMER)


def ticket_kind_spec(path: str = "/admin/ticketing/tickets/{id}") -> EntityKindSpec:
    """The entry the product adds to its EntityTable so a ticket can be linked."""
    return EntityKindSpec(TICKET_KIND, path, "ticketing.read", peekable=True)


__all__ = [
    "WorkingHours",
    "bind_working_hours",
    "working_hours",
    "recipient_of",
    "MAX_SUBJECT_OPTIONS",
    "ScreenPorts",
    "ScreenPortsNotInstalled",
    "SubjectPort",
    "answer_carrier",
    "bind_answer_carrier",
    "bind_link_road",
    "link_road",
    "bind_carried_answers",
    "carried_answers",
    "bind_customer_messages",
    "bind_file_reach",
    "customer_messages",
    "file_reach",
    "clear_screen_ports",
    "install_screen_ports",
    "screen_ports",
    "ticket_kind_spec",
]

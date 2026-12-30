"""What the application supplies to the ticket core.

The core never reads another module's tables and never decides who a person is,
what was recorded, or whether a move may happen now. It asks, through typed
protocols, and the application answers. Every call takes ONE request object:

* ``people``: who and which team can be assigned, who is on a team, and what
  people and teams are called;
* ``recorder``: audit and event, written in the CALLER's save;
* ``guard``: may this move happen now (or ``NO_GUARD``, said out loud: there is
  no default guard and no default "allowed" answer);
* ``observers``: ``changed(db, scope, TicketChange)``, called in the same save
  after every real change (a clock, a rule re-run and a survey all hang here).

``next_number`` is the next ticket number, called only when a ticket is really
created. There is no timer port in this version: it returns with the clock
slice, when something actually calls it.

Nothing in this file imports a screen, a UI part or a kernel part newer than the
module's floor (the import test in ``tests/test_core_boundary.py`` holds that).
The package ships no default ports: the application writes its own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import Select
from sqlalchemy.orm import Session

from dotmac_ticketing.contracts import (
    NO_GUARD,
    AssignablePerson,
    AssignableQuery,
    AssignCheck,
    CategorySaved,
    FileRef,
    LinkKind,
    LinkRef,
    MoveRequest,
    MoveVerdict,
    NameRequest,
    TeamMembersQuery,
    TeamQuery,
    TicketActor,
    TicketChange,
    _NoGuard,
)

#: The record kind a ticket link carries. The product's table must declare it.
TICKET_KIND = "ticket"


@dataclass(frozen=True, slots=True)
class AssignableTeam:
    team_id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One line for the application's audit. Ids and codes only, never text a
    person typed (titles, descriptions, replies, reasons)."""

    action: str
    ticket_id: UUID
    actor: TicketActor
    details: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class TicketEvent:
    """One event for the application's outbox or bus. Ids and codes only."""

    event_type: str
    ticket_id: UUID
    payload: Mapping[str, object]


@runtime_checkable
class PeoplePort(Protocol):
    """People and teams. The core reads no identity table of its own."""

    def assignable(
        self, db: Session, scope: TenantScope, query: AssignableQuery
    ) -> Sequence[AssignablePerson]: ...

    def can_be_assigned(
        self, db: Session, scope: TenantScope, check: AssignCheck
    ) -> bool: ...

    def can_team_be_assigned(
        self, db: Session, scope: TenantScope, check: AssignCheck
    ) -> bool: ...

    def teams(
        self, db: Session, scope: TenantScope, query: TeamQuery
    ) -> Sequence[AssignableTeam]: ...

    def team_members(
        self, db: Session, scope: TenantScope, query: TeamMembersQuery
    ) -> Sequence[AssignablePerson]: ...

    def names(
        self, db: Session, scope: TenantScope, request: NameRequest
    ) -> Mapping[UUID, str]: ...


@runtime_checkable
class RecorderPort(Protocol):
    """Audit and event, written in the caller's own save.

    Both calls run inside the caller's save. They add or flush; they never
    commit, roll back or open a savepoint, so a failure anywhere leaves nothing
    half-saved.
    """

    def audit(self, db: Session, scope: TenantScope, entry: AuditEntry) -> None: ...

    def emit(self, db: Session, scope: TenantScope, event: TicketEvent) -> None: ...


@runtime_checkable
class GuardPort(Protocol):
    """May this move happen now? Asked before a status change is written."""

    def may_move(
        self, db: Session, scope: TenantScope, request: MoveRequest
    ) -> MoveVerdict: ...


@runtime_checkable
class ChangePort(Protocol):
    """Told, in the same save, about every real change to a ticket."""

    def changed(
        self, db: Session, scope: TenantScope, change: TicketChange
    ) -> None: ...


@runtime_checkable
class BinObserver(Protocol):
    """An observer that also holds something open to the customer about a
    ticket: told, in the same save, when the ticket is deleted."""

    def binned(
        self, db: Session, scope: TenantScope, ticket_id: UUID, at: datetime
    ) -> None: ...


@runtime_checkable
class LinkPort(Protocol):
    """Answers the link kinds the APPLICATION holds (``held_by="app"``): what
    each ticket is about, read from the application's own tables, so no value
    lives twice. The module's own links are in its own table."""

    def links_of(
        self, db: Session, scope: TenantScope, ticket_ids: Sequence[UUID]
    ) -> Mapping[UUID, tuple[LinkRef, ...]]: ...


FileVisibility = Literal["internal", "requester"]
"""Who may see an attached file: staff only, or the requester too. The core
says which on every attach, so the application cannot get it wrong (a file on
an internal note is always ``internal``)."""


@runtime_checkable
class FilesPort(Protocol):
    """Files attached to tickets and comments. The application owns the files;
    the core only says which belong to which record. Written in the caller's
    save."""

    def attach(
        self,
        db: Session,
        scope: TenantScope,
        kind: str,
        record_id: UUID,
        file_refs: Sequence[FileRef],
        visibility: FileVisibility,
        actor: TicketActor,
        ticket_id: UUID,
    ) -> None:
        """``actor`` is who attaches and ``ticket_id`` the ticket the record
        belongs to, so the application can check that the actor may use these
        files on this ticket (a requester may attach only files they own).

        A file id the application already stores may be re-pointed by ``attach``
        ONLY when that stored file is in the same tenant and already on the same
        ``ticket_id`` (a merge always meets that, after ``move``). In every other
        case the application MUST refuse (raise), leaving the file where it is:
        otherwise a file of one ticket could be taken over onto another."""
        ...

    def list(
        self, db: Session, scope: TenantScope, kind: str, ids: Sequence[UUID]
    ) -> Mapping[UUID, tuple[FileRef, ...]]: ...

    def move(
        self,
        db: Session,
        scope: TenantScope,
        from_ticket: UUID,
        to_ticket: UUID,
    ) -> None:
        """Move every file of one ticket to another (a merge). Visibility is
        not the application's to decide here: the core re-attaches the source
        ticket's own files to an internal comment when they must stay hidden,
        so ``attach`` for a file id already stored must re-point it."""
        ...

    def remove(
        self,
        db: Session,
        scope: TenantScope,
        records: Sequence[tuple[str, UUID]],
    ) -> None:
        """A ticket is removed for good: stop using every file of these
        (kind, record id) pairs and ask for the deletion of each file that
        nothing else uses. In the caller's save; repeating it changes nothing."""
        ...


@runtime_checkable
class CategoryPort(Protocol):
    """Told when a category is added, changed or retired, in the caller's save.
    The shared wiring uses it to set the category's clock targets by its id."""

    def saved(self, db: Session, scope: TenantScope, event: CategorySaved) -> None: ...


@runtime_checkable
class DuePort(Protocol):
    """Due dates. Whoever owns the time target holds them; a ticket only shows
    one (`dotmac_support_flows` answers from the response clocks)."""

    def can_hold(self, db: Session, scope: TenantScope) -> bool:
        """Whether a due date given now would be kept."""
        ...

    def due_of(
        self, db: Session, scope: TenantScope, ticket_ids: Sequence[UUID]
    ) -> Mapping[UUID, datetime]: ...

    def due_before(self, scope: TenantScope, moment: datetime) -> Select[Any]:
        """The ids, as text, of tickets due before ``moment``."""
        ...

    def move_due(
        self,
        db: Session,
        scope: TenantScope,
        ticket_id: UUID,
        due_at: datetime | None,
        at: datetime,
    ) -> None:
        """A later import gave another due date (``None``: it has none now). The
        caller has written it to the ticket's row and holds that row. Nothing
        that has already passed is sent."""
        ...


@runtime_checkable
class WakePort(Protocol):
    """Asks the application to look at the ticket module again at ``at`` (a
    confirmation that falls due, say). ``None`` clears it. A lost wake is healed
    by the slow repeating job, so this is a hint, never the only trigger."""

    def wake_at(
        self, db: Session, scope: TenantScope, purpose: str, at: datetime | None
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class TicketingPorts:
    people: PeoplePort
    recorder: RecorderPort
    #: A guard, or ``NO_GUARD``. There is no default: the application says it.
    guard: GuardPort | _NoGuard
    next_number: Callable[[Session, TenantScope, str], str]
    observers: tuple[ChangePort, ...] = ()
    #: The ports below are needed only by the features that use them; a command
    #: that needs one that is not installed refuses with a clear error.
    links: LinkPort | None = None
    files: FilesPort | None = None
    wake: WakePort | None = None
    categories: CategoryPort | None = None
    #: Holds due dates. Without it a ticket takes none and shows none.
    due: DuePort | None = None
    #: The person roles the application declares ("owner", "helper", ...).
    roles: tuple[str, ...] = ()
    #: The link kinds the application declares.
    link_kinds: tuple[LinkKind, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.people, PeoplePort):
            raise TypeError("people must implement PeoplePort")
        if not isinstance(self.recorder, RecorderPort):
            raise TypeError("recorder must implement RecorderPort")
        if self.guard is not NO_GUARD and not isinstance(self.guard, GuardPort):
            raise TypeError("guard must implement GuardPort, or be NO_GUARD")
        if not callable(self.next_number):
            raise TypeError("next_number must be callable")
        for observer in self.observers:
            if not isinstance(observer, ChangePort):
                raise TypeError("every observer must implement ChangePort")
        for name, protocol in (
            ("links", LinkPort),
            ("files", FilesPort),
            ("wake", WakePort),
            ("categories", CategoryPort),
            ("due", DuePort),
        ):
            port = getattr(self, name)
            if port is not None and not isinstance(port, protocol):
                missing = ", ".join(
                    f"{method}()"
                    for method, value in vars(protocol).items()
                    if not method.startswith("_")
                    and callable(value)
                    and not callable(getattr(port, method, None))
                )
                raise TypeError(
                    f"{name} must implement {protocol.__name__}; missing: {missing}"
                )
        codes = [kind.code for kind in self.link_kinds]
        if len(codes) != len(set(codes)):
            raise TypeError("a link kind is declared twice")


class TicketingPortsNotInstalled(RuntimeError):
    """The application did not install the ticket ports before a command."""


_PORTS: TicketingPorts | None = None


def install_ticketing_ports(ports: TicketingPorts) -> None:
    """Install the application's ports. Called once at start; a second call
    replaces."""
    global _PORTS
    if not isinstance(ports, TicketingPorts):
        raise TypeError("install_ticketing_ports takes a TicketingPorts")
    _PORTS = ports


def clear_ticketing_ports() -> None:
    """Remove the installed ports (tests, shutdown)."""
    global _PORTS
    _PORTS = None


def ticketing_ports() -> TicketingPorts:
    if _PORTS is None:
        raise TicketingPortsNotInstalled(
            "ticketing ports are not installed; call install_ticketing_ports() "
            "when the application is composed"
        )
    return _PORTS


__all__ = [
    "TICKET_KIND",
    "AssignableTeam",
    "AuditEntry",
    "CategoryPort",
    "ChangePort",
    "FileVisibility",
    "FilesPort",
    "GuardPort",
    "LinkPort",
    "PeoplePort",
    "RecorderPort",
    "TicketEvent",
    "TicketingPorts",
    "TicketingPortsNotInstalled",
    "WakePort",
    "clear_ticketing_ports",
    "install_ticketing_ports",
    "ticketing_ports",
]


def due_dates(
    db: Session, scope: TenantScope, ticket_ids: Sequence[UUID]
) -> Mapping[UUID, datetime]:
    """What the due port shows; nothing where none is installed."""
    if _PORTS is None or _PORTS.due is None or not ticket_ids:
        return {}
    return _PORTS.due.due_of(db, scope, ticket_ids)


def paused_dates(
    db: Session, scope: TenantScope, ticket_ids: Sequence[UUID]
) -> Mapping[UUID, datetime]:
    """Since when a ticket's clock is stopped, where the due port can say."""
    said = getattr(None if _PORTS is None else _PORTS.due, "paused_since", None)
    if said is None or not ticket_ids:
        return {}
    return said(db, scope, ticket_ids)

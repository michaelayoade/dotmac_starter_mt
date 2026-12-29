"""What conversations ask of modules that hang on them. Each is optional: with
none installed the action or column says so, or is empty."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from sqlalchemy.orm import Session


class TicketPort(Protocol):
    def open(self, ctx: ListContext, *, conversation_id: UUID, title: str) -> UUID:
        """Make a ticket that keeps the link to the conversation; its id."""
        ...

    def link(
        self, ctx: ListContext, *, ticket_id: UUID, conversation_id: UUID
    ) -> UUID | None:
        """Keep the link on this ticket; the ticket's customer, where it has one."""
        ...

    def conversations(self, tenant_id: UUID, ticket_id: UUID) -> Any:
        """A select of the ids of the conversations linked to the ticket."""
        ...

    def follows(
        self, db: Session, tenant_id: UUID, conversation_id: UUID, customer_id: UUID
    ) -> None:
        """Somebody is now known in the conversation: a ticket made from it
        while nobody was takes them."""
        ...

    def made_from(self, db: Session, tenant_id: UUID, ticket_id: UUID) -> UUID | None:
        """The message the ticket was made of, where it was made from one."""
        ...

    def linked(self, db: Session, tenant_id: UUID, conversation_id: UUID) -> bool:
        """Whether a ticket keeps a link to the conversation."""
        ...

    def count_of(
        self, db: Session, tenant_id: UUID, customer_ids: Sequence[UUID]
    ) -> int:
        """How many tickets these customers have."""
        ...


class CustomerPort(Protocol):
    """Who a conversation can be with. Contact ways stay Party's."""

    def exists(self, db: Session, tenant_id: UUID, customer_id: UUID) -> bool: ...

    def names(
        self, db: Session, tenant_id: UUID, ids: Sequence[UUID]
    ) -> Mapping[UUID, str]: ...

    def of_contact(
        self,
        db: Session,
        tenant_id: UUID,
        form: str,
        contact: str,
        *,
        proved_only: bool = False,
    ) -> UUID | None:
        """The one customer this address belongs to; none if not exactly one.
        ``proved_only``: an address only claimed for them doesn't count."""
        ...

    def has_contact(
        self,
        db: Session,
        tenant_id: UUID,
        customer_id: UUID,
        form: str,
        contact: str,
    ) -> bool:
        """Whether this address is one of the customer's, shared or not."""
        ...

    def party_of(
        self, db: Session, tenant_id: UUID, customer_id: UUID
    ) -> UUID | None: ...

    def accounts_of_party(
        self, db: Session, tenant_id: UUID, party_id: UUID
    ) -> Sequence[UUID]:
        """The customer accounts that are this person or company."""
        ...

    def signs_in(
        self,
        db: Session,
        tenant_id: UUID,
        customer_id: UUID,
        *,
        email: str | None = None,
    ) -> bool:
        """Whether anybody can sign in and see this customer's conversations;
        with ``email``, whether that address can."""
        ...

    def add_address(
        self, ctx: ListContext, customer_id: UUID, form: str, contact: str
    ) -> None:
        """Add the address to the customer's person, with Party's own command
        and the person's own right."""
        ...


class AssignmentPort(Protocol):
    def closing(
        self, db: Session, tenant_id: UUID, conversation_id: UUID
    ) -> tuple[list[str], bool, bool]: ...

    """Who holds a conversation. The holder of that state is the module that
    provides this."""

    def queues(self, ctx: ListContext) -> list[tuple[str, str]]: ...

    def people(self, ctx: ListContext) -> list[tuple[str, str]]: ...

    def assign(
        self, ctx: ListContext, conversation_id: UUID, queue: UUID, person: UUID
    ) -> None: ...

    def to_team(self, ctx: ListContext, conversation_id: UUID, queue: UUID) -> None: ...

    def release(self, ctx: ListContext, conversation_id: UUID) -> None: ...

    def holders(
        self, db: Session, scope: TenantScope, ids: Sequence[UUID]
    ) -> Mapping[UUID, str]: ...

    def places(
        self, db: Session, scope: TenantScope, ids: Sequence[UUID]
    ) -> Mapping[UUID, int]:
        """The place in the queue of those that wait in one."""
        ...


class ChannelRefused(RuntimeError):
    """No bytes of a received file. ``unavailable``: ask again later."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ChannelPort(Protocol):
    """The outside channels: what connects them brings messages in and sends
    replies out. Without one, the inbox holds tickets, notes and what the app
    itself puts there, and a reply that needs a channel is refused."""

    def templates(self, db: Session, tenant_id: UUID, channel: str) -> list[Any]:
        """The message templates the channel's provider approved."""
        ...

    def fetch(
        self,
        sessions: Any,
        tenant_id: UUID,
        installation_id: UUID,
        reference: dict[str, Any],
        max_bytes: int,
    ) -> bytes:
        """One received file, or `ChannelRefused`; no transaction open."""
        ...


_channels: ChannelPort | None = None
_tickets: TicketPort | None = None
_customers: CustomerPort | None = None
_assignment: AssignmentPort | None = None


def install_channel_port(port: ChannelPort | None) -> None:
    global _channels
    _channels = port


def channel_port() -> ChannelPort | None:
    return _channels


def install_ticket_port(port: TicketPort | None) -> None:
    global _tickets
    _tickets = port


def tickets_follow(
    db: Session, tenant_id: UUID, conversation_id: UUID, customer_id: UUID | None
) -> None:
    """Called wherever a conversation is given its customer."""
    tickets = ticket_port()
    if tickets is not None and customer_id is not None:
        tickets.follows(db, tenant_id, conversation_id, customer_id)


def install_customer_port(port: CustomerPort | None) -> None:
    global _customers
    _customers = port


def install_assignment_port(port: AssignmentPort | None) -> None:
    global _assignment
    _assignment = port


def ticket_port() -> TicketPort | None:
    return _tickets


def customer_port() -> CustomerPort | None:
    return _customers


def assignment_port() -> AssignmentPort | None:
    return _assignment

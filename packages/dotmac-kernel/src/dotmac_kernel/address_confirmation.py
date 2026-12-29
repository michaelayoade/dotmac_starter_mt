"""A signed-in person shows that an e-mail address or a phone number is theirs:
a code goes there, they type it.

The code is kept in sign-in's tickets (`second_step_tickets`): only its hash,
with the address sealed beside it. The kernel keeps no addresses; the module
that does binds `AddressBook`. Nothing looks whether an address is already
known, so the answer is the same for every address. It proves control of the
address at that moment, and nothing else: it changes no sign-in and no rights.

The caller has signed the person in and passes their own party id. Nothing here
commits.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session
from starlette.requests import Request

from dotmac_kernel import settings_crypto
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.field_cleaning import CLEANERS
from dotmac_kernel.middleware.rate_limit import public_page_over_limit
from dotmac_kernel.models import SecondStepTicket
from dotmac_kernel.security import hash_token

logger = logging.getLogger(__name__)

_KIND: Final = "address_code"
#: channel a person chooses -> the message channel it is sent on
CHANNELS: Final = {"email": "email", "phone": "sms"}


@dataclass(frozen=True, slots=True)
class Numbers:
    """The company's choices."""

    code_minutes: int
    code_tries: int
    #: Codes in an hour for one person, and to one address from anybody.
    per_person: int
    per_address: int
    #: The channel a code to a phone number is sent on.
    phone_channel: str = "sms"


@dataclass(frozen=True, slots=True)
class AddressBook:
    """The module that keeps people's addresses. ``confirmed`` records that the
    person themselves showed this one is theirs."""

    numbers: Callable[[Session, UUID], Numbers]
    confirmed: Callable[[Session, UUID, UUID, str, str], None]
    #: ``(db, tenant_id, party_id)`` -> ``(id, address)`` of what they confirmed.
    held: Callable[[Session, UUID, UUID], list[tuple[str, str]]] | None = None
    #: ``(db, tenant_id, party_id, id)``: the person stops using one of theirs.
    stop: Callable[[Session, UUID, UUID, str], bool] | None = None
    #: ``(db, tenant_id, party_id)``: the e-mail addresses a portal sign-in may
    #: go to. What the person confirmed first (oldest first), then what a
    #: colleague verified (main one first). Never unverified or only claimed.
    signin: Callable[[Session, UUID, UUID], list[str]] | None = None
    #: ``(db, tenant_id, party_id)``: only the e-mail addresses the person
    #: confirmed themselves, oldest first. Where a customer's sign-in may go.
    own: Callable[[Session, UUID, UUID], list[str]] | None = None
    #: ``(db, tenant_id, actor, audience, party_id, address, move)``: ask the
    #: owner of an address they have not confirmed; no sign-in changes before
    #: the yes. Answers what the page says; raises `AddressRefused`.
    ask: Callable[[Session, UUID, UUID, str, UUID, str, bool], str] | None = None
    #: ``(db, tenant_id, actor, party_id, portal)``: take the unanswered
    #: questions back; how many. The caller has asked the right.
    take_back: Callable[[Session, UUID, UUID, UUID, str], int] | None = None
    #: ``(db, tenant_id)``: ``(person, portal) -> address`` asked, unanswered.
    waiting: Callable[[Session, UUID], dict[tuple[UUID, str], str]] | None = None
    #: ``(db, tenant_id, party_id)``: the one that stays, after a merge.
    stays: Callable[[Session, UUID, UUID], UUID] | None = None
    #: ``(db, tenant_id, address)``: every person who has it, among everybody.
    with_address: Callable[[Session, UUID, str], list[UUID]] | None = None
    #: ``(db, tenant_id, can)``: the people somebody with these rights may see.
    visible: Callable[[Session, UUID, Callable[[str], bool]], set[UUID]] | None = None
    #: The right to see every person; empty: nobody has it.
    sees_all: str = ""


class AddressRefused(ValueError):
    """What was typed is not an address of that kind."""


_BOOK: list[AddressBook] = []


def bind_address_book(book: AddressBook) -> None:
    _BOOK[:] = [book]


def available() -> bool:
    return bool(_BOOK)


def book() -> AddressBook | None:
    return _BOOK[0] if _BOOK else None


def held(db: Session, tenant_id: UUID, party_id: UUID) -> list[tuple[str, str]]:
    book = _BOOK[0] if _BOOK else None
    return book.held(db, tenant_id, party_id) if book and book.held else []


def stop(db: Session, tenant_id: UUID, party_id: UUID, which: str) -> bool:
    book = _BOOK[0] if _BOOK else None
    return bool(book and book.stop and book.stop(db, tenant_id, party_id, which))


def _hash(ticket_id: UUID, code: str, proof: str = "") -> str:
    said = f"address:{ticket_id}:{code}"
    return hash_token(f"{said}:{proof}" if proof else said)


def _new_code() -> str:
    return f"{secrets.randbelow(10**6):06d}"


def _queue(
    db: Session,
    tenant_id: UUID,
    key: str,
    channel: str,
    address: str,
    code: str,
    until: datetime,
    on: str,
) -> None:
    try:
        with db.begin_nested():
            create_dispatch(
                db,
                tenant_id,
                idempotency_key=key,
                on_conflict="return_existing",
                channel=on,
                category="account.access",
                address=address,
                subject="Your code" if channel == "email" else None,
                text="Your code: {secret}\n",
                secret=code,
                secret_until=until,
                template_provenance="kernel:address_confirmation",
            )
    except Exception as error:  # the same words either way
        logger.error("address code not queued: %s", type(error).__name__)


def send(
    db: Session,
    request: Request,
    *,
    tenant_id: UUID,
    party_id: UUID,
    channel: str,
    address: str,
    proving: str = "",
) -> str:
    """Send a code. Returns the value `take` wants, the same kind of answer when
    nothing was sent because a limit is reached or it can't be counted.

    ``proving``: an e-mail address the person already signs in with. A second
    code goes there, and `take` needs both."""
    if not _BOOK or channel not in CHANNELS:
        raise AddressRefused("addresses can't be confirmed here")
    try:
        clean = CLEANERS[channel](address.strip()[:320])
    except ValueError:
        raise AddressRefused(f"not a valid {channel}") from None
    if not clean:
        raise AddressRefused(f"not a valid {channel}")
    ticket_id = uuid4()
    numbers = _BOOK[0].numbers(db, tenant_id)
    try:
        over = public_page_over_limit(
            request,
            "address-code",
            (
                (f"person:{party_id}", numbers.per_person, 3600),
                (f"to:{hash_token(clean.casefold())}", numbers.per_address, 3600),
            ),
        )
    except Exception:  # not counted: nothing is sent
        logger.warning("address code not sent: the shared counter can't count")
        over = True
    if over:
        return str(ticket_id)
    now = datetime.now(UTC)
    until = now + timedelta(minutes=numbers.code_minutes)
    code = _new_code()
    proof = _new_code() if proving else ""
    db.execute(  # a new code ends the earlier ones
        update(SecondStepTicket)
        .where(
            SecondStepTicket.tenant_id == tenant_id,
            SecondStepTicket.party_id == party_id,
            SecondStepTicket.kind == _KIND,
            SecondStepTicket.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.add(
        SecondStepTicket(
            id=ticket_id,
            tenant_id=tenant_id,
            party_id=party_id,
            kind=_KIND,
            token_hash=_hash(ticket_id, code, proof),
            stamp="",
            expires_at=until,
            sealed_value=settings_crypto.encrypt_value(
                json.dumps([channel, clean]), tenant_id=tenant_id
            ),
        )
    )
    db.flush()
    on = CHANNELS[channel] if channel == "email" else numbers.phone_channel
    key = f"address-code:{ticket_id}"
    _queue(db, tenant_id, key, channel, clean, code, until, on)
    if proving:
        key = f"address-proof:{ticket_id}"
        _queue(db, tenant_id, key, "email", proving, proof, until, "email")
    return str(ticket_id)


def take(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    sent: str,
    code: str,
    proof: str = "",
) -> bool:
    """Whether the code was right (and ``proof``, the second code, where one was
    sent); if so the address book records it."""
    if not _BOOK:
        return False
    try:
        ticket_id = UUID(sent)
    except ValueError:
        return False
    now = datetime.now(UTC)
    ticket = db.scalar(
        select(SecondStepTicket)
        .where(
            SecondStepTicket.tenant_id == tenant_id,
            SecondStepTicket.id == ticket_id,
            SecondStepTicket.party_id == party_id,
            SecondStepTicket.kind == _KIND,
            SecondStepTicket.used_at.is_(None),
            SecondStepTicket.expires_at > now,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if ticket is None:
        return False
    given = _hash(ticket_id, code.strip(), proof.strip())
    if not hmac.compare_digest(ticket.token_hash, given):
        ticket.failed_attempts += 1
        if ticket.failed_attempts >= _BOOK[0].numbers(db, tenant_id).code_tries:
            ticket.used_at = now
        db.flush()
        return False
    held = settings_crypto.decrypt_value(ticket.sealed_value, tenant_id=tenant_id)
    ticket.used_at = now
    ticket.sealed_value = None
    db.flush()
    if held is None:
        return False
    channel, address = json.loads(held)
    _BOOK[0].confirmed(db, tenant_id, party_id, channel, address)
    return True


__all__ = [
    "CHANNELS",
    "AddressBook",
    "AddressRefused",
    "Numbers",
    "available",
    "bind_address_book",
    "book",
    "send",
    "take",
]

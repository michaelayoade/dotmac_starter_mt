"""Telling people something, for a module that may not import the notices module.

The sending module declares each kind of message here as data and contributes it
to ``template_studio.declared`` (naming ``template_studio`` in ``works_with``);
it raises one by its code. The notices module binds the road when it is composed.
Without it nothing is made and `raise_notice` says so by returning 0."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

#: The extension point the notices module owns.
NOTICE_DECLARATIONS_POINT = "template_studio.declared"


@dataclass(frozen=True, slots=True)
class NoticeDeclaration:
    code: str
    label: str
    variables: tuple[str, ...]
    audiences: tuple[str, ...] = ()
    channels: tuple[str, ...] = ("email",)
    types: Mapping[str, str] = field(default_factory=dict)
    sample: Mapping[str, str] = field(default_factory=dict)
    warns_of_stop: bool = False
    #: Nothing is sent without ``still_valid`` having been asked.
    must_check: bool = False
    #: ``still_valid(db, tenant_id, key, now) -> reason | None``, asked just
    #: before sending: a reason withdraws the message.
    still_valid: Callable[[Session, UUID, str, datetime], str | None] | None = None
    #: A list of messages says neither who this went to nor finds it by name.
    hides_recipient: bool = False
    #: The record kind it is about, where its code doesn't begin with it.
    about: str = ""
    #: Read in "My messages" also while suspended: the person's own matter.
    way_in: bool = False
    #: False: the person told can't switch it off.
    may_opt_out: bool = True
    #: It is about the reader's own money: who a suspension holds back is sent
    #: the private word, the day only, in its place.
    own_money: bool = False
    #: Which ``audiences`` are customers, suppliers or resellers: they are told
    #: what is theirs although they are also staff and suspended. ``()`` none;
    #: a message with audiences that says nothing is refused at the start.
    outside: tuple[str, ...] | None = None
    #: The right whose holders get it when a suspension leaves nobody. Only a
    #: right that already opens the record the message is about.
    else_right: str | None = None

    def __post_init__(self) -> None:
        if not self.code or not self.label:
            raise ValueError(f"{self.code!r}: a message has a code and a name")
        if self.way_in and len(self.audiences) != 1:
            raise ValueError(f"{self.code!r}: way_in is said by a message to one")
        if self.outside and set(self.outside) - set(self.audiences):
            raise ValueError(f"{self.code!r}: outside names its own audiences")


_ROAD: list[Callable[..., int]] = []


#: While an event is being delivered: reads when it happened.
_DELIVERING: ContextVar[Callable[[], datetime | None] | None] = ContextVar(
    "dotmac_kernel_delivering", default=None
)


@contextmanager
def delivering(happened: Callable[[], datetime | None]) -> Iterator[None]:
    """For the relay, around the handlers of one event."""
    token = _DELIVERING.set(happened)
    try:
        yield
    finally:
        _DELIVERING.reset(token)


def event_time() -> datetime | None:
    """When the event being handled happened; ``None``: no event is."""
    read = _DELIVERING.get()
    return None if read is None else read()


def bind_notice_road(send: Callable[..., int]) -> None:
    _ROAD[:] = [send]


def raise_notice(
    db: Session,
    tenant_id: UUID,
    code: str,
    *,
    key: str,
    values: Mapping[str, Any],
    audiences: Mapping[str, list[UUID]],
    stops_on: date | None = None,
    now: datetime,
) -> int:
    """Queue a declared message once per ``key``; how many this call made."""
    if not _ROAD:
        return 0
    return _ROAD[0](
        db,
        tenant_id,
        code,
        key=key,
        values=values,
        audiences=audiences,
        stops_on=stops_on,
        now=now,
    )


@dataclass(frozen=True, slots=True)
class Withdrawn:
    """What became of the messages taken back: how many will not go (or are no
    longer shown), and those that had already gone, one line each."""

    stopped: int = 0
    gone: tuple[str, ...] = ()
    #: Failed before it was asked: not delivered, and not stopped by this.
    not_delivered: tuple[str, ...] = ()


_STATE: list[Callable[..., str]] = []


def bind_notice_state(state: Callable[..., str]) -> None:
    _STATE[:] = [state]


def notice_state(db: Session, tenant_id: UUID, code: str, key: str) -> str:
    """What became of one occurrence, for the module that raised it: ``""`` while
    it waits (or nobody can say), ``unknown`` when there is no such message, else
    ``accepted``, ``delivered``, ``rejected``, ``failed`` or ``suppressed``."""
    return _STATE[0](db, tenant_id, code, key) if _STATE else ""


_ACCEPTED_AT: list[Callable[..., datetime | None]] = []


def bind_notice_accepted_at(accepted_at: Callable[..., datetime | None]) -> None:
    _ACCEPTED_AT[:] = [accepted_at]


def notice_accepted_at(
    db: Session, tenant_id: UUID, code: str, key: str
) -> datetime | None:
    """When the occurrence was first handed over (or shown on screen); ``None``:
    not yet, or nobody can say."""
    return _ACCEPTED_AT[0](db, tenant_id, code, key) if _ACCEPTED_AT else None


_UNREACHED: list[Callable[..., datetime | None]] = []


def bind_notice_unreached_since(since: Callable[..., datetime | None]) -> None:
    _UNREACHED[:] = [since]


def notice_unreached_since(
    db: Session,
    tenant_id: UUID,
    code: str,
    key_prefix: str,
    since: datetime | None = None,
) -> datetime | None:
    """When the first message of ``code`` under ``key_prefix`` (made at or after
    ``since``) failed, if none of them was handed over or is still on its way:
    nobody could be reached since then. ``None``: somebody was, may still be,
    nothing was tried, or nobody can say."""
    if not _UNREACHED:
        return None
    return _UNREACHED[0](db, tenant_id, code, key_prefix, since)


_HELD_BACK: list[Callable[..., bool]] = []


def bind_notice_held_back(held_back: Callable[..., bool]) -> None:
    _HELD_BACK[:] = [held_back]


def notice_held_back(db: Session, tenant_id: UUID, code: str, key: str) -> bool:
    """Whether what was queued for this occurrence was held back by a suspension
    before it left, so its key never sends again. ``False``: nothing was, or
    nobody can say."""
    return _HELD_BACK[0](db, tenant_id, code, key) if _HELD_BACK else False


_BACK: list[Callable[..., Withdrawn]] = []


def full_days_since(handed: datetime, days: int, now: datetime) -> bool:
    """Whether ``days`` full days have passed since a warning was handed over.
    The one rule before anybody is stopped on the strength of a message."""
    return now - handed >= timedelta(days=days)


def bind_notice_withdrawal(withdraw: Callable[..., Withdrawn]) -> None:
    _BACK[:] = [withdraw]


def withdraw_notices(
    db: Session,
    tenant_id: UUID,
    codes: Sequence[str],
    key_prefix: str,
    *,
    reason: str = "meant for another customer",
) -> Withdrawn:
    """Take back the messages of ``codes`` whose key starts with ``key_prefix``
    and have not left; ``reason`` is what the list of messages says of them."""
    if not _BACK:
        return Withdrawn()
    return _BACK[0](db, tenant_id, codes, key_prefix, reason=reason)


__all__ = [
    "NOTICE_DECLARATIONS_POINT",
    "NoticeDeclaration",
    "Withdrawn",
    "bind_notice_accepted_at",
    "bind_notice_held_back",
    "bind_notice_road",
    "bind_notice_state",
    "bind_notice_unreached_since",
    "bind_notice_withdrawal",
    "delivering",
    "event_time",
    "full_days_since",
    "notice_accepted_at",
    "notice_held_back",
    "notice_state",
    "notice_unreached_since",
    "withdraw_notices",
    "raise_notice",
]

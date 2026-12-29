"""A job of the other application, named on a record here: searched there,
confirmed by a person, never copied.

The record keeps six columns (:data:`COLUMNS`); the box on its form is the
name column (:func:`boxed`). The integrator installs the asking side
(:func:`bind_other_work`); each module says what of its own may be found
(:func:`can_be_found`). The kernel names neither.

What was found travels back in the form as a sealed answer. A name or id sent
without that seal is never believed.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final, Protocol
from uuid import UUID

import sqlalchemy as sa

from dotmac_kernel.datasets import OWN, STAFF

#: The box, which holds the name; then what else the record keeps.
NAME: Final = "other_work_name"
COLUMNS: Final = (
    NAME,
    "other_work_state",
    "other_work_connection",
    "other_work_kind",
    "other_work_id",
    "other_work_number",
)


class OtherWorkState(StrEnum):
    CONFIRMED = "confirmed"
    NOT_CHECKED = "not_checked"


CONFIRMED: Final = OtherWorkState.CONFIRMED
NOT_CHECKED: Final = OtherWorkState.NOT_CHECKED
FIND_RIGHT: Final = "integration.other_work.find"
#: The kinds, and the word a name begins with.
KINDS: Final[Mapping[str, str]] = {"ticket": "Ticket", "task": "Task", "visit": "Visit"}
#: More found than this: none is shown.
MOST: Final = 10
LETTERS: Final = 4
NAME_WIDTH: Final = 200
NUMBER_WIDTH: Final = 60
SEAL_HOURS: Final = 12
_BOX: Final = "dotmac_other_work"
_PURPOSE: Final = "kernel.other_work.answer.v1"
_TYPED: Final = "typed:"
_FOUND: Final = "found:"
_PHONE: Final = re.compile(
    r"(?!\d{4}-\d{2}-\d{2}\b)(?<![\w-])\+?\d(?:[\s().-]?\d){6,}(?![\w-])"
)
_EMAIL: Final = re.compile(r"[^\s@<>()]+@[^\s@<>()]+\.[A-Za-z]{2,}")


@dataclass(frozen=True, slots=True)
class Found:
    """One job as the other application told it."""

    kind: str
    other_id: str
    number: str = ""
    title: str = ""
    project: str = ""


# ── What may be found (the answering side) ──────────────────────────────────


@dataclass(frozen=True, slots=True)
class Findable:
    """One kind a module lets another application find. ``right`` is what a key
    must hold. ``number`` is the column that names a record to people, empty
    where there is none (found by title only). ``closed`` are the columns that
    say when it was closed. ``live`` leaves out what is in the bin or off.
    ``merged`` is the column naming the record it was merged into."""

    kind: str
    right: str
    model: Any
    title: str = "title"
    number: str = ""
    closed: tuple[str, ...] = ()
    live: Callable[[Any], Sequence[Any]] = lambda model: ()
    merged: str = ""
    #: ``project(db, tenant_id, row)``: the project's name, "" where none.
    project: Callable[[Any, UUID, Any], str] | None = None


_FINDABLE: dict[str, Findable] = {}


def can_be_found(found: Findable) -> None:
    """Said at import by the module that owns the records."""
    if found.kind not in KINDS:
        raise ValueError(f"{found.kind!r} is no kind of job")
    _FINDABLE[found.kind] = found


def findable() -> Mapping[str, Findable]:
    return dict(_FINDABLE)


def masked(words: str) -> str:
    """A phone number or e-mail address in a title is not told."""
    return _PHONE.sub("...", _EMAIL.sub("...", words))


def _never_out(model: Any) -> bool:
    """A kind that never goes outward is closed to the other application too."""
    kind = getattr(model, "__kind__", None)
    return bool(getattr(kind, "never_out", False))


def search(
    db: Any,
    tenant_id: UUID,
    what: Findable,
    words: str,
    *,
    by_title: bool,
    closed_after: datetime,
) -> list[Any]:
    """At most ``MOST + 1`` rows that match, newest first. A number is compared
    whole, case ignored; digits alone also match a number that ends in them. A
    title needs :data:`LETTERS` letters and ``by_title``."""
    model = what.model
    if _never_out(model):
        return []
    ways: list[Any] = []
    if what.number:
        number = getattr(model, what.number)
        ways.append(sa.func.lower(number) == words.lower())
        if words.isascii() and words.isdigit():
            ways.append(number.endswith(words, autoescape=True))
    if by_title and sum(c.isalpha() for c in words) >= LETTERS:
        ways.append(getattr(model, what.title).icontains(words, autoescape=True))
    if not ways:
        return []
    still = [
        sa.or_(getattr(model, c).is_(None), getattr(model, c) >= closed_after)
        for c in what.closed
    ]
    rows = db.scalars(
        sa.select(model)
        .where(model.tenant_id == tenant_id, sa.or_(*ways), *what.live(model), *still)
        .order_by(model.created_at.desc(), model.id)
        .limit(MOST + 1)
    ).all()
    return _followed(db, tenant_id, what, rows, still)


def _followed(
    db: Any, tenant_id: UUID, what: Findable, rows: Any, still: Sequence[Any]
) -> list[Any]:
    """A merged record answers with the one it went into, unless that one was
    closed longer ago than ``still`` allows."""
    if not what.merged:
        return list(rows)
    out: dict[Any, Any] = {}
    for row in rows:
        for _ in range(5):
            into = None if row is None else getattr(row, what.merged)
            if into is None:
                break
            row = db.scalar(
                sa.select(what.model).where(
                    what.model.tenant_id == tenant_id,
                    what.model.id == into,
                    *what.live(what.model),
                )
            )
        if row is not None and db.scalar(
            sa.select(what.model.id).where(
                what.model.tenant_id == tenant_id, what.model.id == row.id, *still
            )
        ):
            out[row.id] = row
    return list(out.values())


# ── Asking (the integrator's side) ──────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Asked:
    """``state``: ``answered``, ``more``, ``unreachable``, ``busy`` or
    ``limit``. Items come with ``answered`` only."""

    state: str
    connection_id: UUID | None = None
    items: tuple[Found, ...] = ()


class Port(Protocol):
    def connection(self, db: Any, tenant_id: UUID) -> UUID | None:
        """The connection that answers now, None where none does."""
        ...

    def ask(self, db: Any, tenant_id: UUID, person_id: UUID, words: str) -> Asked: ...

    def address(
        self, db: Any, tenant_id: UUID, connection_id: UUID, kind: str, other_id: str
    ) -> str:
        """Where people open it there, "" where not set."""
        ...


_PORT: list[Port] = []


def bind_other_work(port: Port | None) -> None:
    _PORT[:] = [] if port is None else [port]


def _port() -> Port | None:
    return next(iter(_PORT), None)


def address(db: Any, tenant_id: UUID, record: Any) -> str:
    """The link of a record that names a confirmed job, "" otherwise."""
    port = _port()
    if port is None or getattr(record, "other_work_state", None) != CONFIRMED:
        return ""
    connection = record.other_work_connection
    if connection is None or not record.other_work_id:
        return ""
    return port.address(
        db, tenant_id, connection, record.other_work_kind, record.other_work_id
    )


def may_find(db: Any, tenant_id: UUID, person_id: UUID) -> bool:
    """With the person's own staff rights, also on their own pages, where none
    of them is in the context."""
    from dotmac_kernel.person_now import person_now

    person = person_now(db, tenant_id, person_id, STAFF)
    return person is not None and (
        person.all_permissions or FIND_RIGHT in person.permissions
    )


# ── The seal ────────────────────────────────────────────────────────────────


def _mac(body: bytes) -> str:
    from dotmac_kernel.lists import purpose_key

    return hmac.new(purpose_key(_PURPOSE), body, hashlib.sha256).hexdigest()


def seal(
    tenant_id: UUID,
    person_id: UUID,
    connection_id: UUID,
    made_for: str,
    found: Found,
    now: datetime,
) -> str:
    body = json.dumps(
        [
            str(tenant_id),
            str(person_id),
            str(connection_id),
            made_for,
            int((now + timedelta(hours=SEAL_HOURS)).timestamp()),
            found.kind,
            found.other_id,
            found.number,
            found.title,
            found.project,
        ]
    ).encode()
    return f"{_FOUND}{base64.urlsafe_b64encode(body).decode()}.{_mac(body)}"


@dataclass(frozen=True, slots=True)
class _Opened:
    tenant: str
    person: str
    connection: str
    made_for: str
    ends: int
    found: Found


def _open(value: str) -> _Opened | None:
    text, dot, mac = value.removeprefix(_FOUND).rpartition(".")
    if not dot:
        return None
    try:
        body = base64.urlsafe_b64decode(text.encode("ascii"))
    except (ValueError, binascii.Error):
        return None
    if not hmac.compare_digest(_mac(body), mac):
        return None
    t, p, c, f, e, kind, other_id, number, title, project = json.loads(body)
    return _Opened(t, p, c, f, e, Found(kind, other_id, number, title, project))


def label(found: Found) -> str:
    """ "Ticket TKT-1043: title (project)", cut to the width kept."""
    said = f"{KINDS[found.kind]} {found.number}".strip()
    if found.title:
        said = f"{said}: {found.title}"
    if found.project:
        said = f"{said} ({found.project})"
    return said[:NAME_WIDTH]


# ── Taking a save ───────────────────────────────────────────────────────────


def _empty() -> dict[str, Any]:
    return dict.fromkeys(COLUMNS)


def _typed(words: str) -> dict[str, Any]:
    text = " ".join(words.split())[:NUMBER_WIDTH]
    if not text:
        return _empty()
    return {**_empty(), NAME: text, "other_work_state": NOT_CHECKED}


def held_by(rows: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """What these records already name, by name: an untouched box keeps it."""
    return {
        row.other_work_name: {c: getattr(row, c) for c in COLUMNS}
        for row in rows
        if row is not None and row.other_work_name
    }


def made_for(column: Any) -> str:
    """Which box a column is; "" for any other column."""
    return str(column.info.get(_BOX, ""))


def boxed(model: Any) -> None:
    """The name column of ``model`` is the box."""
    column = model.__table__.c[NAME]
    column.info[_BOX] = model.__table__.fullname


def taken(
    db: Any,
    tenant_id: UUID,
    person_id: UUID | None,
    model: Any,
    value: str | None,
    now: datetime,
    *,
    held: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The six columns for what the box of ``model`` sent. An untouched value
    is taken only from ``held``, the record's own."""
    from dotmac_kernel.doctype_resource import FIELD_ERROR_WORDS, FieldErrors

    refused = FieldErrors({NAME: FIELD_ERROR_WORDS["not_offered"]})
    value = (value or "").strip()
    if not value:
        return _empty()
    if held and value in held:
        return dict(held[value])
    if value.startswith(_TYPED):
        return _typed(value.removeprefix(_TYPED))
    opened = _open(value) if value.startswith(_FOUND) else None
    if (
        opened is None
        or person_id is None
        or (opened.tenant, opened.person) != (str(tenant_id), str(person_id))
        or opened.made_for != made_for(model.__table__.c[NAME])
    ):
        raise refused
    found = opened.found
    if now.timestamp() > opened.ends:  # late: kept as typed, the save goes on
        return _typed(found.number or found.title)
    port = _port()
    connection = None if port is None else port.connection(db, tenant_id)
    if str(connection) != opened.connection or not may_find(db, tenant_id, person_id):
        raise refused
    return {
        NAME: label(found),
        "other_work_state": CONFIRMED,
        "other_work_connection": uuid.UUID(opened.connection),
        "other_work_kind": found.kind,
        "other_work_id": found.other_id,
        "other_work_number": found.number or None,
    }


# ── The box ─────────────────────────────────────────────────────────────────

_SAYS: Final[Mapping[str, str]] = {
    "answered": "",
    "nothing": "Nothing found. ",
    "more": "More than 10: type more of it. ",
    "unreachable": "The other system can't be reached. Type the number. ",
    "busy": "Busy. Type the number. ",
    "limit": "Too many searches for now. Type the number. ",
}


class OtherWorkChoices:
    """The box as the forms draw it (``lists.SearchedOptions``): nothing is
    offered until a person asks, by Enter or Find, and the words travel by
    POST."""

    by_post: Final = True

    def __init__(self, box: str) -> None:
        self.box = box

    def _person(self, ctx: Any) -> UUID | None:
        try:
            return UUID(str(ctx.actor_id))
        except ValueError:
            return None

    def more(self, ctx: Any) -> bool:
        """Whether there is a box at all: staff only, with a connection."""
        port = _port()
        return (
            port is not None
            and ctx.audience in (STAFF, OWN)
            and port.connection(ctx.db, ctx.tenant_id) is not None
        )

    def __call__(self, ctx: Any) -> tuple[tuple[str, str], ...]:
        return ()

    def named(self, ctx: Any, values: Sequence[str]) -> tuple[tuple[str, str], ...]:
        out = []
        for value in values:
            if value.startswith(_TYPED):
                words = value.removeprefix(_TYPED)
                out.append((value, f"{words} (not checked)"))
            elif value.startswith(_FOUND):
                if (opened := _open(value)) is not None:
                    out.append((value, label(opened.found)))
            else:  # a name kept; a save takes it only as the record's own
                out.append((value, value))
        return tuple(out)

    def find(self, ctx: Any, words: str) -> tuple[tuple[str, str], ...]:
        port = _port()
        person = self._person(ctx)
        typed = " ".join(words.split())[:NUMBER_WIDTH]
        if not typed or port is None or not self.more(ctx):
            return ()
        keep = f"Keep “{typed}” as typed, not checked"
        if person is None or not may_find(ctx.db, ctx.tenant_id, person):
            return ((_TYPED + typed, keep),)
        asked = port.ask(ctx.db, ctx.tenant_id, person, typed)
        state = asked.state
        if state == "answered" and not asked.items:
            state = "nothing"
        found = (
            tuple(
                (
                    seal(
                        ctx.tenant_id,
                        person,
                        asked.connection_id,
                        self.box,
                        item,
                        ctx.now,
                    ),
                    label(item),
                )
                for item in asked.items
            )
            if state == "answered" and asked.connection_id is not None
            else ()
        )
        return (*found, (_TYPED + typed, _SAYS[state] + keep))


__all__ = [
    "COLUMNS",
    "CONFIRMED",
    "FIND_RIGHT",
    "KINDS",
    "LETTERS",
    "MOST",
    "NAME",
    "NOT_CHECKED",
    "Asked",
    "Findable",
    "Found",
    "OtherWorkChoices",
    "OtherWorkState",
    "Port",
    "address",
    "bind_other_work",
    "boxed",
    "can_be_found",
    "findable",
    "held_by",
    "label",
    "made_for",
    "masked",
    "may_find",
    "seal",
    "search",
    "taken",
]

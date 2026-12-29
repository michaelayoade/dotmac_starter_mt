"""One time-ordered account of a customer, put together when it is asked for.

Each module that keeps something of a customer says its own events through the
point ``customers.timeline``, without this module knowing any of them and with no
copy kept. A source reads its own tables for one account, newest first, a piece
at a time, and names each line's record. Whether the person may see that record
is then asked of the record's own list: its read right and its own rule of who
sees which. What they may not see is not there, and a module that isn't loaded
says nothing. A source that fails says so in a line of its own, and the others
are still there; one read only so far back says that older events aren't shown.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.records import Entry, EntryLink
from sqlalchemy.orm import Session

from dotmac_customers.models import CustomerAccount

_log: Final = logging.getLogger(__name__)

TIMELINE_POINT: Final = "customers.timeline"
#: Read from a source at a time.
PIECE: Final = 50
#: A source is read no further back than this many of its events.
MOST: Final = 2000
#: The line of a source that failed.
UNREADABLE: Final = "Couldn't be read."
#: Where a source is read no further.
NO_OLDER: Final = "Older events aren't shown here."


@dataclass(frozen=True, slots=True)
class Moment:
    """One event. ``line`` tells apart several of one record."""

    record_id: str
    when: datetime
    text: str
    badge: str = ""
    line: str = ""


@dataclass(frozen=True, slots=True)
class Account:
    """Whom a source is asked about."""

    tenant_id: UUID
    id: UUID
    #: The person or company holding it; some records name them instead.
    party_id: UUID | None


@dataclass(frozen=True, slots=True)
class Source:
    """``moments(db, account, limit, offset)`` answers the account's events,
    newest first; ``kind`` is the record kind each line is a record of."""

    code: str
    kind: str
    name: str
    moments: Callable[[Session, Account, int, int], Sequence[Moment]]


def money(currency: str, amount: Any) -> str:
    return f"{currency} {amount:,.2f}"


def _sources() -> tuple[Source, ...]:
    try:
        found: Any = active_contributions(TIMELINE_POINT)
    except ContributionError:
        return ()
    return tuple(entry.target for entry in found)


def _kinds() -> dict[str, tuple[str, Any]]:
    """By record kind: its read right and the reader of its list."""
    found: dict[str, tuple[str, Any]] = {}
    for item in loaded_resources():
        kind = item.model.__kind__
        found[kind.code] = (kind.read, item.reader)
    return found


def _may(ctx: ListContext, code: str) -> bool:
    """A page's context carries the rights of the page only; another module's
    record asks that module's right of the person."""
    if ctx.can(code):
        return True
    if not isinstance(ctx.actor, Party):
        return False
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    if tenant is None:
        return False
    try:
        return authorize_party(ctx.db, tenant=tenant, party=ctx.actor, code=code)
    except UndeclaredPermissionError:
        return False


def _seen(
    ctx: ListContext, account: Account, source: Source, reader: Any, need: int
) -> list[tuple[datetime, str, Entry]]:
    """The newest ``need`` events of one source that this person may see, and,
    where the source was read as far as it goes and holds more, a line at its
    oldest place saying so."""
    out: list[tuple[datetime, str, Entry]] = []
    for offset in range(0, MOST, PIECE):
        piece = source.moments(ctx.db, account, PIECE, offset)
        if not piece:
            break
        visible = reader.records(ctx, list({one.record_id for one in piece}))
        for one in piece:
            if one.record_id not in visible:
                continue
            key = f"{source.code}:{one.line or one.record_id}"
            entry = Entry(
                id=key,
                when=one.when,
                who=source.name,
                text=one.text,
                badge=one.badge or None,
                link=EntryLink(kind=source.kind, id=one.record_id),
            )
            out.append((one.when, key, entry))
        if len(out) >= need or len(piece) < PIECE:
            break
    else:
        # only beside a line they see: it tells nothing of records they don't
        if out and source.moments(ctx.db, account, 1, MOST):
            last = piece[-1].when
            key = f"{source.code}:!older"  # sorts after that moment's events
            older = Entry(key, last, source.name, NO_OLDER)
            return [*out, (last, key, older)]
    return out[:need]


def lines(
    ctx: ListContext,
    account_id: UUID,
    own: Callable[[int], Sequence[Entry]],
    *,
    limit: int,
    offset: int,
) -> tuple[Entry, ...]:
    """Newest first, one page. ``own(n)``: the newest ``n`` of the customer's
    own changes, already checked for this person."""
    row = ctx.db.get(CustomerAccount, account_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return ()
    account = Account(ctx.tenant_id, row.id, row.party_id)
    need = offset + limit
    found = [(entry.when, f"change:{entry.id}", entry) for entry in own(need)]
    kinds = _kinds()
    for source in _sources():
        if source.kind not in kinds:
            continue
        read, reader = kinds[source.kind]
        if not _may(ctx, read):
            continue
        # the list's own rule of who sees which asks its own rights too
        more = (read, *getattr(reader, "permissions", ()))
        asked = replace(
            ctx, permissions=ctx.permissions | {c for c in more if _may(ctx, c)}
        )
        try:
            # a savepoint, so that a failed question leaves the request usable
            with ctx.db.begin_nested():
                seen = _seen(asked, account, source, reader, need)
        except Exception:
            _log.warning("timeline source %s failed", source.code, exc_info=True)
            key = f"{source.code}:unreadable"
            # first, so that nobody takes a page without its lines for the whole
            seen = [(ctx.now, key, Entry(key, ctx.now, source.name, UNREADABLE))]
        found += seen
    found.sort(key=lambda one: (one[0], one[1]), reverse=True)
    return tuple(entry for _, _, entry in found[offset:need])


__all__ = [
    "MOST",
    "PIECE",
    "TIMELINE_POINT",
    "Account",
    "Moment",
    "Source",
    "lines",
    "money",
]

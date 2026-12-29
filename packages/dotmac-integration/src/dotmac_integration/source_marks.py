"""The restore mark of each application that sends change lists here.

Kept per application, not per connection: a new connection to a restored (or
another) database starts with an empty place in its lists and would otherwise
be read as if nothing had happened. A record under another mark than the one
taken, received after it was taken, holds everything from that application
until a person confirms, on the page of the connection that brought it. The first
record of an application takes its mark.

A row is made by the first record of an application and stays: it is what the
next connection to that application is measured against.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.exceptions import ConflictError

from dotmac_integration.models import TenantSourceMark
from dotmac_integration.operations import record_operation
from dotmac_integration.planes import installations
from dotmac_integration.spi import SOURCE_RESTORED

#: Why the connector holds a list whose publisher said another mark.
RESTORED: Final = SOURCE_RESTORED
ELSEWHERE: Final = (
    "Another connection brings another mark: switch it off, or confirm it there"
)
NOTHING_WAITS: Final = "Nothing waits here any more"
MOVED_ON: Final = "Another mark has arrived since this page was opened: look again"
NOT_READ_BY_ANY: Final = "Nothing can be compared: no connection reads it"


class Verdict(Enum):
    APPLY = "apply"
    #: Published before the mark now taken: nothing to do with it.
    OLDER = "older"
    #: Waits for a person; the record stays as it arrived.
    HELD = "held"


def _moment(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def of(db: Any, tenant_id: UUID, application: str, *, lock: bool = False) -> Any:
    query = sa.select(TenantSourceMark).where(
        TenantSourceMark.tenant_id == tenant_id,
        TenantSourceMark.application == application,
    )
    if lock:  # read again: what is held in the session may be from before the lock
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def check(db: Any, record: Any, received_at: datetime) -> Verdict:
    """What may be done with one record of a change list."""
    said = record.payload
    application = said.get("source_application")
    if not (
        record.event_type.startswith("app.feed.")
        and isinstance(application, str)
        and application
    ):
        return Verdict.APPLY
    mark = str(said.get("restore") or "")
    # Read without a lock: a run holds its locks for up to a minute. Two that
    # make the first row at once: the database refuses one, which tries again.
    row = of(db, record.tenant_id, application)
    if row is None:
        db.add(
            TenantSourceMark(
                tenant_id=record.tenant_id,
                application=application,
                mark=mark,
                mark_since=received_at,
            )
        )
        db.flush()
        return Verdict.APPLY
    verdict = _settled(row, mark, received_at)
    if verdict is not None:
        return verdict
    # A press, or another record, may have moved it since: judged again.
    row = of(db, record.tenant_id, application, lock=True)
    verdict = _settled(row, mark, received_at)
    if verdict is not None:
        return verdict
    if row.mark is None:  # confirmed before the new mark was known
        row.mark = mark
    else:
        row.stopped_at = datetime.now(UTC)
        row.seen_mark = mark
        row.seen_connection = record.installation_id
    db.flush()
    return Verdict.APPLY if row.stopped_at is None else Verdict.HELD


def _settled(row: Any, mark: str, received_at: datetime) -> Verdict | None:
    """What the row already says of a record, or ``None``: the row changes."""
    if row.stopped_at is not None:
        return Verdict.HELD
    if row.mark == mark:
        return Verdict.APPLY
    # until the new mark is known only the one that was left is an old one
    old = row.mark is not None or mark == row.left_mark
    if old and _moment(received_at) < _moment(row.mark_since):
        return Verdict.OLDER
    return None


def stopped(db: Any, tenant_id: UUID) -> set[str]:
    """Applications whose records wait. A stop whose connection was switched off
    or retired ends by itself; one merely held by somebody else does not."""
    found = set()
    held = installations(tenant_id)
    for row in db.scalars(
        sa.select(TenantSourceMark).where(
            TenantSourceMark.tenant_id == tenant_id,
            TenantSourceMark.stopped_at.is_not(None),
        )
    ):
        state = db.scalar(
            sa.select(held.state).where(
                held.tenant_id == tenant_id, held.id == row.seen_connection
            )
        )
        if state == "enabled":
            found.add(row.application)
        else:
            row.stopped_at, row.seen_mark, row.seen_connection = None, "", None
    return found


def confirmed_since(db: Any, tenant_id: UUID, application: str) -> datetime | None:
    """When a person last confirmed a restore of this application, if ever. A
    module takes what arrives after it with the care a restore asks for."""
    row = of(db, tenant_id, application)
    return None if row is None else row.confirmed_at


def present_mark(
    db: Any, tenant_id: UUID, application: str
) -> tuple[str | None, datetime | None]:
    """The mark now taken (``None``: confirmed, and nothing has said it yet) and
    when a person last confirmed a restore."""
    row = of(db, tenant_id, application)
    return (None, None) if row is None else (row.mark, row.confirmed_at)


def recovering(db: Any, tenant_id: UUID, application: str) -> bool:
    """A restore of this application was confirmed and no person has yet said
    that what it sends again was compared."""
    row = of(db, tenant_id, application)
    if row is None or row.confirmed_at is None:
        return False
    return row.compared_at is None or _moment(row.compared_at) < _moment(
        row.confirmed_at
    )


def compared_wait(db: Any, tenant_id: UUID, application: str) -> str:
    """The confirmation a press of "Compared and ready" answers, which the page
    sends back with it; "" where none waits."""
    if not recovering(db, tenant_id, application):
        return ""
    return _moment(of(db, tenant_id, application).confirmed_at).isoformat()


def compared(
    db: Any,
    tenant_id: UUID,
    application: str,
    *,
    actor_party_id: UUID,
    seen: str,
) -> None:
    """A person has compared what was restored. Refused where nothing waits,
    where another restore was confirmed since the page was opened, and while a
    list of the application has not been read to its end since the confirm:
    what has not come can't have been compared."""
    row = of(db, tenant_id, application, lock=True)
    waits = compared_wait(db, tenant_id, application)
    if not waits:
        raise ConflictError(NOTHING_WAITS)
    if seen != waits:
        raise ConflictError(MOVED_ON)
    if unread := _unread(db, tenant_id, application, _moment(row.confirmed_at)):
        raise ConflictError(unread)
    row.compared_at, row.compared_by = datetime.now(UTC), actor_party_id
    record_operation(
        db,
        action="source.compared",
        entity_type="source_mark",
        entity_id=application,
        details={"actor": str(actor_party_id)},
        tenant_id=tenant_id,
    )


def _unread(db: Any, tenant_id: UUID, application: str, since: datetime) -> str:
    """Why the lists of ``application`` can't have been compared, or ""."""
    # imports this module
    from dotmac_integration.local import (
        connections_of,
        connections_of_application,
        read_connections,
    )

    lists: dict[str, list[tuple[Any, str]]] = {}
    for installation, flow, _ in _lists(db, tenant_id, application):
        lists.setdefault(flow.code, []).append((installation, flow.resource))
    mine = connections_of_application(db, tenant_id, application)
    read_by_one = False
    unread: list[str] = []
    for code, held in sorted(lists.items()):
        on = connections_of(db, tenant_id, code) & mine
        if not on:
            continue
        read_by_one = True
        behind = on - read_connections(db, tenant_id, code, since, to_the_end=True)
        unread += [
            f"{resource} of {installation.name}"
            for installation, resource in held
            if installation.id in behind
        ]
    if not read_by_one:
        return NOT_READ_BY_ANY
    if not unread:
        return ""
    return (
        "Not all has been read since the confirmation: "
        f"{', '.join(sorted(unread))}. Wait, or 'Read all again', then press again."
    )


def confirm(
    db: Any,
    tenant_id: UUID,
    application: str,
    *,
    connection_id: UUID,
    actor_party_id: UUID,
    seen: str,
) -> None:
    """A person says the application now being read is the right one. Records it
    published under the earlier mark, still waiting, are not applied. Every list
    of it starts again from the beginning, so that one press is enough.

    Refused where nothing waits for this connection's press, and where what
    waits is no longer what the person saw (``seen``, from ``waiting_for``):
    a second press would otherwise leave the new mark and drop its records."""
    from dotmac_integration import copying, poll_schedule

    now = datetime.now(UTC)
    row = of(db, tenant_id, application, lock=True)
    says = shown(db, tenant_id, application, connection_id)
    if says != "confirm":
        raise ConflictError(ELSEWHERE if says else NOTHING_WAITS)
    if seen != waiting_for(db, tenant_id, application):
        raise ConflictError(MOVED_ON)
    if row is not None:
        if row.mark is not None:
            row.left_mark = row.mark
        # Not stopped: the list is held by its connector, and the new mark is
        # the one the next record brings.
        row.mark = row.seen_mark if row.stopped_at is not None else None
        row.mark_since = row.confirmed_at = now
        row.confirmed_by = actor_party_id
        row.stopped_at, row.seen_mark, row.seen_connection = None, "", None
    for installation, flow, checkpoint in _lists(db, tenant_id, application):
        copying.read_again(db, installation, flow, actor=str(actor_party_id))
        if checkpoint.paused_code != RESTORED:
            continue
        db.refresh(checkpoint)
        poll_schedule.resume_flow(
            db,
            tenant_id=tenant_id,
            checkpoint_id=checkpoint.id,
            actor=str(actor_party_id),
        )
    record_operation(
        db,
        action="source.confirmed",
        entity_type="source_mark",
        entity_id=application,
        details={"actor": str(actor_party_id)},
        tenant_id=tenant_id,
    )


def _lists(db: Any, tenant_id: UUID, application: str) -> list[tuple[Any, Any, Any]]:
    """(connection, flow, list) of every list of this application on the
    connections that aren't retired. One that is off keeps its old place, and
    would stop everything again when it is put on."""
    from dotmac_integration import connections, flows

    held = installations(tenant_id)
    found = []
    for installation in db.scalars(
        sa.select(held).where(held.tenant_id == tenant_id, held.state != "retired")
    ):
        revision = connections.current_revision(db, installation)
        config = {} if revision is None else dict(revision.config_json or {})
        if config.get("source_application") != application:
            continue
        lists = connections.lists_of(db, installation)
        for flow in flows.flows_of(
            installation.connector_key,
            config,
            connections.capabilities_of(db, installation),
        ):
            checkpoint = lists.get(flow.resource)
            if checkpoint is not None:
                found.append((installation, flow, checkpoint))
    return found


def paused(db: Any, tenant_id: UUID, application: str) -> list[tuple[Any, Any, Any]]:
    """The lists their connector holds because the publisher said another mark."""
    return [
        found
        for found in _lists(db, tenant_id, application)
        if found[2].paused_code == RESTORED
    ]


def shown(db: Any, tenant_id: UUID, application: str, connection_id: UUID) -> str:
    """What this connection's page shows: "confirm" the press, "elsewhere" that
    another connection has it, "" nothing waits."""
    row = of(db, tenant_id, application)
    if row is not None and row.stopped_at is not None:
        return "confirm" if row.seen_connection == connection_id else "elsewhere"
    held = [found[0] for found in paused(db, tenant_id, application)]
    if any(installation.id == connection_id for installation in held):
        return "confirm"
    # a list held on a connection that is off asks nothing of the others
    on = any(installation.state == "enabled" for installation in held)
    return "elsewhere" if on else ""


def waiting_for(db: Any, tenant_id: UUID, application: str) -> str:
    """What a press would take now; the page sends it back with the press."""
    row = of(db, tenant_id, application)
    if row is not None and row.stopped_at is not None:
        return f"stopped:{row.seen_mark}"
    return "paused"


__all__ = [
    "RESTORED",
    "Verdict",
    "check",
    "compared",
    "compared_wait",
    "confirm",
    "confirmed_since",
    "of",
    "paused",
    "present_mark",
    "recovering",
    "shown",
    "stopped",
    "waiting_for",
]

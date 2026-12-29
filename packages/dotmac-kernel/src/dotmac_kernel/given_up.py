"""Events the relay gave up on, until a person decides what becomes of each.

One is *open* while its row is ``dead`` and nobody has closed it. A person may
have it tried again, where that can do no harm, or leave it with a reason.
Staff see them through the workspace's list; nothing here commits."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from sqlalchemy import and_, func, not_, or_, select
from sqlalchemy.orm import Session

from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.idempotency_models import IdempotencyRecord, IdempotencyStatus
from dotmac_kernel.messaging.handlers import (
    _SCOPE_PREFIX,
    EVENT_HANDLERS_PROVIDER_KEY,
)
from dotmac_kernel.messaging.models import (
    OutboxEvent,
    OutboxStatus,
    PlatformOutboxEvent,
)
from dotmac_kernel.module_absence import NOT_CAUGHT_UP, _named
from dotmac_kernel.settings_models import (
    SettingDomain,
    SettingValueType,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    holds_since,
    register_specs,
    resolve,
)

#: One database setting, so the relay that keeps the records and the program
#: that offers "Try again" read the same number of days.
COMPLETION_RETENTION_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("relay"),
    key="completion_retention_days",
    value_type=SettingValueType("integer"),
    default=30,
    min_value=1,
    max_value=3650,
    label="Days a record of what was done is kept",
    description="How long it is remembered which listeners finished an event. "
    "An older given-up event that says nothing of them is not run again.",
)
register_specs([COMPLETION_RETENTION_DAYS])

#: How long an event nobody listens to stays waiting after it is due before the
#: relay closes it. Never nothing: during an update the old relay runs beside the
#: new application, whose listener gets the event.
UNHEARD_WAIT_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("relay"),
    key="unheard_event_wait_days",
    value_type=SettingValueType("integer"),
    default=1,
    min_value=1,
    max_value=365,
    label="Days an event nobody listens to waits before it is closed",
)
register_specs([UNHEARD_WAIT_DAYS])

#: How a row says a person closed it (``module_absence`` writes the same).
CLOSED: Final = "closed: "
#: Closed by the relay's housekeeping, not by a person.
NOBODY: Final = CLOSED + "nobody listens to this"
#: The relay's mark of an outcome nobody knows: trying again may do it twice.
TERMINAL: Final = "terminal: "
#: Why one can't be tried again.
UNKNOWN_OUTCOME: Final = "unknown_outcome"
OWN_RECORD: Final = "own_record"
NO_LISTENER: Final = "no_listener"
GONE: Final = "gone"
DISPATCH: Final = "dispatch"
TOO_OLD: Final = "too_old"
NOT_QUEUED: Final = "not_queued"
NEW_LINK: Final = "new_link"

#: ``{event type: ((module code, marks its own record, handler), ...)}``.
_LISTENERS: dict[str, tuple[tuple[str, bool, str], ...]] = {}


class Refused(Exception):
    """Nothing was changed. ``why`` is one of the words above."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


@dataclass(frozen=True, slots=True)
class GivenUp:
    id: UUID
    event_type: str
    #: The modules that were to hear it, else the one that declares the type.
    modules: tuple[str, ...]
    #: The record it is about, as far as the event says.
    about: str
    happened: datetime
    #: The last time it was due: the moment of giving up is not kept.
    tried: datetime
    attempts: int
    error: str
    #: "" when it can be tried again.
    not_again: str
    #: For ``NEW_LINK``: the owner's words for the action that makes one.
    new_link: Any = None

    @property
    def version(self) -> str:
        return f"{self.attempts}:{self.tried.isoformat()}"


#: Sender of a one-time link message (its ``template_provenance``) to the words
#: for the action that makes a new one.
_NEW_LINK_BY: dict[str, Any] = {}


def new_link_by(sender: str, words: Any) -> None:
    """A module that sends one-time links says which action makes a new one."""
    _NEW_LINK_BY[sender] = words


def install_listeners(manifests: Iterable[Any], spec: object) -> None:
    """Who hears each event type, of every installed module and of the app."""
    found: dict[str, list[tuple[str, bool, str]]] = {}
    for manifest in manifests:
        for item in getattr(manifest, "event_handlers", ()):
            found.setdefault(item.event_type, []).append(
                (manifest.name, bool(item.dead_letter), item.name)
            )
    own = (getattr(spec, "providers", None) or {}).get(EVENT_HANDLERS_PROVIDER_KEY)
    if own is not None:
        for event_type in own.event_types:
            found.setdefault(event_type, []).extend(
                ("app", handler.dead_letter is not None, handler.name)
                for handler in own.handlers_for(event_type)
            )
    _LISTENERS.clear()
    _LISTENERS.update({kind: tuple(said) for kind, said in found.items()})


def listener_types() -> frozenset[str]:
    """The types somebody in the installation hears: every installed module,
    running or switched off, and the application itself."""
    return frozenset(_LISTENERS)


def application_types() -> frozenset[str]:
    """The types the application's own handlers hear."""
    return frozenset(
        kind
        for kind, said in _LISTENERS.items()
        if any(code == "app" for code, *_ in said)
    )


def open_condition(model: Any = OutboxEvent) -> Any:
    """Rows of an outbox given up and not yet decided."""
    error = model.last_error
    return and_(
        model.status == OutboxStatus.DEAD.value,
        or_(
            error.is_(None),
            and_(
                not_(error.startswith(CLOSED, autoescape=True)), error != NOT_CAUGHT_UP
            ),
        ),
    )


def _dispatch_type() -> str:
    from dotmac_kernel.delivery_dispatch import DISPATCH_EVENT_TYPE

    return DISPATCH_EVENT_TYPE


def why_not_again(event_type: str, error: str) -> str:
    """A message dispatch has its own audited road, which judges for itself.
    Any other is run again only by handlers that changed nothing on giving up."""
    if event_type == _dispatch_type():
        return ""
    if error.startswith(TERMINAL):
        return UNKNOWN_OUTCOME
    listeners = _LISTENERS.get(event_type, ())
    if not listeners:
        return NO_LISTENER
    if any(marks for _, marks, _name in listeners):
        return OWN_RECORD
    return ""


def _modules(event_type: str) -> tuple[str, ...]:
    from dotmac_kernel.outbox_event_types import active_outbox_event_types

    said = tuple(sorted({code for code, *_ in _LISTENERS.get(event_type, ())}))
    if said:
        return said
    owner = active_outbox_event_types().owner(event_type)
    return (owner,) if owner else ()


#: How the relay stores the listeners that failed, by name.
_FAILED: Final = "HandlerFailed("
_NAMED: Final = re.compile(r"""HandlerFailed\(['"]([^'"]*)""")


def _failed(error: str) -> set[str]:
    """The listeners a stored fault names as failed."""
    found = _NAMED.match(error)
    if found is None:
        return set()
    return {
        name
        for name, colon, _ in (p.partition(": ") for p in found[1].split("; "))
        if colon
    }


#: A fault as Python writes it, ``Kind(...)``, or a database's own words.
_RAW: Final = re.compile(r"\s*([A-Za-z_][\w.]*)\(")
_DATABASE: Final = re.compile(r"\[SQL:|psycopg|DETAIL:")
_DRIVER: Final = re.compile(r"\(psycopg[\w.]*\.(\w+)\)")
_PLACE: Final = re.compile(
    r"""\b(constraint|relation|table|column) \\?["']([\w.]+)\\?["']"""
)


def shown_fault(error: str) -> str:
    """A raw fault can hold the values it failed on: its kind and where, only.
    The text is in the program's log."""
    said = TERMINAL if error.startswith(TERMINAL) else ""
    rest = error[len(said) :]
    if rest.startswith(_FAILED):
        return error  # names and kinds only, by design (``HandlerFailed``)
    raw = _RAW.match(rest)
    if raw is None and _DATABASE.search(rest) is None:
        return error
    driver = _DRIVER.search(rest)
    kind = driver.group(1) if driver else raw.group(1) if raw else "database fault"
    # names before the values begin
    head = re.split(r"DETAIL:|\[SQL:", rest)[0]
    where = ", ".join(dict.fromkeys(f"{w} {n}" for w, n in _PLACE.findall(head)))
    return f"{said}{kind}" + (f", {where}" if where else "")


def _scope(name: str) -> str:
    return f"{_SCOPE_PREFIX}{name}"


#: Where the relay keeps how far it has removed completion records: one record
#: per organisation that never expires, so no purge takes it.
_REMOVED: Final = ("relay.removed_until", "-")


def _mark(db: Session, tenant_id: UUID) -> IdempotencyRecord | None:
    return db.scalar(
        select(IdempotencyRecord)
        .where(
            IdempotencyRecord.tenant_id == tenant_id,
            IdempotencyRecord.scope == _REMOVED[0],
            IdempotencyRecord.key == _REMOVED[1],
        )
        .with_for_update()
    )


def removed_until(db: Session, tenant_id: UUID) -> datetime | None:
    """No record made after this moment has been removed by the relay."""
    row = _mark(db, tenant_id)
    return None if row is None else datetime.fromisoformat(row.result["until"])


def keep_removed_until(db: Session, tenant_id: UUID, made: datetime) -> None:
    """A removed record was made at ``made``. The moment only moves forward.

    The first one kept also covers what an earlier relay removed without
    keeping it: everything older than the default days."""
    made = made if made.tzinfo else made.replace(tzinfo=UTC)
    row = _mark(db, tenant_id)
    if row is not None:
        if made > datetime.fromisoformat(row.result["until"]):
            row.result = {"until": made.isoformat()}
            db.flush()
        return
    earlier = datetime.now(UTC) - timedelta(days=COMPLETION_RETENTION_DAYS.default)
    db.add(
        IdempotencyRecord(
            tenant_id=tenant_id,
            scope=_REMOVED[0],
            key=_REMOVED[1],
            operation="relay.purge",
            status=IdempotencyStatus.EXECUTED.value,
            result={"until": max(made, earlier).isoformat()},
        )
    )
    db.flush()


def _surely_kept(db: Session, row: OutboxEvent) -> bool:
    """Whether the event is so new that no record of it can have been removed:
    newer than the days they are kept, than the last change of that setting (an
    earlier, shorter value may have removed them) and than what was removed."""
    days = resolve(db, COMPLETION_RETENTION_DAYS, tenant_id=None)
    until = removed_until(db, row.tenant_id)
    if until is None:  # nothing kept yet of what was removed: no widening
        days = min(days, COMPLETION_RETENTION_DAYS.default)
    changed = holds_since(db, COMPLETION_RETENTION_DAYS, tenant_id=None)
    made = _aware(row.created_at)
    return made > datetime.now(UTC) - timedelta(days=days) and all(
        since is None or made > _aware(since) for since in (changed, until)
    )


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _may_have_run(db: Session, row: OutboxEvent) -> bool:
    """Whether a listener that finished could run again: it has no completion
    record, the stored fault doesn't name it as failed, and the event is older
    than records are surely kept."""
    if _surely_kept(db, row):
        return False
    heard = {name for *_, name in _LISTENERS.get(row.event_type, ())}
    kept = set(
        db.scalars(
            select(IdempotencyRecord.scope).where(
                IdempotencyRecord.tenant_id == row.tenant_id,
                IdempotencyRecord.key == str(row.id),
            )
        )
    )
    missing = heard - _failed(row.last_error or "")
    return any(_scope(name) not in kept for name in missing)


def _link_sender(db: Session, row: OutboxEvent) -> str:
    """Who sent this given-up message, when it held a one-time link (the link
    was taken out of it); else ""."""
    try:
        dispatch_id = UUID(str((row.payload or {}).get("dispatch_id")))
    except ValueError:
        return ""
    found = db.scalar(
        select(CommunicationDispatch.template_provenance).where(
            CommunicationDispatch.tenant_id == row.tenant_id,
            CommunicationDispatch.dispatch_id == dispatch_id,
            CommunicationDispatch.secret_until.is_not(None),
        )
    )
    return found or ""


def _shown(db: Session, row: OutboxEvent) -> GivenUp:
    error = row.last_error or ""
    not_again = why_not_again(row.event_type, error)
    new_link = None
    if row.event_type == _dispatch_type():
        if sender := _link_sender(db, row):
            not_again, new_link = NEW_LINK, _NEW_LINK_BY.get(sender)
    elif not not_again and _may_have_run(db, row):
        not_again = TOO_OLD
    return GivenUp(
        id=row.id,
        event_type=row.event_type,
        modules=_modules(row.event_type),
        about=_named(row.payload or {}),
        happened=row.created_at,
        tried=row.available_at,
        attempts=row.attempts,
        error=shown_fault(error),
        not_again=not_again,
        new_link=new_link,
    )


def _mine(tenant_id: UUID) -> tuple[Any, ...]:
    return (OutboxEvent.tenant_id == tenant_id, open_condition())


def count(db: Session, tenant_id: UUID) -> int:
    return (
        db.scalar(
            select(func.count()).select_from(OutboxEvent).where(*_mine(tenant_id))
        )
        or 0
    )


def oldest(db: Session, tenant_id: UUID) -> datetime | None:
    return db.scalar(select(func.min(OutboxEvent.created_at)).where(*_mine(tenant_id)))


def found(
    db: Session,
    tenant_id: UUID,
    *,
    ids: Iterable[UUID] | None = None,
    offset: int = 0,
    limit: int = 100,
    newest_first: bool = False,
) -> list[GivenUp]:
    statement = select(OutboxEvent).where(*_mine(tenant_id))
    if ids is not None:
        statement = statement.where(OutboxEvent.id.in_(list(ids)))
    when = OutboxEvent.created_at
    order = when.desc() if newest_first else when
    statement = statement.order_by(order, OutboxEvent.id)
    return [
        _shown(db, row) for row in db.scalars(statement.offset(offset).limit(limit))
    ]


def held(db: Session, tenant_id: UUID, event_id: UUID) -> OutboxEvent | None:
    """The open row, locked; ``None`` when it waits no longer."""
    return db.scalar(
        select(OutboxEvent)
        .where(*_mine(tenant_id), OutboxEvent.id == event_id)
        .with_for_update()
    )


def _close(row: Any, reason: str) -> None:
    # why it was given up stays behind the decision
    row.last_error = f"{CLOSED}{reason} | was: {row.last_error or ''}"[:500]


def _reasoned(reason: str) -> str:
    cleaned = reason.strip()[:200]
    if not cleaned:
        raise ValueError("say why")
    return cleaned


def leave(db: Session, tenant_id: UUID, event_id: UUID, *, reason: str) -> GivenUp:
    reason = _reasoned(reason)
    row = held(db, tenant_id, event_id)
    if row is None:
        raise Refused(GONE)
    was = _shown(db, row)
    _close(row, reason)
    db.flush()
    return was


def try_again(
    db: Session, tenant_id: UUID, event_id: UUID, *, actor_id: str, reason: str
) -> GivenUp:
    """The same row waits again, so what already ran for it does not run twice.
    A message dispatch is requeued by ``delivery_requeue``, which refuses a
    suppressed, receipted or possibly already sent message."""
    reason = _reasoned(reason)
    row = held(db, tenant_id, event_id)
    if row is None:
        raise Refused(GONE)
    was = _shown(db, row)
    if was.not_again:
        raise Refused(was.not_again)
    if row.event_type == _dispatch_type():
        _requeue_dispatch(db, tenant_id, row.payload, actor_id, reason)
        _close(row, f"tried again: {reason}")
    else:
        _waits_again(row)
    db.flush()
    return was


# ── The platform's events: no organisation, the platform administrator's ──


def platform_why_not_again(event_type: str, error: str) -> str:
    """The transport is the app's own, so a type needs no declared handler."""
    if error.startswith(TERMINAL):
        return UNKNOWN_OUTCOME
    if any(marks for _, marks, _name in _LISTENERS.get(event_type, ())):
        return OWN_RECORD
    return ""


def platform_count(db: Session) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(PlatformOutboxEvent)
            .where(open_condition(PlatformOutboxEvent))
        )
        or 0
    )


def platform_found(db: Session, *, limit: int = 100) -> list[GivenUp]:
    model = PlatformOutboxEvent
    rows = db.scalars(
        select(model)
        .where(open_condition(model))
        .order_by(model.created_at, model.id)
        .limit(limit)
    )
    return [
        GivenUp(
            id=row.id,
            event_type=row.event_type,
            modules=_modules(row.event_type),
            about=_named(row.payload or {}),
            happened=row.created_at,
            tried=row.available_at,
            attempts=row.attempts,
            error=shown_fault(row.last_error or ""),
            not_again=platform_why_not_again(row.event_type, row.last_error or ""),
        )
        for row in rows
    ]


def platform_decide(db: Session, event_id: UUID, *, again: bool, reason: str) -> str:
    """Try it again or leave it; the event's type, for the audit line."""
    reason = _reasoned(reason)
    model = PlatformOutboxEvent
    row = db.scalar(
        select(model)
        .where(open_condition(model), model.id == event_id)
        .with_for_update()
    )
    if row is None:
        raise Refused(GONE)
    if not again:
        _close(row, reason)
    elif why := platform_why_not_again(row.event_type, row.last_error or ""):
        raise Refused(why)
    else:
        _waits_again(row)
    db.flush()
    return str(row.event_type)


def _waits_again(row: Any) -> None:
    row.status = OutboxStatus.PENDING.value
    row.attempts = 0
    row.available_at = datetime.now(UTC)
    row.last_error = None
    row.leased_by = None
    row.leased_at = None


def _requeue_dispatch(
    db: Session,
    tenant_id: UUID,
    payload: Mapping[str, Any],
    actor_id: str,
    reason: str,
) -> None:
    from dotmac_kernel.delivery import DeliveryError
    from dotmac_kernel.delivery_requeue import requeue_dead_dispatch

    try:
        result = requeue_dead_dispatch(
            db,
            tenant_id,
            dispatch_id=UUID(str(payload.get("dispatch_id"))),
            actor_id=actor_id,
            reason=reason,
        )
    except (DeliveryError, ValueError) as exc:
        raise Refused(DISPATCH) from exc
    if not result.requeued:  # it still says it waits: nothing would be sent
        raise Refused(NOT_QUEUED)


__all__ = [
    "CLOSED",
    "COMPLETION_RETENTION_DAYS",
    "DISPATCH",
    "GONE",
    "NOBODY",
    "NOT_QUEUED",
    "NEW_LINK",
    "TOO_OLD",
    "NO_LISTENER",
    "OWN_RECORD",
    "UNKNOWN_OUTCOME",
    "GivenUp",
    "Refused",
    "count",
    "found",
    "held",
    "install_listeners",
    "keep_removed_until",
    "new_link_by",
    "removed_until",
    "leave",
    "oldest",
    "open_condition",
    "platform_count",
    "platform_decide",
    "platform_found",
    "platform_why_not_again",
    "shown_fault",
    "try_again",
    "why_not_again",
]

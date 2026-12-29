"""A module off, and back again (`module_choice`).

For each module the installation keeps since when it is off, when it came back
and what was answered. Events that only a switched-off module handles stay
waiting. From switching it on again, every event type it listens to is held by
the relay until that type is settled:

* a module still off listens to it too: it stays held;
* a module that runs listens to it too: nothing is closed, it goes on;
* only returned modules listen: what waited since they went off is closed where
  they say ``"nothing: <reason>"``, or when their catch-up job has finished.
  Where one says neither, a person chooses for each waiting record.

Closed rows are kept and listed. A count that fails stops the answer.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import func, or_, select, update

from dotmac_kernel.messaging.models import OutboxEvent

_LOG = logging.getLogger(__name__)

#: ``{code: {off_since, back, done, answered_by, settled, jobs}}``.
Records = dict[str, dict[str, Any]]
NOT_CAUGHT_UP: Final = "not caught up: the module was switched off"
#: On a waiting row a person has said to deliver.
DELIVER: Final = "to be delivered: an administrator said so"
#: The only payload values the platform administrator is shown.
SAID_OF_A_RECORD: Final = ("kind", "number", "reference")
#: The records shown at once for one event type.
SHOWN: Final = 100


def load(text: object) -> Records:
    return json.loads(str(text)) if text else {}


def dump(records: Records) -> str:
    return json.dumps(records, sort_keys=True)


def changed(
    records: Records, going: Iterable[str], returning: Iterable[str], now: datetime
) -> Records:
    """The records after a saved choice. Off again before the answer keeps the
    earlier start."""
    found = {code: dict(item) for code, item in records.items()}
    for code in going:
        held = found.get(code, {})
        since = held.get("off_since", "") if held and not held.get("done") else None
        found[code] = {"off_since": now.isoformat() if since is None else since}
    for code in returning:
        found.setdefault(code, {"off_since": ""}).update(
            back=now.isoformat(), done="", settled=[], jobs={}
        )
    return found


def asked(records: Records, off: Iterable[str]) -> tuple[str, ...]:
    """The modules that are on again and not yet answered for."""
    gone = set(off)
    return tuple(
        sorted(
            code
            for code, item in records.items()
            if code not in gone and item.get("back") and not item.get("done")
        )
    )


def _handlers(module: Any) -> tuple[Any, ...]:
    """The handlers that stop with their module: an ``even_off`` one goes on, so
    nothing waits for it and nothing of it is closed."""
    return tuple(
        item
        for item in getattr(module, "event_handlers", ())
        if not getattr(item, "even_off", False)
    )


def _owed_types(modules: Iterable[Any]) -> frozenset[str]:
    return frozenset(
        item.event_type
        for m in modules
        for item in getattr(m, "event_handlers", ())
        if getattr(item, "even_off", False)
    )


def _joins(module: Any) -> frozenset[str]:
    """The modules a link joins; empty for a module of its own."""
    return frozenset(getattr(module, "joins", ()))


def _runs(module: Any, off: frozenset[str]) -> bool:
    return module.code not in off and not _joins(module) & off


def _parts(modules: Sequence[Any], code: str, off: frozenset[str]) -> list[Any]:
    """The module and the running links it is joined by."""
    return [
        m for m in modules if (m.code == code or code in _joins(m)) and _runs(m, off)
    ]


def types_of(modules: Iterable[Any]) -> frozenset[str]:
    return frozenset(item.event_type for m in modules for item in _handlers(m))


def only_theirs(
    modules: Iterable[Any], off: Iterable[str], own: Iterable[str]
) -> frozenset[str]:
    """The event types nothing that runs listens to, of what is off. ``own``
    are the types the application handles itself."""
    listed = list(modules)
    gone = frozenset(off)
    asleep = types_of(m for m in listed if not _runs(m, gone))
    awake = types_of(m for m in listed if _runs(m, gone))
    return asleep - awake - frozenset(own)


def held_handlers(
    modules: Iterable[Any], records: Records, off: Iterable[str]
) -> dict[str, frozenset[str]]:
    """For each event type that must stay waiting, the handlers that may not
    have it yet. Every other handler the relay has runs now, each keeping its
    own state, and the event stays for those named or not loaded."""
    listed = list(modules)
    gone = frozenset(off)
    # What a module that is off still waits for, where another switched-off
    # module's ``even_off`` handler would otherwise take the event away.
    asleep = [m for m in listed if not _runs(m, gone)]
    awake = types_of(m for m in listed if _runs(m, gone))
    found: dict[str, set[str]] = {
        event_type: set()
        for event_type in (types_of(asleep) - awake) & _owed_types(asleep)
    }
    for code in asked(records, gone):
        settled = set(records[code].get("settled", ()))
        for module in _parts(listed, code, gone):
            for item in _handlers(module):
                if item.event_type not in settled:
                    found.setdefault(item.event_type, set()).add(item.name)
    return {event_type: frozenset(names) for event_type, names in found.items()}


def held_types(
    modules: Iterable[Any], records: Records, off: Iterable[str]
) -> frozenset[str]:
    """The event types that may not be settled as delivered."""
    return frozenset(held_handlers(modules, records, off))


@dataclass(frozen=True)
class Waiting:
    """One event type a returned module listens to, as it stands."""

    event_type: str
    #: "off" (a module still off listens too), "shared" (a running one does),
    #: "nothing", "job" or "unsaid".
    how: str
    #: Rows waiting that arrived while it was off; undecided ones for "unsaid".
    number: int
    off: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    #: The catch-up jobs the returned module names for it, whatever ``how``.
    jobs: tuple[tuple[str, str], ...] = ()
    #: Handled by other modules while it was off.
    handled: int = 0


def _is_job(word: str) -> bool:
    return bool(word) and word != "nothing" and not word.startswith("nothing:")


def waiting(
    modules: Iterable[Any],
    code: str,
    records: Records,
    off: Iterable[str],
    own: Iterable[str],
) -> list[Waiting]:
    """The unsettled event types of a returned module. Raises where one cannot
    be counted: nothing is answered on a guess."""
    listed = list(modules)
    gone = frozenset(off)
    record = records[code]
    group = set(asked(records, gone))
    mine = _parts(listed, code, gone)
    found = []
    for event_type in sorted(types_of(mine) - set(record.get("settled", ()))):
        listeners = [
            (m, item)
            for m in listed
            for item in _handlers(m)
            if item.event_type == event_type
        ]
        asleep = sorted({m.code for m, _ in listeners if not _runs(m, gone)})
        others = [
            m
            for m, _ in listeners
            if _runs(m, gone) and m.code not in group and not _joins(m) & group
        ]
        since, back = record.get("off_since", ""), record.get("back", "")
        returned = {m.code for m in mine}
        jobs = tuple(
            sorted(
                {
                    (m.code, str(item.after_absence))
                    for m, item in listeners
                    if m.code in returned and _is_job(str(item.after_absence))
                }
            )
        )
        reasons: tuple[str, ...] = ()
        if asleep:
            how = "off"
        elif others or event_type in set(own):
            how = "shared"
        else:
            said = [str(item.after_absence) for _, item in listeners]
            if any(not w or w == "nothing" for w in said):
                how = "unsaid"
            else:
                reasons = tuple(
                    w.removeprefix("nothing:").strip()
                    for w in said
                    if w.startswith("nothing:")
                )
                how = "job" if any(map(_is_job, said)) else "nothing"
        number = count({event_type}, since=since, until=back, undecided=how == "unsaid")
        handled = (
            count({event_type}, since=since, until=back, status="sent")
            if how in ("off", "shared")
            else 0
        )
        found.append(
            Waiting(
                event_type, how, number, tuple(asleep), reasons, jobs, handled=handled
            )
        )
    return found


def _each_organisation(work: Callable[[Any], Any]) -> list[Any]:
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime

    runtime = resolve_database_runtime()
    with runtime.platform_session() as db:
        tenants = list(db.scalars(select(Tenant.id)))
    found = []
    for tenant_id in tenants:
        with runtime.tenant_session(tenant_id) as db:
            found.append(work(db))
    return found


def _within(
    types: Iterable[str],
    since: str,
    until: str,
    undecided: bool,
    status: str = "pending",
) -> list[Any]:
    where = [
        OutboxEvent.status == status,
        OutboxEvent.event_type.in_(sorted(types)),
    ]
    if since:
        where.append(OutboxEvent.created_at >= datetime.fromisoformat(since))
    if until:
        where.append(OutboxEvent.created_at < datetime.fromisoformat(until))
    if undecided:
        where.append(
            or_(
                OutboxEvent.last_error.is_(None),
                ~OutboxEvent.last_error.contains(DELIVER, autoescape=True),
            )
        )
    return where


def count(
    types: Iterable[str],
    since: str = "",
    until: str = "",
    undecided: bool = False,
    status: str = "pending",
) -> int:
    counted = (
        select(func.count())
        .select_from(OutboxEvent)
        .where(*_within(types, since, until, undecided, status))
    )
    return int(sum(_each_organisation(lambda db: db.scalar(counted) or 0)))


def _named(payload: Mapping[str, Any]) -> str:
    """Kind and number of the record an event is about, from what it carries."""
    said = [
        f"{key} {value}"
        for key in SAID_OF_A_RECORD
        if isinstance(value := payload.get(key), str | int)
    ]
    return ", ".join(said)


def first(event_type: str, since: str, until: str) -> list[tuple[str, str, str]]:
    """The undecided records: ``(row id, when, what it is about)``."""
    chosen = (
        select(OutboxEvent.id, OutboxEvent.created_at, OutboxEvent.payload)
        .where(*_within({event_type}, since, until, True))
        .order_by(OutboxEvent.created_at, OutboxEvent.id)
        .limit(SHOWN)
    )
    found = [
        (str(row.id), row.created_at.isoformat(timespec="minutes"), row.payload)
        for rows in _each_organisation(lambda db: db.execute(chosen).all())
        for row in rows
    ]
    found.sort(key=lambda item: (item[1], item[0]))
    return [(row, when, _named(payload or {})) for row, when, payload in found[:SHOWN]]


def close(types: Iterable[str], since: str, until: str) -> int:
    """What waited since the module went off is kept as not caught up."""
    closing = (
        update(OutboxEvent)
        .where(*_within(types, since, until, False))
        .values(status="dead", last_error=NOT_CAUGHT_UP)
    )
    return int(sum(_each_organisation(lambda db: db.execute(closing).rowcount)))


def decide_all(event_type: str, since: str, until: str, reason: str | None) -> int:
    """``decide`` for every undecided record of one type."""
    chosen = (
        update(OutboxEvent)
        .where(*_within({event_type}, since, until, True))
        .values(**_decision(reason))
    )
    return int(sum(_each_organisation(lambda db: db.execute(chosen).rowcount)))


def _decision(reason: str | None) -> dict[str, str]:
    if reason is None:
        return {"last_error": DELIVER}
    return {"status": "dead", "last_error": f"closed: {reason}"[:500]}


def decide(rows: Sequence[Any], reason: str | None) -> int:
    """One person's choice for these waiting rows: ``reason`` closes them,
    ``None`` delivers them when their type is let go."""
    chosen = (
        update(OutboxEvent)
        .where(OutboxEvent.id.in_(list(rows)), OutboxEvent.status == "pending")
        .values(**_decision(reason))
    )
    return int(sum(_each_organisation(lambda db: db.execute(chosen).rowcount)))


#: ``start(app, module, job)``: make the job due for every active organisation
#: and say the runs started; ``state(app, module, job, started)``: "finished"
#: (each ended well), "failed" (one ended badly) or "running". Installed by the
#: module that runs jobs.
_JOBS: list[tuple[Callable[..., Any], Callable[..., str]]] = []


def install_catch_up(
    start: Callable[[Any, str, str], Mapping[str, int]],
    state: Callable[[Any, str, str, Mapping[str, int]], str],
) -> None:
    _JOBS[:] = [(start, state)]


def start_job(app: Any, module: str, job: str) -> dict[str, int]:
    return dict(_JOBS[0][0](app, module, job))


def job_state(app: Any, module: str, job: str, started: Mapping[str, int]) -> str:
    try:
        return str(_JOBS[0][1](app, module, job, started))
    except Exception as exc:  # not known is not finished
        _LOG.warning("catch-up %s not checked: %s", job, type(exc).__name__)
        return "unknown"


def away(db: Any, code: str) -> tuple[str, str]:
    """For the catch-up job itself: since when the module was off and when it
    came back, as ISO text; ("", "") where nothing is said."""
    from dotmac_kernel.module_choice import MODULES_ABSENCE
    from dotmac_kernel.settings_resolver import resolve

    record = load(resolve(db, MODULES_ABSENCE, tenant_id=None)).get(code, {})
    return record.get("off_since", ""), record.get("back", "")

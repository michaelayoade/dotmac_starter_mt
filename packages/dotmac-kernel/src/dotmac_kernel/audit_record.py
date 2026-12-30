"""Changed values, written to the audit in the change's own transaction.

A table declared ``@audited()`` (:mod:`dotmac_kernel.audit_columns`) gets one
audit line per row created, changed or deleted through the ORM. Whoever
changes such a table says who they are first (:func:`set_audit_actor`; the
kernel's sign-in guards do it for a request). Where no person is there, the
running job is the actor (:func:`job_run`: Starter's job runner sets it; an
app with Celery calls :func:`install_celery_job_actor` once). Nothing is
swallowed: no actor, no tenant, no source application or a refused insert fails
the change.

A kind with steps (`dotmac_kernel.doctype.steps`) changes its status by its
actions only, and a new record has the first status: a form, an import, the API,
a rule or a statement is refused here, whichever way it writes. A command of the
road opens this for the tables it writes, and only while it runs; inside
`acting` only the declared step passes, also where a command holds the table. A
trigger, a database function and another client are not seen.

A kind with steps whose history is off is judged the same way and nothing is
written about it: no line, no actor, no moment. Only its status is looked at; an
``update()`` or a statement that names it needs the table open.

A row the database would delete or clear because its parent went (``ON DELETE
CASCADE``/``SET NULL``) is not seen, so such a parent is deleted only through
the ORM, by a relationship that loads and handles the recorded children
(:func:`unrecorded_cascades` checks the declarations); any other delete of the
parent is refused. A migration has its own one-line record,
:mod:`dotmac_kernel.migrations.recorded`.

An ORM ``update()``/``delete()`` statement with a condition is recorded row by
row: the rows are locked in primary key order, written, read again and compared.
Above the ``audit/bulk_row_limit`` setting it is refused, unless it is marked
:func:`as_one_line`, which records how many rows, which columns and by which
condition, without values.

Any other write of a recorded table without the ORM flushing that row (bulk
``insert``, bulk update by primary key, Core, ``text()``, ``bulk_*`` methods) is
refused before it runs.

Limits, which no hook in this process can see: rows the database changes by
itself (triggers, database functions), a ``DO`` block that builds its statement,
the driver's own cursor, a bulk statement a listener runs while the same table
is being saved, writes through a many-to-many ``secondary`` table, and any other
client. A line for a row saved through the ORM leaves out values the database
fills in (server defaults, ``onupdate`` rules), and a changed record number is
recorded under the old number only.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from hashlib import sha256
from math import isfinite
from typing import TYPE_CHECKING, Any, Final, TypeVar, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.engine import Connection, CursorResult, Engine
from sqlalchemy.orm import Mapper, ORMExecuteState, Session, object_session
from sqlalchemy.orm.interfaces import ONETOMANY

from dotmac_kernel.audit import (
    AuditEvent,
    resolve_audit_actor,
    resolve_event_attribution,
)
from dotmac_kernel.audit_columns import declaration_of, is_private
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.request_evidence import UNSET_EVIDENCE, current_evidence
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.source_applications import host_application_or_none
from dotmac_kernel.web_surfaces import STAFF

if TYPE_CHECKING:
    from dotmac_kernel.modules import ModuleManifest

__all__ = [
    "same_asker",
    "acting_for",
    "audience_asking",
    "BULK_ROW_LIMIT",
    "CHANGED_ACTION",
    "CREATED_ACTION",
    "DELETED_ACTION",
    "MIGRATED_ACTION",
    "RECORD_ACTIONS",
    "StatusByAction",
    "UnrecordedWriteError",
    "acting",
    "write_fields",
    "as_one_line",
    "claimed_job",
    "claimed_run",
    "install_celery_job_actor",
    "job_actor",
    "job_run",
    "names_a_person",
    "person_asking",
    "record_type",
    "refuse_unrecorded_cascades",
    "run_requester",
    "set_audit_actor",
    "set_audit_person",
    "unrecorded_cascades",
]

CREATED_ACTION = "record.created"
CHANGED_ACTION = "record.changed"
DELETED_ACTION = "record.deleted"
#: A migration backfill's one line (``dotmac_kernel.migrations.recorded``).
MIGRATED_ACTION = "record.migrated"
RECORD_ACTIONS = (CREATED_ACTION, CHANGED_ACTION, DELETED_ACTION)

BULK_ROW_LIMIT: SettingSpec[int] = SettingSpec(
    domain=SettingDomain("audit"),
    key="bulk_row_limit",
    value_type=SettingValueType("integer"),
    default=5000,
    min_value=1,
    max_value=100_000,
    label="Largest recorded bulk change",
    description="Most rows one statement may change with a line for each.",
)
register_specs([BULK_ROW_LIMIT])

_ONE_LINE = "audit_as_one_line"
_BOUND = 30_000  # values one statement may bind, under every driver's limit
_LITERAL = re.compile(r"'(?:[^']|'')*'|\b\d+(?:\.\d+)?\b")
_Statement = TypeVar("_Statement", sa.Update, sa.Delete)
_ACTOR = "dotmac_audit_actor"
_SIGNED_IN = "dotmac_signed_in_person"
# On a Connection running migrations: table written -> organisations seen.
_MIGRATING = "_dotmac_audit_migrating"
_FLUSH = "dotmac_audit_flush"
_WRITING = "_dotmac_audit_writing"  # on a Connection: tables the flush is writing
_WRITE = re.compile(
    r"\b(insert\s+(?:or\s+\w+\s+)?into|update|delete\s+from|merge\s+into"
    r"|truncate(?:\s+table)?)\s+(?:only\s+)?"
    r'(?:"?(\w+)"?\s*\.\s*)?"?(\w+)"?',
    re.IGNORECASE,
)
# String literals are kept (group 1) while comments are dropped.
_COMMENT = re.compile(r"('(?:[^']|'')*')|/\*.*?\*/|--[^\n]*", re.DOTALL)
_NAME = r'(?:"?\w+"?\s*\.\s*)?"?\w+"?'
_TRUNCATE = re.compile(
    rf"\btruncate(?:\s+table)?\s+((?:only\s+)?{_NAME}(?:\s*,\s*(?:only\s+)?{_NAME})*)",
    re.IGNORECASE,
)
_COPY = re.compile(rf"\bcopy\s+({_NAME})\s*(?:\([^)]*\))?\s*\bfrom\b", re.IGNORECASE)
# Table name -> the recorded tables of that name.
_recorded: dict[str, set[tuple[str | None, str]]] = {}
_tables_recorded: set[sa.Table] = set()
# Tables of kinds with steps, and by name. Those with no history are judged only.
_tables_stepped: set[sa.Table] = set()
_stepped_names: dict[str, set[sa.Table]] = {}
_registries: set[Any] = set()  # of the recorded models
# The cascades above the recorded tables, worked out when first asked.
_links: tuple[_Cascade, ...] | None = None
_CLEARING = {"CASCADE", "SET NULL", "SET DEFAULT"}


class UnrecordedWriteError(RuntimeError):
    """A write that would change a recorded table without an audit line."""


@dataclass(frozen=True, slots=True)
class _Actor:
    actor_type: str
    actor_id: str | None
    actor_label: str | None
    actor_party_id: UUID | None
    tenant_id: UUID | None
    job: _Job | None = None


@dataclass(frozen=True, slots=True, eq=False)
class _Job:
    """One run of a job: two runs of the same name are not the same."""

    name: str
    #: The run whose rights these are; None for a name only recorded by.
    run: str | None = None


def running_job() -> str | None:
    """The job a runner started (`job_run`), or None. Its declared rights are
    the run's rights; a name taken only to record by (`job_actor`) has none."""
    job = _JOB.get()
    return None if job is None else job.run


def set_audit_actor(
    db: Session,
    *,
    actor_type: str,
    actor_id: str | None = None,
    actor_label: str | None = None,
    actor_party_id: UUID | None = None,
    tenant_id: UUID | None = None,
) -> None:
    """Say who is changing records on this session.

    ``tenant_id`` is needed only for a recorded table without a ``tenant_id``
    column of its own. It holds for the request or job run it was set in: a job
    that keeps its session does not inherit the previous run's person.
    """
    actor_type, actor_id = resolve_audit_actor(
        actor_type=actor_type, actor_id=actor_id, actor_party_id=actor_party_id
    )
    db.info[_ACTOR] = _Actor(
        actor_type,
        None if actor_id is None else _number(actor_id),
        None if actor_label is None else actor_label[:160],
        actor_party_id,
        tenant_id,
        _JOB.get(),
    )


#: (person id, audience) of the run a runner is carrying out.
_REQUESTER: ContextVar[tuple[str, str] | None] = ContextVar(
    "dotmac_run_requester", default=None
)


@contextmanager
def run_requester(person_id: str | None, audience: str | None) -> Iterator[None]:
    """For the runner only, around the whole run: who asked for it and as what.
    Nothing inside can say another."""
    if _REQUESTER.get() is not None:
        raise RuntimeError("the run's requester is said once")
    token = _REQUESTER.set((person_id or "", audience or ""))
    try:
        yield
    finally:
        _REQUESTER.reset(token)


def _stored_person(db: Session, ref: str, tenant_id: UUID, row_id: UUID) -> object:
    """Read from the database the person the declared column of one row names."""
    module, _, name = ref.partition(":")
    model_name, _, column = name.partition(".")
    model: Any = getattr(importlib.import_module(module), model_name)
    return db.scalar(
        sa.select(getattr(model, column)).where(
            model.tenant_id == tenant_id, model.id == row_id
        )
    )


def _may_act_as(
    db: Session,
    person_id: UUID,
    tenant_id: UUID,
    audience: str,
    stored: UUID | None,
) -> bool:
    from dotmac_kernel.permissions import active_permissions

    job = running_job()
    if job is None:
        return False
    catalogue = active_permissions()
    how = catalogue.job_acts_for(job)
    if how == "requester":
        return stored is None and _REQUESTER.get() == (str(person_id), audience)
    if how == "stored_person" and stored is not None:
        ref = catalogue.job_person_column(job)
        return _stored_person(db, ref, tenant_id, stored) == person_id
    return False


@contextmanager
def acting_for(
    db: Session,
    *,
    person_id: UUID,
    audience: str,
    label: str,
    tenant_id: UUID,
    stored: UUID | None = None,
) -> Iterator[None]:
    """Inside a job or task that declares ``acts_for``, and nowhere else: the
    session asks as the run's requester, or as the person the declared column of
    the row ``stored`` names. Anybody else is refused. Every right is that
    person's as ``audience`` as it is now, and the history says ``label``. Put
    back afterwards; the block holds the flush of its changes."""
    from dotmac_kernel.person_now import SERVICE_REF, own_sign_in, person_now

    if not _may_act_as(db, person_id, tenant_id, audience, stored):
        raise ForbiddenError("This work does not act for that person.")
    person = person_now(db, tenant_id, person_id, audience)
    if person is None:
        raise ForbiddenError("This person has no rights now.")
    before = {key: db.info[key] for key in (_ACTOR, _SIGNED_IN) if key in db.info}
    if (getattr(person, "session_ref", None) or "").startswith(SERVICE_REF):
        # not a person: its own actor type, and nobody's party
        db.info[_SIGNED_IN] = person
        set_audit_actor(
            db,
            actor_type="service",
            actor_id=str(person_id),
            actor_label=label[:160],
            tenant_id=tenant_id,
        )
    else:
        set_audit_person(
            db,
            person_id=person_id,
            name=label,
            tenant_id=tenant_id,
            party_id=None if own_sign_in() else person_id,
            signed_in=person,
        )
    try:
        yield
        db.flush()
    finally:
        for key in (_ACTOR, _SIGNED_IN):
            db.info.pop(key, None)
        db.info.update(before)


@contextmanager
def asking_for_a_visit(
    db: Session, person_id: UUID, tenant_id: UUID, name: str
) -> Iterator[None]:
    """For `access_links` only: the session asks as this person and holds no
    sign-in, so no right is found for them. Put back afterwards."""
    before = {key: db.info[key] for key in (_ACTOR, _SIGNED_IN) if key in db.info}
    set_audit_person(db, person_id=person_id, name=name, tenant_id=tenant_id)
    try:
        yield
    finally:
        for key in (_ACTOR, _SIGNED_IN):
            db.info.pop(key, None)
        db.info.update(before)


@contextmanager
def same_asker(asked: Session, other: Session, *, tenant_id: UUID) -> Iterator[None]:
    """``other``, a session of its own for part of one request, asks as whoever
    ``asked`` does, with that person as they are now; a person who may no longer
    sign in is refused. Nobody on ``asked``: nobody on ``other``."""
    from dotmac_kernel.models import Party
    from dotmac_kernel.person_now import person_now
    from dotmac_kernel.signed_in import SignedInPerson

    actor = _actor(asked)
    signed = asked.info.get(_SIGNED_IN)
    person: object = None
    if signed is not None:
        who = cast(Any, signed)
        found = person_now(other, tenant_id, who.id, getattr(who, "audience", STAFF))
        if found is None:
            raise ForbiddenError("This person has no rights now.")
        person = (
            found if isinstance(signed, SignedInPerson) else other.get(Party, who.id)
        )
    before = {key: other.info[key] for key in (_ACTOR, _SIGNED_IN) if key in other.info}
    if actor is not None:
        other.info[_ACTOR] = actor
    if person is not None:
        other.info[_SIGNED_IN] = person
    try:
        yield
        other.flush()
    finally:
        for key in (_ACTOR, _SIGNED_IN):
            other.info.pop(key, None)
        other.info.update(before)


def as_signed_in(db: Session, person: object) -> None:
    """The same actor, asking as ``person``: a staff member's own records."""
    db.info[_SIGNED_IN] = person


def signed_in_person(db: Session) -> object:
    """What the sign-in guard put on the session, if it did."""
    return db.info.get(_SIGNED_IN)


def person_asking(db: Session) -> str | None:
    """The id of the person the session asks as, or None: nobody, or a job."""
    actor = _actor(db)
    return None if actor is None or actor.actor_type != "user" else actor.actor_id


def service_acting(db: Session) -> str | None:
    """The id of the actor that is not a person and that the session asks as."""
    held = getattr(db, "info", None)
    actor = held.get(_ACTOR) if isinstance(held, dict) else None
    if isinstance(actor, _Actor) and actor.actor_type == "service":
        return actor.actor_id
    return None


def audience_asking(db: Session) -> str | None:
    """As whom the person of the session signed in, or None: nobody, or a job."""
    signed: Any = db.info.get(_SIGNED_IN)
    if person_asking(db) is None or signed is None:
        return None
    # the kernel's own staff sign-in gives the party itself, which names none
    return getattr(signed, "audience", STAFF) or None


def names_a_person(db: Session) -> bool:
    """That this session was given a person: by a sign-in guard or as the one
    changing records."""
    actor = db.info.get(_ACTOR)
    return db.info.get(_SIGNED_IN) is not None or (
        actor is not None and actor.actor_type == "user"
    )


def set_audit_person(
    db: Session | None,
    *,
    person_id: UUID,
    name: str,
    tenant_id: UUID,
    party_id: UUID | None = None,
    signed_in: object = None,
) -> None:
    """What the sign-in guards call. A guard given no session has nothing a
    change could be written through.

    ``signed_in`` is the person the guard established (a kernel ``Party`` or an
    app's ``SignedInPerson``), for a later rights check on this session."""
    if db is None:
        return
    db.info[_SIGNED_IN] = signed_in
    set_audit_actor(
        db,
        actor_type="user",
        actor_id=str(person_id),
        actor_label=name[:160],
        actor_party_id=party_id,
        tenant_id=tenant_id,
    )


_JOB: ContextVar[_Job | None] = ContextVar("dotmac_audit_job", default=None)


@contextmanager
def job_actor(name: str) -> Iterator[None]:
    """Changes made inside, with no person named on the session, are by
    ``job: <name>``. The block must hold the flush of those changes. It gives
    no rights: a job runner uses `job_run`."""
    current = _JOB.get()
    token = _JOB.set(_Job(name, None if current is None else current.run))
    try:
        yield
    finally:
        _JOB.reset(token)


@contextmanager
def job_run(name: str) -> Iterator[None]:
    """For a job runner: `job_actor`, and the run acts with what the job or task
    ``name`` declares. A run started inside a run keeps the outer one's rights."""
    current = _JOB.get()
    outer = None if current is None else current.run
    token = _JOB.set(_Job(name, outer or name))
    try:
        yield
    finally:
        _JOB.reset(token)


_CLAIMED: ContextVar[tuple[str, str] | None] = ContextVar(
    "dotmac_claimed_run", default=None
)


@contextmanager
def claimed_run(kind: str, name: str) -> Iterator[None]:
    """What the runner claimed: a ``job`` or a ``task``. Only the runner opens
    it, around the whole run; nothing inside can open another, so a handler
    cannot say it is a job it is not (:func:`job_actor` can be opened by any
    code and says nothing about this)."""
    if _CLAIMED.get() is not None:
        raise RuntimeError("a run is already claimed")
    token = _CLAIMED.set((kind, name))
    try:
        yield
    finally:
        _CLAIMED.reset(token)


def claimed_job() -> str | None:
    """``module.job`` of the job run the runner claimed; ``None`` otherwise."""
    claimed = _CLAIMED.get()
    return claimed[1] if claimed is not None and claimed[0] == "job" else None


def install_celery_job_actor(signals: Any) -> None:
    """``install_celery_job_actor(celery.signals)``: every task's changes are by
    ``job: <task name>``."""
    running: dict[str, Token[_Job | None]] = {}

    def start(task_id: str, task: Any, **_: Any) -> None:
        running[task_id] = _JOB.set(_Job(task.name, task.name))

    def stop(task_id: str, **_: Any) -> None:
        if token := running.pop(task_id, None):
            _JOB.reset(token)

    signals.task_prerun.connect(start, weak=False)
    signals.task_postrun.connect(stop, weak=False)


def _actor(session: Session) -> _Actor | None:
    actor: _Actor | None = session.info.get(_ACTOR)
    job = _JOB.get()
    if actor is not None and actor.job is job:
        return actor
    if job is None:
        return None
    return _Actor("system", job.name[:120], f"job: {job.name}"[:160], None, None)


def record_type(table: sa.Table) -> str:
    """The audit's ``entity_type`` for a recorded table."""
    return table.fullname


# ── Cascades from above ─────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Cascade:
    """Deleting a row of ``parent`` makes the database touch ``child``."""

    child: sa.Table
    parent: sa.Table
    columns: frozenset[str]
    deletes: bool


def _cascades() -> tuple[_Cascade, ...]:
    """Upwards from every recorded table, through the parents whose own rows a
    cascade would delete. The tenants table is left out: the audit lines go
    with their tenant."""
    global _links
    if _links is not None:
        return _links
    found: list[_Cascade] = []
    seen: set[sa.Table] = set()
    frontier = [(table, False) for table in _tables_recorded]
    while frontier:
        child, deletes_only = frontier.pop()
        for constraint in child.foreign_key_constraints:
            clause = (constraint.ondelete or "").upper()
            if clause not in _CLEARING or (deletes_only and clause != "CASCADE"):
                continue
            parent = constraint.referred_table
            if parent.name == "tenants" and parent.schema in (None, "public"):
                continue
            columns = frozenset(constraint.column_keys)
            found.append(_Cascade(child, parent, columns, clause == "CASCADE"))
            if parent not in seen:
                seen.add(parent)
                frontier.append((parent, True))
    _links = tuple(found)
    return _links


def _handled(mapper: Mapper[Any], link: _Cascade) -> bool:
    """Whether deleting through this mapper loads the children and deletes (or
    clears) them itself, so that each is recorded."""
    for relation in mapper.relationships:
        if (
            relation.direction is ONETOMANY
            and link.child in relation.mapper.tables
            and {child.key for _, child in relation.synchronize_pairs} == link.columns
            and not relation.viewonly
            and relation.passive_deletes is False
            and relation.lazy != "noload"
            and (relation.cascade.delete or not link.deletes)
        ):
            return True
    return False


def unrecorded_cascades(*registries: Any) -> list[str]:
    """Every cascade above a recorded table that no ORM relationship of the
    parent takes over, as ``child(columns) <- parent``. Without arguments, the
    declarative bases of the recorded models are read; a parent mapped by
    another base is passed as its ``registry``."""
    mappers = [m for registry in registries or _registries for m in registry.mappers]
    missing = []
    for link in _cascades():
        owners = [m for m in mappers if link.parent in m.tables]
        if not owners or not all(_handled(m, link) for m in owners):
            columns = ", ".join(sorted(link.columns))
            missing.append(
                f"{link.child.fullname}({columns}) <- {link.parent.fullname}"
            )
    return sorted(missing)


def refuse_unrecorded_cascades() -> None:
    """Start-up: a recorded table the database could change by itself."""
    if missing := unrecorded_cascades():
        raise UnrecordedWriteError(
            "the database would change recorded rows unseen; give each parent a "
            f"relationship that loads and handles them: {', '.join(missing)}"
        )


# ── What the flush sees ─────────────────────────────────────────────────────


def _tables(mapper: Mapper[Any]) -> list[sa.Table]:
    found: list[sa.Table] = []
    for table in mapper.tables:
        if not isinstance(table, sa.Table):
            continue
        declared = declaration_of(table)
        if declared is not None and declared.record:
            found.append(table)
    return found


def _attributes(mapper: Mapper[Any], table: sa.Table) -> list[tuple[str, sa.Column]]:
    return [
        (attribute.key, column)
        for attribute in mapper.column_attrs
        for column in attribute.columns
        if isinstance(column, sa.Column) and column.table is table
    ]


def _number(value: str) -> str:
    """A record number that fits its column; a longer one keeps its start and
    is told apart by a digest of the whole."""
    if len(value) <= 120:
        return value
    return f"{value[:87]}~{sha256(value.encode()).hexdigest()[:32]}"


def _plain(value: Any) -> Any:
    if isinstance(value, float) and not isfinite(value):
        return str(value)  # JSON has no such number
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Enum):
        return _plain(value.value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, UUID | Decimal):
        return str(value)
    raise ValueError(f"a {type(value).__name__} value cannot be written to the audit")


def _change(column: sa.Column, **values: Any) -> dict[str, Any]:
    """One field's entry. A private column, or a value of a kind that cannot be
    written faithfully, is named and nothing more."""
    if is_private(column):
        return {"field": column.name, "private": True}
    try:
        return {"field": column.name} | {k: _plain(v) for k, v in values.items()}
    except ValueError:
        return {"field": column.name, "private": True}


def _old_key(mapper: Mapper[Any], table: sa.Table, state: Any) -> tuple[Any, ...]:
    identity = dict(
        zip((c.key for c in mapper.primary_key), state.identity, strict=True)
    )
    return tuple(identity[c.key] for c in table.primary_key.columns)


def _keyed(table: sa.Table, keys: list[tuple[Any, ...]]) -> sa.ColumnElement[bool]:
    key_columns = list(table.primary_key.columns)
    if len(key_columns) == 1:
        return key_columns[0].in_([key[0] for key in keys])
    return sa.tuple_(*key_columns).in_(keys)


def _read_rows(
    connection: Connection,
    table: sa.Table,
    keys: Iterable[tuple[Any, ...]],
    *,
    lock: str | None = "change",
) -> dict[tuple[Any, ...], dict[str, Any]]:
    """The rows by primary key, locked in that order so that two writers never
    wait for each other. ``change`` takes the lock an ordinary update takes,
    which leaves room for rows that only refer to this one."""
    key_columns = list(table.primary_key.columns)
    wanted = list(keys)
    try:
        wanted.sort()
    except TypeError:  # values that do not compare, such as enums
        wanted.sort(key=lambda key: tuple(str(part) for part in key))
    # One statement locks in the database's own order; only a list beyond what
    # a statement can bind is cut, in value order.
    size = _BOUND // len(key_columns)
    found: dict[tuple[Any, ...], dict[str, Any]] = {}
    for start in range(0, len(wanted), size):
        part = wanted[start : start + size]
        statement = sa.select(table).where(_keyed(table, part)).order_by(*key_columns)
        if lock:
            statement = statement.with_for_update(key_share=lock == "change")
        for row in connection.execute(statement).mappings():
            key = tuple(row[c] for c in key_columns)
            found[key] = {c.name: row[c] for c in table.columns}
    return found


def _flush_of(session: Session) -> dict[str, Any]:
    return session.info.setdefault(
        _FLUSH, {"lines": [], "old": {}, "new": {}, "connections": set()}
    )


def _before_flush(session: Session, context: Any, instances: Any) -> None:
    """Read, in one query per table, the rows about to be changed or deleted."""
    _end_flush(session)
    wanted: dict[tuple[sa.Table, Mapper[Any]], list[tuple[Any, ...]]] = {}
    gone: set[tuple[sa.Table, Mapper[Any]]] = set()
    for instance in (*session.dirty, *session.deleted):
        going = instance in session.deleted
        state = sa.inspect(instance)
        if state.identity is None:
            continue
        for table in _tables(state.mapper):
            wanted.setdefault((table, state.mapper), []).append(
                _old_key(state.mapper, table, state)
            )
            if going:
                gone.add((table, state.mapper))
    for table, mapper in sorted(wanted, key=lambda item: item[0].fullname):
        connection = session.connection(bind_arguments={"mapper": mapper})
        lock = "delete" if (table, mapper) in gone else "change"
        keys = wanted[(table, mapper)]
        for key, row in _read_rows(connection, table, keys, lock=lock).items():
            _flush_of(session)["old"][(table, key)] = row


def _before_delete(mapper: Mapper[Any], connection: Connection, target: Any) -> None:
    above = [link for link in _cascades() if link.parent in mapper.tables]
    for link in above:
        if not _handled(mapper, link):
            raise UnrecordedWriteError(
                f"deleting from {link.parent.fullname} would change "
                f"{link.child.fullname} inside the database, unrecorded: give "
                "the parent a relationship that handles those rows"
            )
    if above:
        session = object_session(target)
        assert session is not None
        _flush_of(session)["connections"].add(connection)
        connection.__dict__.setdefault(_WRITING, set()).update(
            (link.parent.schema, link.parent.name) for link in above
        )
    _before_write(mapper, connection, target)


# ── Statuses change by actions ──────────────────────────────────────────────

#: (tables whose status may change, tables that may be born in a later one).
_STEPS_OPEN: ContextVar[tuple[frozenset[sa.Table], frozenset[sa.Table]]] = ContextVar(
    "dotmac_steps_open", default=(frozenset(), frozenset())
)


#: (table, from, to): what `acting` allows while its block runs.
_ACTING: ContextVar[tuple[tuple[sa.Table, frozenset[str], str], ...]] = ContextVar(
    "dotmac_acting", default=()
)


#: ``(schema, table)`` of every module whose command is in its ``then``: closed
#: to `acting`, one within another too.
_THEN: ContextVar[frozenset[tuple[str, str]]] = ContextVar(
    "dotmac_then", default=frozenset()
)
#: What nobody pressed, named on every audit line written while it is set.
_CAUSE: ContextVar[str] = ContextVar("dotmac_cause", default="")


class StatusByAction(ConflictError):
    """A status was about to be written by something else than an action."""


@contextmanager
def _steps_by_action(
    writes: Iterable[sa.Table], opens: Iterable[sa.Table] = ()
) -> Iterator[None]:
    """For `dotmac_kernel.commands` only, while one of its commands runs."""
    token = _STEPS_OPEN.set((frozenset(writes), frozenset(opens)))
    try:
        yield
    finally:
        _STEPS_OPEN.reset(token)


@contextmanager
def _then_open(module: ModuleManifest) -> Iterator[None]:
    """For `dotmac_kernel.commands` only, while a command's ``then`` runs: no
    status is open, and every table of the command's own module stays closed to
    `acting` too."""
    closed = {(module.db_schema or "", name) for name in module.tables}
    steps_token = _STEPS_OPEN.set((frozenset(), frozenset()))
    then_token = _THEN.set(_THEN.get() | closed)
    try:
        yield
    finally:
        _THEN.reset(then_token)
        _STEPS_OPEN.reset(steps_token)


@contextmanager
def acting(
    db: Session, module: ModuleManifest, model: type, code: str, *, cause: str = ""
) -> Iterator[None]:
    """For the owner of a kind with steps, in its own service: move the status by
    the declared action ``code``. Only while a money command runs, only records of
    ``model``, only from the action's statuses to its own. What is written inside
    is saved on leaving. Every other road stays refused.

    ``cause``: for what nobody pressed. It needs no command, only one of the
    causes the action declares (``follows=``), and stands in the audit line.
    Never for a money table, approvals, banking, payroll, a step that books, or
    inside a rule."""
    from dotmac_kernel.doctype import kind_of

    table: sa.Table = model.__table__  # type: ignore[attr-defined]
    kind = kind_of(table)
    actions = () if kind is None else kind.lifecycle.actions
    action = next((item for item in actions if item.code == code), None)
    mine = table.name in module.tables and (table.schema or "") == (
        module.db_schema or ""
    )
    if cause and kind is None:  # its steps aren't composed: nothing is guarded
        yield
        return
    running = bool(_STEPS_OPEN.get()[0]) or bool(_THEN.get())
    if (
        action is None
        or not action.to
        or not mine
        or (table.schema or "", table.name) in _THEN.get()
        or not (running or cause)
        or (cause and not _may_follow(module, model, action, cause))
    ):
        raise StatusByAction("A status changes by its actions only.", code="by_action")
    db.flush()  # what was pending is judged without this
    token = _ACTING.set(
        (*_ACTING.get(), (table, frozenset(action.from_states), action.to))
    )
    cause_token = _CAUSE.set(cause) if cause else None
    try:
        yield
        db.flush()
    finally:
        _ACTING.reset(token)
        if cause_token is not None:
            _CAUSE.reset(cause_token)


def write_fields(model: type, row: Any, values: Mapping[str, Any]) -> None:
    """A form's own values onto ``row``, a ``model``: whatever they name, never
    its status, which changes by its steps or declared moves. A form writer uses
    this in place of a loop of ``setattr``: a command holds the table open, so
    such a loop could write any status it was given."""
    from dotmac_kernel.doctype import kind_of

    table: sa.Table = model.__table__  # type: ignore[attr-defined]
    kind = kind_of(table)
    if kind is not None and kind.lifecycle.column:
        column = table.columns[kind.lifecycle.column]
        if sa.inspect(model).get_property_by_column(column).key in values:
            raise _by_action_only(column)
    for name, value in values.items():
        setattr(row, name, value)


def _may_follow(module: ModuleManifest, model: type, action: Any, cause: str) -> bool:
    # imported here: both stand on this module
    from dotmac_kernel import command_guard
    from dotmac_kernel.record_actions import books

    return (
        cause in action.follows
        and command_guard._by_rule.get() is None
        and model.__tablename__  # type: ignore[attr-defined]
        not in command_guard.rule_closed(module)
        and not books(model, action.code)
    )


def _stepped(table: sa.Table) -> tuple[sa.Column, str] | None:
    """The status column of a kind with steps, or with declared moves, and its
    first status."""
    from dotmac_kernel.doctype import kind_of

    kind = kind_of(table)
    if kind is None or not (kind.lifecycle.actions or kind.lifecycle.moves):
        return None
    return table.columns[kind.lifecycle.column], kind.lifecycle.start


def _by_action_only(column: sa.Column) -> StatusByAction:
    said = column.info.get("dotmac_field")
    label = getattr(said, "label", column.name)
    return StatusByAction(f"{label} changes by its actions only.", code="by_action")


def _may_start(table: sa.Table) -> tuple[str, ...]:
    from dotmac_kernel.doctype import kind_of

    kind = kind_of(table)
    return () if kind is None else kind.lifecycle.may_start


def _moves(table: sa.Table) -> dict[str, tuple[str, ...]]:
    """The declared moves of a status nobody presses; empty for any other."""
    from dotmac_kernel.doctype import kind_of

    kind = kind_of(table)
    return {} if kind is None else dict(kind.lifecycle.moves)


def _born(table: sa.Table, mapper: Mapper[Any], state: Any) -> None:
    found = _stepped(table)
    # a command's open table lets no record be born past a declared move
    if found is None or (table in _STEPS_OPEN.get()[1] and not _moves(table)):
        return
    column, start = found
    value = state.dict.get(mapper.get_property_by_column(column).key)
    if value is None:
        if column.default is not None and column.default.is_scalar:
            value = column.default.arg
        elif column.server_default is not None:
            given: Any = getattr(column.server_default, "arg", "")
            value = str(getattr(given, "text", given)).split("::")[0].strip("'")
    said = str(getattr(value, "value", value))
    if said != start and said not in _may_start(table):
        raise _by_action_only(column)


def _held_by_acting(table: sa.Table) -> list[tuple[frozenset[str], str]]:
    return [(froms, to) for held, froms, to in _ACTING.get() if held is table]


def _open_to(table: sa.Table) -> bool:
    """A command holds the table open and no `acting` says which step this is.
    Never for declared moves: those are judged on every road."""
    return (
        table in _STEPS_OPEN.get()[0]
        and not _held_by_acting(table)
        and not _moves(table)
    )


def _moved(table: sa.Table, column: sa.Column, before: Any, after: Any) -> None:
    found = _stepped(table)
    if found is None or found[0] is not column or _open_to(table):
        return
    if not isinstance(after, sa.ClauseElement):
        if before == after:
            return
        was, now = (str(getattr(v, "value", v)) for v in (before, after))
        if now in _moves(table).get(was, ()):
            return
        for from_states, to in _held_by_acting(table):
            if was in from_states and now == to:
                return
    raise _by_action_only(column)


def _no_history(table: sa.Table) -> bool:
    said = declaration_of(table)
    return said is None or not said.record


def _judged_only(mapper: Mapper[Any]) -> list[sa.Table]:
    """The mapper's tables with steps and no history."""
    return [
        table
        for table in mapper.tables
        if table in _tables_stepped
        and _no_history(table)
        and _stepped(table) is not None
    ]


def _judge_steps(mapper: Mapper[Any], connection: Connection, target: Any) -> None:
    """The steps of a record with no history: judged as it is written, against
    what is stored, and nothing is said about it."""
    tables = _judged_only(mapper)
    session = object_session(target)
    if not tables or session is None or target in session.deleted:
        return
    _flush_of(session)["connections"].add(connection)
    state = sa.inspect(target)
    for table in tables:
        if state.identity is None:
            _born(table, mapper, state)
        else:
            column = table.columns[_stepped(table)[0].key]  # type: ignore[index]
            attribute = mapper.get_property_by_column(column).key
            if state.attrs[attribute].history.has_changes():
                key = _old_key(mapper, table, state)
                stored = _read_rows(connection, table, [key]).get(key)
                if stored is not None:
                    after = state.dict.get(attribute)
                    _moved(table, column, stored[column.name], after)
        # the statement that follows is the one just judged
        connection.__dict__.setdefault(_WRITING, set()).add((table.schema, table.name))


def _judged(mapper: Mapper[Any], connection: Connection) -> None:
    for table in _judged_only(mapper):
        _written(mapper, connection, table)


def _before_write(mapper: Mapper[Any], connection: Connection, target: Any) -> None:
    _judge_steps(mapper, connection, target)
    tables = _tables(mapper)
    if not tables:
        return
    session = object_session(target)
    assert session is not None
    flush = _flush_of(session)
    flush["connections"].add(connection)
    writing = connection.__dict__.setdefault(_WRITING, set())
    writing.update((table.schema, table.name) for table in tables)
    state = sa.inspect(target)
    if state.identity is None:
        for table in tables:
            _born(table, mapper, state)
        return
    # Values set now are expired after the statement when they are SQL.
    flush["new"][state] = {
        attribute.key: state.dict.get(attribute.key)
        for attribute in mapper.column_attrs
        if state.attrs[attribute.key].history.has_changes()
    }
    for table in tables:
        key = _old_key(mapper, table, state)
        if (table, key) not in flush["old"]:  # a cascade or an orphan
            for found, row in _read_rows(connection, table, [key]).items():
                flush["old"][(table, found)] = row


def _parents(table: sa.Table, row: Any) -> dict[str, Any]:
    """For the removal line of a part: the records it belonged to, so that the
    history can be shown to who reads them."""
    from dotmac_kernel.doctype import seen_through

    found = {
        column: {"kind": kind, "id": str(row[column])}
        for column, kind in seen_through(table)
        if row.get(column) is not None
    }
    return {"parents": found} if found else {}


def _line(
    session: Session,
    connection: Connection,
    table: sa.Table,
    action: str,
    key: Iterable[Any],
    tenant_id: Any,
    changes: list[dict[str, Any]],
    said: dict[str, Any] | None = None,
) -> None:
    values = _values(
        session,
        table,
        action,
        ":".join(str(part) for part in key),
        tenant_id,
        {"changes": changes, **(said or {})},
    )
    _flush_of(session)["lines"].append((connection, values))


def _values(
    session: Session,
    table: sa.Table,
    action: str,
    entity_id: str | None,
    tenant_id: Any,
    details: dict[str, Any],
) -> dict[str, Any]:
    actor = _actor(session)
    if actor is None:
        raise UnrecordedWriteError(
            f"{table.fullname} is recorded and nobody said who is changing it: "
            "call set_audit_actor(session, ...) first"
        )
    tenant = tenant_id if tenant_id is not None else actor.tenant_id
    if tenant is None:
        raise UnrecordedWriteError(
            f"{table.fullname}: no tenant for the audit line; give "
            "set_audit_actor(..., tenant_id=...)"
        )
    evidence = current_evidence()
    known = evidence is not UNSET_EVIDENCE
    if cause := _CAUSE.get():
        details = details | {"cause": cause}
    return {
        "tenant_id": tenant,
        "actor_type": actor.actor_type,
        "actor_id": actor.actor_id,
        "actor_label": actor.actor_label,
        "actor_party_id": actor.actor_party_id,
        "source_application": resolve_event_attribution(None),
        "action": action,
        "entity_type": record_type(table),
        "entity_id": None if entity_id is None else _number(entity_id),
        "request_id": evidence.request_id if known else None,
        "ip_address": (evidence.client_address or None) if known else None,
        "user_agent": evidence.user_agent[:255] or None if known else None,
        "details": details,
    }


def _written(mapper: Mapper[Any], connection: Connection, table: sa.Table) -> None:
    connection.__dict__.get(_WRITING, set()).discard((table.schema, table.name))


def _after_insert(mapper: Mapper[Any], connection: Connection, target: Any) -> None:
    state = sa.inspect(target)
    for table in _tables(mapper):
        values = {
            column.name: state.dict.get(key)
            for key, column in _attributes(mapper, table)
        }
        changes = [
            _change(column, new=values[column.name])
            for _, column in _attributes(mapper, table)
            if values[column.name] is not None
            and not column.primary_key
            and column.name != "tenant_id"  # the line's own tenant
        ]
        key = [values[c.name] for c in table.primary_key.columns]
        session = object_session(target)
        assert session is not None
        _line(
            session,
            connection,
            table,
            CREATED_ACTION,
            key,
            values.get("tenant_id"),
            changes,
        )
    for table in _tables(mapper):
        _written(mapper, connection, table)
    _judged(mapper, connection)


def _after_update(mapper: Mapper[Any], connection: Connection, target: Any) -> None:
    _judged(mapper, connection)
    tables = _tables(mapper)
    if not tables:
        return
    session = object_session(target)
    assert session is not None
    state = sa.inspect(target)
    new = _flush_of(session)["new"].pop(state, {})
    for attribute in mapper.column_attrs:
        if state.attrs[attribute.key].history.has_changes():
            new.setdefault(attribute.key, state.dict.get(attribute.key))
    for table in tables:
        key = _old_key(mapper, table, state)
        old = _flush_of(session)["old"].get((table, key))
        if old is None:
            raise UnrecordedWriteError(f"{table.fullname}: no earlier row to compare")
        changes = []
        for name, column in _attributes(mapper, table):
            if name not in new:
                continue
            before, after = old[column.name], new[name]
            _moved(table, column, before, after)
            if hasattr(after, "__clause_element__") or isinstance(
                after, sa.ClauseElement
            ):
                # Worked out by the database: named, with the value not known.
                changes.append(_change(column, old=before) | {"computed": True})
            elif before != after:
                changes.append(_change(column, old=before, new=after))
        if changes:
            _line(
                session,
                connection,
                table,
                CHANGED_ACTION,
                key,
                old.get("tenant_id"),
                changes,
            )
        _written(mapper, connection, table)


def _after_delete(mapper: Mapper[Any], connection: Connection, target: Any) -> None:
    for link in _cascades():
        if link.parent in mapper.tables:
            _written(mapper, connection, link.parent)
    session = object_session(target)
    state = sa.inspect(target)
    for table in _tables(mapper):
        assert session is not None
        key = _old_key(mapper, table, state)
        old = _flush_of(session)["old"].get((table, key))
        # A removed record leaves its one line and none of its values; a row
        # somebody else had already removed leaves none here.
        if old is not None:
            _line(
                session,
                connection,
                table,
                DELETED_ACTION,
                key,
                old.get("tenant_id"),
                [],
                _parents(table, old),
            )
        _written(mapper, connection, table)


def _after_flush(session: Session, context: Any) -> None:
    flush = session.info.get(_FLUSH)
    if not flush:
        return
    by_connection: dict[Connection, list[dict[str, Any]]] = {}
    for connection, values in flush["lines"]:
        by_connection.setdefault(connection, []).append(values)
    for connection, lines in by_connection.items():
        connection.execute(sa.insert(AuditEvent), lines)
    _end_flush(session)


def _end_flush(session: Session, *_: Any) -> None:
    flush = session.info.pop(_FLUSH, None)
    for connection in flush["connections"] if flush else ():
        connection.__dict__.pop(_WRITING, None)


# ── Statements that change many rows ────────────────────────────────────────


def as_one_line(statement: _Statement) -> _Statement:
    """Record this ``update()``/``delete()`` as one line: how many rows, which
    columns and by which condition, with no values. For changes too large or
    too mechanical for a line each."""
    return statement.execution_options(**{_ONE_LINE: True})


@contextmanager
def _together(session: Session, connection: Connection) -> Iterator[None]:
    """The write and its lines: an error leaves neither, even if it is caught
    and the transaction committed."""
    if connection.dialect.name == "sqlite":
        raw: Any = connection.connection.dbapi_connection
        if not raw.in_transaction:  # or releasing the savepoint would commit
            connection.exec_driver_sql("BEGIN")
    savepoint = connection.begin_nested()
    try:
        yield
    except BaseException:
        savepoint.rollback()
        session.expire_all()  # loaded objects may show what was undone
        raise
    savepoint.commit()


def _writer(session: Session, table: sa.Table, tenants: Iterable[Any]) -> None:
    """Refuse before writing what could not be given a line afterwards."""
    actor = _actor(session)
    if actor is None:
        raise UnrecordedWriteError(
            f"{table.fullname} is recorded and nobody said who is changing it: "
            "call set_audit_actor(session, ...) first"
        )
    if actor.tenant_id is None and any(tenant is None for tenant in tenants):
        raise UnrecordedWriteError(
            f"{table.fullname}: no tenant for the audit line; give "
            "set_audit_actor(..., tenant_id=...)"
        )
    resolve_event_attribution(None)


def _refuse_statement_status(state: ORMExecuteState, mapper: Mapper[Any]) -> None:
    """An ``update()`` of a record with no history that names its status, by
    condition or by key, needs the table open: its rows can't be judged."""
    statement: Any = state.statement
    for table in _judged_only(mapper):
        if table.name != statement.table.name or _open_to(table):
            continue
        column = table.columns[_stepped(table)[0].key]  # type: ignore[index]
        given: Any = state.parameters or {}
        rows = given if isinstance(given, list) else [given]
        named = {name for row in rows for name in row}
        assigned = dict(statement._values or {}) | dict(statement._ordered_values or ())
        named |= {getattr(c, "name", str(c)) for c in assigned}
        if named & {column.name, mapper.get_property_by_column(column).key}:
            raise _by_action_only(column)


def _bulk(state: ORMExecuteState) -> Any:
    if not (state.is_update or state.is_delete) or not state.is_orm_statement:
        return None
    mapper = state.bind_mapper
    if mapper is not None and state.is_update:
        _refuse_statement_status(state, mapper)
    if mapper is None or isinstance(state.parameters, list):
        return None  # a write by primary key: refused as any other
    statement: Any = state.statement
    table = next((t for t in _tables(mapper) if t.name == statement.table.name), None)
    if table is None:
        return None
    if state.is_delete and any(link.parent is table for link in _cascades()):
        raise UnrecordedWriteError(
            f"{table.fullname} has rows the database would remove with it: delete "
            "each through the ORM"
        )
    session = state.session
    if state.execution_options.get("autoflush", session.autoflush):
        session.flush()
    connection = session.connection(bind_arguments=state.bind_arguments)
    if state.execution_options.get(_ONE_LINE):
        return _bulk_one_line(state, connection, table)

    actor = _actor(session)
    tenant = actor.tenant_id if actor else None
    limit = resolve(session, BULK_ROW_LIMIT, tenant_id=tenant)
    key_columns = list(table.primary_key.columns)
    found = sa.select(*table.columns).order_by(*key_columns).limit(limit + 1)
    if statement.whereclause is not None:
        found = found.where(statement.whereclause)
    found = found.with_for_update(key_share=state.is_update, of=table)
    rows = connection.execute(found, state.parameters or {}).mappings().all()
    if len(rows) > limit:
        raise UnrecordedWriteError(
            f"{table.fullname}: more than {limit} rows in one statement "
            "(setting audit/bulk_row_limit). Change fewer at a time, or mark the "
            "statement as_one_line(...)"
        )
    old = {
        tuple(row[c] for c in key_columns): {c.name: row[c] for c in table.columns}
        for row in rows
    }
    keys = list(old)
    _writer(session, table, (row.get("tenant_id") for row in old.values()))
    # Exactly the rows read: one that appears meanwhile is not changed unseen.
    attributes = [
        getattr(mapper.class_, mapper.get_property_by_column(c).key)
        for c in key_columns
    ]
    if len(attributes) == 1:
        only = attributes[0].in_([key[0] for key in keys])
    else:
        only = sa.tuple_(*attributes).in_(keys)
    with _together(session, connection):
        with _allow_writes(connection, (table.schema, table.name)):
            result: Any = state.invoke_statement(statement=statement.where(only))
        if not isinstance(result, CursorResult):  # RETURNING: read it first
            result = result.freeze()()
        new = _read_rows(connection, table, keys, lock=None)
        lines = []
        for key, before in old.items():
            after = new.get(key)
            entity_id = ":".join(str(part) for part in key)
            if state.is_delete:
                if after is None:
                    lines.append(
                        _values(
                            session,
                            table,
                            DELETED_ACTION,
                            entity_id,
                            before.get("tenant_id"),
                            {"changes": [], **_parents(table, before)},
                        )
                    )
                continue
            if after is None:
                raise UnrecordedWriteError(
                    f"{table.fullname}: a changed row can no longer be read"
                )
            for column in table.columns:
                _moved(table, column, before[column.name], after[column.name])
            changes = [
                _change(column, old=before[column.name], new=after[column.name])
                for column in table.columns
                if before[column.name] != after[column.name]
            ]
            if changes:
                lines.append(
                    _values(
                        session,
                        table,
                        CHANGED_ACTION,
                        entity_id,
                        before.get("tenant_id"),
                        {"changes": changes},
                    )
                )
        if lines:
            connection.execute(sa.insert(AuditEvent), lines)
    return result


def _bulk_one_line(
    state: ORMExecuteState, connection: Connection, table: sa.Table
) -> Any:
    session = state.session
    mapper = state.bind_mapper
    assert mapper is not None
    statement: Any = state.statement
    where = statement.whereclause
    tenant_column = table.columns.get("tenant_id")
    tenant = None
    needs: tuple[Any, ...] = (None,)  # the organisation the line will need
    if tenant_column is not None:
        # Locked in key order, as every other writer of these rows locks them.
        found = sa.select(tenant_column).order_by(*table.primary_key.columns)
        if where is not None:
            found = found.where(where)
        found = found.with_for_update(key_share=state.is_update, of=table)
        tenants = set(connection.execute(found, state.parameters or {}).scalars())
        if len(tenants) > 1:
            raise UnrecordedWriteError(
                f"{table.fullname}: one line covers one organisation; narrow "
                "the condition to one"
            )
        attribute = getattr(
            mapper.class_, mapper.get_property_by_column(tenant_column).key
        )
        # No row of another organisation is written without being counted here.
        if tenants:
            tenant = tenants.pop()
            needs = (tenant,)
            statement = statement.where(attribute == tenant)
        else:
            needs = ()  # nothing is written
            statement = statement.where(sa.false())
    _writer(session, table, needs)
    stepped = _stepped(table)
    if state.is_update and stepped and not _open_to(table):
        # One line holds no values, so naming the status at all is refused.
        assigned = dict(statement._values or {}) | dict(statement._ordered_values or ())
        if stepped[0].name in {getattr(c, "name", str(c)) for c in assigned}:
            raise _by_action_only(stepped[0])
    with _together(session, connection):
        with _allow_writes(connection, (table.schema, table.name)):
            result: Any = state.invoke_statement(statement=statement)
        if isinstance(result, CursorResult):
            count = result.rowcount
        else:  # RETURNING: read it, and count what it returned
            frozen = result.freeze()
            count = len(frozen.data)
            result = frozen()
        if count:
            _one_line(state, connection, table, tenant, count)
    return result


def _one_line(
    state: ORMExecuteState,
    connection: Connection,
    table: sa.Table,
    tenant: Any,
    count: int,
) -> None:
    statement: Any = state.statement
    where = statement.whereclause
    columns: list[str] = []
    if state.is_update:
        assigned = dict(statement._values or {}) | dict(statement._ordered_values or ())
        columns = sorted(getattr(c, "name", str(c)) for c in assigned)
    condition = "all rows"
    if where is not None:
        compiled = str(where.compile(dialect=connection.dialect))
        condition = _LITERAL.sub("?", compiled)[:500]
    action = CHANGED_ACTION if state.is_update else DELETED_ACTION
    line = _values(
        state.session,
        table,
        action,
        None,
        tenant,
        {"count": count, "columns": columns, "condition": condition},
    )
    connection.execute(sa.insert(AuditEvent), [line])


# ── What goes past the ORM ──────────────────────────────────────────────────


def _writes(statement: str) -> list[tuple[str, str, str]]:
    """``(verb, schema, table)`` for every table the statement writes."""
    statement = _COMMENT.sub(lambda m: m[1] or " ", statement)
    found = _WRITE.findall(statement)
    for verb, pattern in (("truncate", _TRUNCATE), ("copy", _COPY)):
        for listed in pattern.findall(statement):
            for item in listed.split(","):
                *schema, name = item.split()[-1].replace('"', "").split(".")
                found.append((verb, schema[0] if schema else "", name))
    return found


def _refuse_status_statement(
    connection: Connection, verb: str, schema: str, name: str, statement: str
) -> None:
    """A statement without the ORM that sets the status of a record with steps
    and no history. A migration writes as it is."""
    if verb.lower().startswith(("delete", "truncate", "copy")):
        return
    if connection.__dict__.get(_MIGRATING) is not None:
        return
    for table in _stepped_names.get(name.lower(), ()):
        if schema and table.schema and schema.lower() != table.schema.lower():
            continue
        found = _stepped(table)
        if found is None or not _no_history(table) or _open_to(table):
            continue
        if (table.schema, table.name) in connection.__dict__.get(_WRITING, ()):
            continue
        text = _COMMENT.sub(lambda m: m[1] or " ", statement)
        start = re.search(r"\bset\b", text, re.IGNORECASE)
        assigns = rf'(?:\bset|,)\s*(?:"?\w+"?\s*\.\s*)?"?{found[0].name}"?\s*='
        if start and re.search(assigns, text[start.start() :], re.IGNORECASE):
            raise _by_action_only(found[0])


def _refuse_unrecorded(
    connection: Connection,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    for verb, schema, name in _writes(statement):
        _refuse_status_statement(connection, verb, schema, name, statement)
        guarded = set(_recorded.get(name.lower(), ()))
        if verb.lower().startswith(("delete", "truncate")):
            guarded |= {
                (link.parent.schema, link.parent.name)
                for link in _cascades()
                if link.parent.name.lower() == name.lower()
            }
        for table_schema, table_name in guarded:
            if schema and table_schema and schema.lower() != table_schema.lower():
                continue
            if (table_schema, table_name) in connection.__dict__.get(_WRITING, ()):
                continue
            migrating = connection.__dict__.get(_MIGRATING)
            if migrating is not None:
                key = (table_schema, table_name)
                if key in _recorded.get(table_name.lower(), ()):
                    # Before the statement: it may remove the last row.
                    migrating.setdefault(key, set()).update(
                        _organisations(connection, *key)
                    )
            else:
                raise UnrecordedWriteError(
                    f"{name} is recorded, or above a recorded table: write it "
                    "through the ORM, one object each, so the audit sees it"
                )


@contextmanager
def _allow_writes(
    connection: Connection, *tables: tuple[str | None, str]
) -> Iterator[None]:
    """The named ``(schema, table)`` may be written: its caller writes the
    lines."""
    writing = connection.__dict__.setdefault(_WRITING, set())
    added = set(tables) - writing
    writing.update(added)
    try:
        yield
    finally:
        writing.difference_update(added)


#: A server command (`dotmac-app-key`) wrote sealed columns.
SEALED_ACTION: Final = "app_key.secrets_written"


@contextmanager
def _sealed_by_command(
    connection: Connection, command: str, schema: str | None, name: str
) -> Iterator[set[Any]]:
    """For `record_secrets` alone: its statements write one sealed column by
    text. The caller puts each organisation written into the set; one line per
    organisation then says which table and command."""
    touched: set[Any] = set()
    with _allow_writes(connection, (schema, name)):
        yield touched
    if touched:
        connection.execute(
            sa.insert(AuditEvent),
            [
                {
                    "tenant_id": tenant,
                    "actor_type": "system",
                    "actor_id": "app-keys",
                    "actor_label": command,
                    "source_application": host_application_or_none(),
                    "action": SEALED_ACTION,
                    "entity_type": f"{schema}.{name}" if schema else name,
                    "details": {"command": command},
                }
                for tenant in sorted(touched, key=str)
            ],
        )


# ── Migrations ──────────────────────────────────────────────────────────────


@contextmanager
def _migrating(connection: Connection) -> Iterator[None]:
    connection.__dict__[_MIGRATING] = {}
    try:
        yield
    finally:
        connection.__dict__.pop(_MIGRATING, None)


def _organisations(connection: Connection, schema: str | None, name: str) -> set[Any]:
    table = next(t for t in _tables_recorded if (t.schema, t.name) == (schema, name))
    tenant: Any = table.columns.get("tenant_id")
    if tenant is None:
        tenant = sa.table("tenants", sa.column("id", sa.Uuid())).c.id
    found = connection.execute(sa.select(tenant).distinct()).scalars()
    return {value for value in found if value is not None}


def _migration_lines(connection: Connection, revision: str) -> None:
    """One ``record.migrated`` line per organisation and table the revision
    wrote."""
    touched = connection.__dict__.get(_MIGRATING)
    if not touched:
        return
    lines = []
    for (schema, name), before in touched.items():
        for tenant in before | _organisations(connection, schema, name):
            lines.append(
                {
                    "tenant_id": tenant,
                    "actor_type": "system",
                    "actor_id": f"migration {revision}"[:120],
                    "actor_label": f"changed by migration {revision}"[:160],
                    "source_application": host_application_or_none(),
                    "action": MIGRATED_ACTION,
                    "entity_type": f"{schema}.{name}" if schema else name,
                    "details": {},
                }
            )
    touched.clear()
    if lines:
        connection.execute(sa.insert(AuditEvent), lines)


_LISTENERS = (
    (Session, "before_flush", _before_flush),
    (Session, "after_flush", _after_flush),
    (Session, "after_soft_rollback", _end_flush),
    (Session, "do_orm_execute", _bulk),
    (Mapper, "before_insert", _before_write),
    (Mapper, "before_update", _before_write),
    (Mapper, "before_delete", _before_delete),
    (Mapper, "after_insert", _after_insert),
    (Mapper, "after_update", _after_update),
    (Mapper, "after_delete", _after_delete),
    (Engine, "before_cursor_execute", _refuse_unrecorded),
)


def _listen() -> None:
    for target, name, listener in _LISTENERS:
        if not event.contains(target, name, listener):
            event.listen(target, name, listener)


def guard_steps(table: sa.Table) -> None:
    """For `dotmac_kernel.doctype`, where a kind is declared: the status of a
    kind with steps is judged on every road, recorded or not."""
    if _stepped(table) is None:
        return
    _listen()
    _tables_stepped.add(table)
    _stepped_names.setdefault(table.name.lower(), set()).add(table)


def status_judged(table: sa.Table) -> bool:
    """Whether a write of this table's status is judged as it runs."""
    return table in _tables_stepped


def record_table(table: sa.Table, registry: Any = None) -> None:
    """Start recording a declared table (``audited`` calls this)."""
    global _links
    _links = None
    _listen()
    _recorded.setdefault(table.name.lower(), set()).add((table.schema, table.name))
    _tables_recorded.add(table)
    if registry is not None:
        _registries.add(registry)

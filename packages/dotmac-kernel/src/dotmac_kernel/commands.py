"""The one road for a change to money: lock, read again, judge, save or nothing.

A module declares a `Command` and calls `run_command`. The road checks the
right, knows a request it has seen, locks the records in one fixed order and
reads them after the lock, answers an effect that already happened, and only then
runs the module's rule. The caller's transaction saves; nothing here commits.

The rule is handed the locked rows, the input and the time, and no session. Their
relations do not load, and the save refuses a change to a row nobody locked, so it
changes those rows and returns new ones.

A command that declares a `booking` books after its rule, in the same save
(`dotmac_kernel.booking`). Its record's status and whether it is in the books are
two facts, both in the answer.

A record and its lines are one: whatever hangs under a written record by the
definition (its lines, its links with details, this module's added fields) is
locked with it, read again, and looked up again after the locks. The person is the one signed in on the
session (`audit_record`), never only the one the caller names.

One transaction takes its locks once, in one order. A second command in the
same save may only need rows already locked; commands that need more are given
together to `run_together`, which locks everything first.

The road tells the database how long a command may wait for a lock, run one
statement and sit idle, so a stopped caller does not keep the others waiting.
The first two are put back when the command ends; the idle limit stays until the
save ends, as the locks do. A shorter limit already set is kept. PostgreSQL 16
has no limit for a whole transaction.

Needs PostgreSQL at READ COMMITTED: after waiting for a lock, the next read sees
what the other transaction saved.

The names beginning with an underscore that stand alone below are the road's
steps. The kit (`dotmac_kernel.testing.commands`) replaces one at a time to show
that its cases fail without it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, fields, is_dataclass, replace
from datetime import datetime
from decimal import Decimal
from functools import partial
from inspect import isroutine
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import ColumnElement, Select, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, raiseload

from dotmac_kernel import booking as ledger_port
from dotmac_kernel import command_guard, command_reading, contributions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import (
    _actor,
    _number,
    _steps_by_action,
    _then_open,
    record_type,
    running_job,
    signed_in_person,
)
from dotmac_kernel.booking import Booking, LedgerRefusal, observe
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.doctype import children_of, kind_named, kind_of, kinds_by_table
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    DomainError,
    ForbiddenError,
)
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.idempotency import (
    IdempotencyConflict,
    IdempotentOutcome,
    execute_once,
)
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.modules import ModuleManifest, ModuleRegistryError
from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER
from dotmac_kernel.needs import (
    WENT_ON,
    Incomplete,
    forget_note,
    missing,
    missing_elsewhere,
    note,
    save_notes,
)
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.person_now import SERVICE_REF
from dotmac_kernel.security import hash_token
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.transactions import conflict_savepoint

DONE = "done"
REPEAT = "repeat"
ALREADY_DONE = "already_done"
_KEY_KINDS = frozenset({"form", "message", "job"})
_HELD = "dotmac_road_locks"
_together: ContextVar[bool] = ContextVar("dotmac_run_together", default=False)


@dataclass(frozen=True, slots=True)
class _Press:
    """The outermost step of what is being done."""

    step: tuple[str, str, UUID | None]  # kind, action, record
    marked: bool  # it, or a step above, goes on with something missing
    reported: bool = False  # it came as a bank or provider report


_press: ContextVar[_Press | None] = ContextVar("dotmac_press", default=None)
#: While `run_together` runs its own commands: each is asked by who asked it.
_asked: ContextVar[bool] = ContextVar("dotmac_press_together", default=False)


@contextmanager
def pressing(
    step: tuple[str, str, UUID | None],
    *,
    marked: bool,
    reported: bool = False,
    named: Callable[[], bool] | None = None,
) -> Iterator[bool]:
    """Remembers the outermost step; yields whether ``step`` is that one.

    ``reported``: the step may be asked by a report and this is one. Only the
    outermost press says it: what a person pressed stays a person's.

    ``named``: whether a need names the step. Such a step without the mark may
    not stand below one with it: refused for something missing, it would undo
    what must be kept. Said at the first try, whether anything is missing or
    not."""
    outer = _press.get()
    own = outer is None or (
        outer.step[:2] == step[:2]
        and (None in (outer.step[2], step[2]) or outer.step[2] == step[2])
    )
    if (
        outer is not None
        and outer.marked
        and not marked
        and not own
        and named is not None
        and named()
    ):
        raise RuntimeError(
            f"{step[0]}.{step[1]} has a need and is carried out below a step that "
            "goes on even with something missing: mark it even_off or queue it"
        )
    now = (
        _Press(step, marked, reported)
        if outer is None
        else replace(outer, marked=outer.marked or marked)
    )
    token = _press.set(now)
    try:
        yield own
    finally:
        _press.reset(token)


#: While a ``then`` runs: the commands named to ``first`` for it.
_named: ContextVar[frozenset[str]] = ContextVar(
    "dotmac_named_first", default=frozenset()
)


@dataclass(frozen=True, slots=True)
class Because:
    """The command that is in its ``then`` now. Set by the kernel only."""

    module: str
    command: str
    record_id: UUID


#: While a ``then`` runs: that command, and the commands its module says may
#: follow from it (``ModuleManifest.consequences``).
_because: ContextVar[tuple[Because, tuple[str, ...]] | None] = ContextVar(
    "dotmac_command_because", default=None
)


def _limit_spec(
    key: str, default: int, label: str, description: str
) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain("command_road"),
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        min_value=1,
        max_value=600,
        label=label,
        description=description,
    )


LOCK_WAIT_SECONDS = _limit_spec(
    "lock_wait_seconds",
    5,
    "Longest wait for records",
    "Seconds a change to money waits for records another one holds, then gives up.",
)
STATEMENT_SECONDS = _limit_spec(
    "statement_seconds",
    30,
    "Longest database step",
    "Seconds one database step of a change to money may take.",
)
IDLE_SECONDS = _limit_spec(
    "idle_seconds",
    60,
    "Longest pause holding records",
    "Seconds a change to money may hold its records doing nothing before the "
    "database ends it.",
)
register_specs([LOCK_WAIT_SECONDS, STATEMENT_SECONDS, IDLE_SECONDS])
_LIMITS = (
    ("lock_timeout", LOCK_WAIT_SECONDS),
    ("statement_timeout", STATEMENT_SECONDS),
    ("idle_in_transaction_session_timeout", IDLE_SECONDS),
)


class LockOrderError(RuntimeError):
    """A programming error: a second command in one save wanted rows that were
    not locked at the start. Use `run_together`."""


@dataclass(frozen=True, slots=True)
class Key:
    """One request, by what sent it: a form, a message or a job run. Never built
    from what the request is about; that is the effect's identity."""

    kind: str
    value: str

    def __post_init__(self) -> None:
        if self.kind not in _KEY_KINDS or not self.value.strip():
            raise ValueError("a key is a form, message or job value")


@dataclass(frozen=True, slots=True)
class Answer:
    outcome: str
    record_id: UUID
    by: str | None
    at: datetime | None
    #: The record's state now, not when it was done.
    state: str | None
    #: Whether an entry stands in the books now; None for a command that books
    #: nothing. Never worked out from ``state``.
    in_books: bool | None = None


def stated_result(run: Callable[..., object]) -> str:
    """What ``run`` says it gives back, as it is written; "" where it says
    nothing. A function gives an answer or a list only if it says so: the start
    refuses the others, before anybody presses."""
    while isinstance(run, partial):
        run = run.func
    if not isroutine(run):  # an object that is called
        run = type(run).__call__
    held = getattr(run, "__annotations__", {})
    if "return" not in held:
        return ""
    said = held["return"]
    if isinstance(said, str):
        return said.strip("'\" ")
    return "None" if said is None else str(getattr(said, "__name__", said))


def refuse_silent_rule(name: str, rule: Callable[..., object]) -> None:
    """A rule gives the new rows, ``[]`` where there are none: a list is made of
    its answer, so one that says it gives None stops the start."""
    if stated_result(rule) in ("None", "NoneType"):
        raise ModuleRegistryError(
            f"command {name!r}: its rule {named_function(rule)} says it gives "
            "None; a rule returns the new rows, [] where there are none"
        )


def named_function(run: Callable[..., object]) -> str:
    """``module.function``, for a refusal at the start."""
    while isinstance(run, partial):
        run = run.func
    name = getattr(run, "__qualname__", type(run).__qualname__)
    return f"{getattr(run, '__module__', '')}.{name}"


@dataclass(frozen=True)
class Locked:
    """What the command locked, read after the lock, and who is asking."""

    rows: Mapping[type, Sequence[Any]]
    actor_id: str
    tenant_id: UUID
    #: Only for a command that names its root or says what it locks instead
    #: (`Command.no_root`); see `session`.
    reader: Session | None = None

    def session(self) -> Session:
        """The session, to read what the command's lock covers. Only for a command
        that names its root (`Command.root`): every writer of those rows locks it.
        One under no root declares its locks instead (`Command.no_root`)."""
        if self.reader is None:
            raise RuntimeError("only a command that names its root reads here")
        return self.reader

    def all(self, model: type) -> Sequence[Any]:
        return self.rows.get(model, ())

    def one(self, model: type) -> Any | None:
        rows = self.all(model)
        return rows[0] if rows else None


@dataclass(frozen=True)
class Effect:
    """What the database allows once: the named unique rule.

    ``identity`` and ``content`` give column names and values from the input.
    ``live`` are the states of ``column`` in which the rule holds.
    """

    constraint: str
    identity: Callable[[Any], Mapping[str, Any]]
    content: Callable[[Any], Mapping[str, Any]]
    live: tuple[str, ...]
    column: str = "status"


@dataclass(frozen=True)
class Move:
    """A state change of one record the input names."""

    record_id: Callable[[Any], UUID]
    #: None leaves the state as it is.
    end: str | None
    from_states: tuple[str, ...]
    #: What the person reads for a state that cannot make this move.
    refusals: Mapping[str, str] = field(default_factory=dict)
    column: str = "status"


@dataclass(frozen=True)
class Equality:
    """A sum that must always agree; ``sql`` returns the rows where it does not.
    Run by the kit, not on every call."""

    name: str
    sql: str


@dataclass(frozen=True, slots=True)
class Ground:
    """Why a command may run for somebody who does not hold its right: a name
    the command lists (``grounds``) and what proves it. Only the owner's own
    code passes one to `run_command`; no page, API, rule or bulk road can."""

    name: str
    run_id: UUID


_GROUNDED: dict[str, tuple[str, ...]] = {}


def grounded_commands() -> Mapping[str, tuple[str, ...]]:
    """Every command that also runs on a ground, for the start and for review."""
    return dict(_GROUNDED)


@dataclass(frozen=True)
class NoRoot:
    """A command under no root that reads its session all the same. It WIDENS
    the guard of `Locked.session`, so it is declared, with why, and with what
    is locked instead: names, rows or both. Every other writer of what is read
    takes the same, or a database rule stands behind it."""

    reason: str
    #: Names taken as locks until the save ends, one holder at a time for each
    #: company and name, from the input. Taken before any row.
    keys: Callable[[Any], tuple[str, ...]] | None = None
    #: The rows `Command.find` names are the lock.
    rows: bool = False


@dataclass(frozen=True)
class Command:
    name: str
    module: ModuleManifest
    permission: str
    #: The audit action, declared by the module's manifest.
    action: str
    #: The model whose row the answer is about.
    record: type
    #: Ids to lock, by model. Reads only, without locks; raises `NotFoundError`
    #: for a record the input names that is not there.
    find: Callable[[Session, UUID, Any], Mapping[type, Iterable[UUID]]]
    #: Changes the locked rows and returns the new ones.
    rule: Callable[[Locked, Any, datetime], Sequence[Any]]
    #: Every model the command writes.
    writes: tuple[type, ...]
    #: Who did it and when, from the record.
    stamp: Callable[[Any], tuple[str | None, datetime | None]]
    effect: Effect | None = None
    move: Move | None = None
    equalities: tuple[Equality, ...] = ()
    #: Models in which a new record may have a later state than the first.
    opens: tuple[type, ...] = ()
    booking: Booking | None = None
    #: Why this cannot be done now, from the locked rows and the input.
    blocked: Callable[[Locked, Any], ConflictError | None] | None = None
    #: The input's ``reason`` must say something.
    needs_reason: bool = False
    #: Never asked by a job, a schedule or a rule.
    person_only: bool = False
    #: Only a job asks it: the system records a fact, a person never does.
    job_only: bool = False
    #: ... except to record what a bank or provider reported (a message key).
    on_report: bool = False
    #: The one record that covers rows the database does not let the app lock
    #: (entries that are only ever added). It is locked first, the rule may then
    #: read through `Locked.session`, and no child rows are locked with what is
    #: written. Every command that writes those tables names the same root
    #: (`root_problems`).
    root: type | None = None
    #: Instead of a root, for a command that stands under none and reads.
    no_root: NoRoot | None = None
    #: Further documents this command books, in the same save. Each names its
    #: documents with `Booking.of`.
    more_bookings: tuple[Booking, ...] = ()
    #: The owner's own functions know a repeat (their idempotency record and
    #: unique rules), so there is no effect to name and no state to move. The
    #: rule returns the record as it stands. The module's `repeat_rules` names
    #: the database rule that holds it.
    owner_repeats: bool = False
    #: An outsider's action on a record with no state to move: the module's own
    #: function does it (`record_actions.carried_by`). This declaration holds
    #: its name, right and lock only; `run_command` never runs it.
    carried: bool = False
    #: Grounds (``<module>.<name>``, declared by that module) on which the right
    #: is not asked. The module that declares one checks it, inside this command
    #: after its locks, and refuses it for anything but this record, this
    #: content, once. ``person_only`` stays.
    grounds: tuple[str, ...] = ()
    #: With grounds: the content the decision was about, from the locked rows.
    ground_content: Callable[[Locked, Any], str] | None = None
    #: The command name the decision was asked for, when it is another one (the
    #: command that refuses is cleared by the run asked for approving).
    ground_for: str = ""
    #: This command records a refusal, and which one the decision must have
    #: been: "rejected" or "sent_back".
    ground_refused: str = ""
    #: Only the ground does it: offered to no person.
    ground_only: bool = False
    #: Its caller may give `run_command` a ``then``: what is booked after it.
    then: bool = False
    #: May this follow from another module's command, for somebody without this
    #: right? Asked after the locks and answered from this module's own locked
    #: rows. None: never. A command with it names its root.
    consequence: Callable[[Locked, Any, Because], bool] | None = None
    #: With ``carried_by(inside=True)``: the locked rows load their relations.
    loads: bool = False

    def __post_init__(self) -> None:
        def refuse(why: str) -> None:
            raise ModuleRegistryError(f"command {self.name!r}: {why}")

        module = self.module
        named = (
            self.effect is not None,
            self.move is not None,
            self.owner_repeats,
            self.carried,
        )
        if sum(named) != 1:
            refuse("declare exactly one of an effect, a move, owner_repeats or carried")
        if self.owner_repeats and self.name not in (
            command for command, _, _ in module.repeat_rules
        ):
            refuse("owner_repeats needs the database rule in the module's repeat_rules")
        if not self.name.startswith(f"{module.code}."):
            refuse(f"the name starts with {module.code!r} and a dot")
        if self.name not in module.commands:
            refuse("the module's manifest does not list it")
        if self.action not in module.audit_actions:
            refuse(f"the manifest declares no audit action {self.action!r}")
        written = {
            item.table for item in module.money_tables if item.status != "reference"
        } - set(module.platform_tables)
        money = {item.table for item in module.money_tables}
        for model in self.writes:
            table = model.__tablename__  # type: ignore[attr-defined]
            # A record with steps that holds no money runs its actions here too.
            stepped = (
                table not in money and table in module.tables and _has_steps(model)
            )
            if table not in written and not stepped:
                refuse(f"writes {table!r}, which is not a money table it may write")
            # A record with steps is ordered by its definition when unlisted.
            if table not in module.lock_order and not stepped:
                refuse(f"writes {table!r}, which has no place in lock_order")
        if self.record not in self.writes:
            refuse("the record it answers about is one it writes")
        if set(self.opens) - set(self.writes):
            refuse("it opens only what it writes")
        if self.booking is not None and self.booking.reverses and self.move is None:
            refuse("a reversal moves the record it reverses")
        if self.no_root is not None:
            if self.root is not None:
                refuse("no_root is for a command without a root")
            if not self.no_root.reason.strip():
                refuse("a command without a root says why it may read")
            if self.no_root.keys is None and not self.no_root.rows:
                refuse("a command without a root says what it locks instead")
        if self.consequence is not None and self.root is None:
            refuse("a command that may follow another names its root")
        if self.grounds:
            if self.move is None or self.ground_content is None:
                refuse("a command with a ground moves a record and says its content")
            if any(name.count(".") != 1 for name in self.grounds):
                refuse("a ground is <module>.<name>")
            if self.ground_refused not in ("", "rejected", "sent_back"):
                refuse("a refusal is 'rejected' or 'sent_back'")
            _GROUNDED[self.name] = self.grounds
        elif self.ground_content or self.ground_for or self.ground_refused:
            refuse("what is said about a ground needs a ground")
        if self.loads and self.record.__tablename__ in money:  # type: ignore[attr-defined]
            refuse("a locked money row loads no relation")
        if self.on_report and not self.person_only:
            refuse("on_report is for a command only a person asks")
        if self.booking is not None and self.booking.of is not None:
            refuse("the first booking is about the record it answers about")
        if any(extra.of is None for extra in self.more_bookings):
            refuse("a further booking names its documents")
        if self.root is not None:
            table: Any = self.root.__table__  # type: ignore[attr-defined]
            if table.name in module.tables:
                if module.lock_order[:1] != (table.name,):
                    refuse("its root comes first in lock_order")
            elif _schema_rank(table.schema) is None:
                refuse("its root belongs to a module with no lock rank")
        refuse_silent_rule(self.name, self.rule)
        # last: the reading takes the declaration as sound
        for why in command_reading.judge(self)[0]:
            refuse(why)

    def bookings(self) -> tuple[Booking, ...]:
        first = () if self.booking is None else (self.booking,)
        return (*first, *self.more_bookings)


def root_problems(commands: Iterable[Command]) -> list[str]:
    """For a module's test, given all its commands: whoever writes a table that
    a rooted command writes names the same root."""
    known = tuple(commands)
    roots: dict[Any, set[type]] = {}
    for command in known:
        if command.root is not None:
            for model in command.writes:
                roots.setdefault(model, set()).add(command.root)
    return sorted(
        f"{command.name} writes {model.__name__} without its one root"
        for command in known
        for model in command.writes
        if model in roots and roots[model] != {command.root}
    )


def _schema_rank(schema: str | None) -> int | None:
    for owner in MIGRATION_OWNER_LEDGER:
        if owner.db_schema == schema and schema is not None:
            return owner.lock_rank
    return None


def _has_steps(model: Any) -> bool:
    kind = kind_of(model.__table__)
    return kind is not None and bool(kind.lifecycle.actions)


# ── The road's steps ─────────────────────────────────────────────────────────


def _permitted(ctx: ListContext, command: Command, actor_type: str) -> bool:
    """The session's own right, decided as a route decides it. What the caller
    put in ``ctx.permissions`` is not read."""
    catalogue = active_permissions()
    catalogue.require(command.permission)
    if actor_type == "system":
        # Only a runner's job, asking as itself.
        job = running_job()
        return (
            job is not None
            and job == ctx.actor_id
            and command.permission in catalogue.job_rights(job)
        )
    person: Any = signed_in_person(ctx.db)
    if actor_type == "service":
        # A set's actor: the rights derived for it, and only as the run made
        # the session. It is no party, so nothing is looked up.
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        return (
            isinstance(person, SignedInPerson)
            and (person.session_ref or "").startswith(SERVICE_REF)
            and _number(str(person.id)) == _number(ctx.actor_id)
            and tenant is not None
            and authorize_party(
                ctx.db, tenant=tenant, party=person, code=command.permission
            )
        )
    if actor_type != "user":
        return False
    if person is None or _number(str(person.id)) != _number(ctx.actor_id):
        try:
            person = ctx.db.get(Party, UUID(ctx.actor_id))
        except ValueError:
            return False
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    if person is None or tenant is None:
        return False
    return authorize_party(ctx.db, tenant=tenant, party=person, code=command.permission)


def _follows(command: Command, actor_type: str) -> Because | None:
    """The command this one follows from, when its module says so."""
    found = _because.get()
    if found is None or command.consequence is None:
        return None
    if actor_type not in ("user", "system") or command.name not in found[1]:
        return None
    return found[0]


def _signed_in(ctx: ListContext, key: Key) -> str:
    """The kind of actor on the session, who must be the one asking. A job key
    is for a named job (`audit_record.job_actor`), never for a signed-in person."""
    signed = _actor(ctx.db)
    if signed is None:
        raise ForbiddenError("Nobody is signed in and no job is named.")
    if key.kind == "job" and signed.actor_type != "system":
        raise ForbiddenError("Only background work sends a job key.")
    if signed.actor_id != _number(ctx.actor_id):
        raise ForbiddenError("You can only ask as yourself.")
    return signed.actor_type


def _rank(module: ModuleManifest) -> int:
    for owner in MIGRATION_OWNER_LEDGER:
        if owner.owner == module.code and owner.lock_rank is not None:
            return owner.lock_rank
    raise RuntimeError(f"module {module.code!r} has no lock rank")


def _linked(table: Any, column: str) -> str:
    """The kind a parent column points to."""
    said = table.columns[column].info.get("dotmac_field")
    return "" if said is None else said.link


def _anchor(order: Sequence[str], table: Any) -> tuple[int, int] | None:
    """Where ``table`` stands in the lock order: its own place, or right after
    the document it is a line of."""
    if table.name in order:
        return order.index(table.name), 0
    kind = kind_of(table)
    if kind is None:
        return None
    codes = [_linked(table, column) for column in kind.parents]
    if kind.extends is not None:
        codes.append(kind.extends.kind)
    for code in codes:
        parent = kind_named(code) if code else None
        if parent is None or parent[1] is table:
            continue
        if (found := _anchor(order, parent[1])) is not None:
            return found[0], found[1] + 1
    return None


#: Modules with no ledger rank lock after every ranked one.
_UNRANKED = 1_000_000


def _depth(table: Any, seen: tuple[Any, ...] = ()) -> int:
    """How far a record stands from what it links to: what is linked to, and a
    parent with it, is locked first. The same for every command."""
    deepest = 0
    for column in table.columns:
        said = column.info.get("dotmac_field")
        if said is None:
            continue
        code = said.link or (said.outside.kind if said.outside else "")
        target = kind_named(code) if code else None
        if target is None or target[1] is table or target[1] in seen:
            continue
        deepest = max(deepest, 1 + _depth(target[1], (*seen, table)))
    return deepest


def _place(module: ModuleManifest, model: Any) -> tuple[int, int, int, str]:
    """Where a model's rows come: the module's own ``lock_order`` where it lists
    the table (or the document it is a line of), otherwise the definition."""
    table = model.__table__
    money = {item.table for item in module.money_tables}
    try:
        rank = _rank(module)
    except RuntimeError:
        if table.name in money:
            raise
        rank = _UNRANKED
    found = _anchor(module.lock_order, table)
    if found is None:
        if table.name in money or kind_of(table) is None:
            raise RuntimeError(f"{model.__name__} has no place in lock_order")
        found = len(module.lock_order) + _depth(table), 0
    return rank, *found, table.fullname


def _where(command: Command, model: Any) -> tuple[int, int, int, str]:
    """A root stands at the head of its owner's place, whoever names it."""
    if model is not command.root:
        return _place(command.module, model)
    table = model.__table__
    if table.name in command.module.tables:
        return _rank(command.module), -1, 0, table.fullname
    rank = _schema_rank(table.schema)
    assert rank is not None
    return rank, -1, 0, table.fullname


def _order(command: Command, targets: Mapping[type, Any]) -> list[type]:
    """One order for every command: module rank, then the module's table order,
    a document before its lines. A command's root is first of what it takes."""
    order = sorted(targets, key=lambda model: _where(command, model))
    if command.root is not None:
        if order[:1] != [command.root] or len(targets[command.root]) != 1:
            raise RuntimeError(f"{command.name}: lock its one root, first")
    return order


def _lines(command: Command, model: Any) -> list[tuple[Any, str]]:
    """This module's models that are part of ``model``'s record, each with the
    attribute that names the record."""
    record = kind_of(model.__table__)
    if record is None:
        return []
    mappers = {mapper.local_table: mapper for mapper in model.registry.mappers}
    found: list[tuple[Any, str]] = []
    for _, table, column in children_of(record.code):
        mapper = mappers.get(table)
        if mapper is None or table.name not in command.module.tables:
            continue
        if mapper.class_ is model:
            continue
        key = mapper.get_property_by_column(table.columns[column]).key
        found.append((mapper.class_, key))
    return found


def _forget(db: Session) -> None:
    """Nothing read before the lock is used after it."""
    db.flush()
    db.expire_all()


def _hold(query: Select[Any], loads: bool = False) -> Select[Any]:
    """The full lock: it also keeps new child rows out. No relation loads from
    a locked row, unless it ``loads`` (never a money row)."""
    held = query.with_for_update().execution_options(populate_existing=True)
    return held if loads else held.options(raiseload("*"))


def _took(db: Session, model: type) -> None:
    """One table's rows are locked."""


def _locked(db: Session) -> None:
    """Every lock is held; nothing is judged yet."""


def _wrote(db: Session, step: str) -> None:
    """``step`` is saved to the database and not committed."""


def _mine(model: Any, tenant_id: UUID) -> ColumnElement[bool]:
    """Every read of the road names the tenant, whatever row security does."""
    return model.tenant_id == tenant_id


def _judge_state(move: Move, record: Any) -> bool:
    """True when the record is there already; refused from any other state than
    the ones this move leaves."""
    state = getattr(record, move.column)
    if move.end is not None and state == move.end and move.end not in move.from_states:
        return True
    if state not in move.from_states:
        raise ConflictError(
            move.refusals.get(state, f"This is {state}."), code="wrong_state"
        )
    return False


def _differs(effect: Effect, row: Any, value: Any) -> bool:
    return any(getattr(row, k) != v for k, v in effect.content(value).items())


def _state_now(ctx: ListContext, command: Command, record_id: UUID) -> str | None:
    named = command.effect or command.move
    if named is None:
        return None
    model: Any = command.record
    return ctx.db.scalar(
        select(getattr(model, named.column)).where(
            _mine(model, ctx.tenant_id), model.id == record_id
        )
    )


def _plain(value: Any) -> Any:
    """4 and 4.00 are one number, so one request. Exact: nothing is rounded."""
    if isinstance(value, Decimal) and value.is_finite():
        if not value:
            return "0"
        said = format(value, "f")
        return said.rstrip("0").rstrip(".") if "." in said else said
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def _fingerprint(command: Command, value: Any, ctx: ListContext) -> str:
    """The request and the person, never the time of asking. A field its class
    names in ``at_default_left_out`` isn't said while at its default: a field
    added later leaves older keys answering the same, also in what it holds: an
    entry, each of its lines."""
    return fingerprint_of({"input": _plain(_said(value)), "actor": ctx.actor_id})


def _said(value: object) -> object:
    """`asdict`, without what a class leaves out while at its default."""
    if is_dataclass(value) and not isinstance(value, type):
        later = getattr(value, "at_default_left_out", ())
        given = {each.name: getattr(value, each.name) for each in fields(value)}
        return {
            each.name: _said(given[each.name])
            for each in fields(value)
            if not (each.name in later and given[each.name] == each.default)
        }
    if isinstance(value, Mapping):
        return {key: _said(one) for key, one in value.items()}
    if isinstance(value, list | tuple):
        return [_said(one) for one in value]
    return value


def _seconds(ctx: ListContext, spec: SettingSpec[int]) -> int:
    return int(resolve(ctx.db, spec, tenant_id=ctx.tenant_id))


@contextmanager
def _limited(ctx: ListContext) -> Iterator[None]:
    """The command's limits, for this transaction. After an error the savepoint
    or the transaction that is rolled back puts them back."""
    db = ctx.db
    if db.get_bind().dialect.name != "postgresql":
        yield
        return
    put = text("SELECT set_config(:name, :value, true)")
    before: dict[str, str] = {}
    for name, spec in _LIMITS:
        wanted = _seconds(ctx, spec) * 1000
        # Milliseconds for all three; 0 is no limit.
        now = int(
            db.scalar(
                text("SELECT setting FROM pg_settings WHERE name = :name"),
                {"name": name},
            )
        )
        if now and now <= wanted:
            continue
        db.execute(put, {"name": name, "value": str(wanted)})
        before[name] = str(now)
    yield
    for name, value in before.items():
        if name != "idle_in_transaction_session_timeout":
            db.execute(put, {"name": name, "value": value})


# ── The road ─────────────────────────────────────────────────────────────────


def _targets(
    db: Session, ctx: ListContext, command: Command, value: Any
) -> dict[type, list[UUID]]:
    named = command.find(db, ctx.tenant_id, value)
    found = {model: set(ids) for model, ids in named.items() if ids}
    # A root covers its rows, and many of them the app may not lock.
    waiting: list[Any] = (
        []
        if command.root is not None
        else [model for model in command.writes if model in found]
    )
    while waiting:
        model = waiting.pop(0)
        for line, attribute in _lines(command, model):
            under = set(
                db.scalars(
                    select(line.id).where(
                        _mine(line, ctx.tenant_id),
                        getattr(line, attribute).in_(found[model]),
                    )
                )
            )
            if under - found.get(line, set()):
                found.setdefault(line, set()).update(under)
                waiting.append(line)
    return {model: sorted(ids) for model, ids in found.items()}


def _take(
    ctx: ListContext, model: Any, ids: Sequence[UUID], loads: bool = False
) -> Sequence[Any]:
    query: Any = (
        select(model)
        .where(_mine(model, ctx.tenant_id), model.id.in_(ids))
        .order_by(model.id)
    )
    return ctx.db.scalars(_hold(query, loads)).all()


def _holding(db: Session) -> set[tuple[type, UUID]] | None:
    """The rows the road already holds in this transaction, if any."""
    found = db.info.get(_HELD)
    if found is None or found[0] is not db.get_transaction():
        return None
    return found[1]


def _remember(db: Session, rows: Iterable[tuple[type, UUID]]) -> None:
    taken = set(rows)
    if taken:
        db.info[_HELD] = (db.get_transaction(), taken | (_holding(db) or set()))


def _in_order(
    db: Session, targets: Mapping[type, Iterable[UUID]], *, named: bool = False
) -> None:
    """Locks taken late, in another order than the earlier ones, can deadlock."""
    held = _holding(db)
    if held is None or {(m, i) for m, ids in targets.items() for i in ids} <= held:
        return
    if named:  # locked beforehand (``first``), and there is more now
        raise ConflictError(
            "The records changed. Try again.",
            code="record_changed",
        )
    if _together.get():
        raise ConflictError(
            "The records changed while this was asked. Try again.",
            code="record_changed",
        )
    raise LockOrderError(
        "this save already holds locks; give its commands together to run_together"
    )


def _may_load(command: Command, model: Any) -> bool:
    """Judged row by row: money a command of another kind locks stays strict."""
    money = {t.table.rpartition(".")[2] for t in command.module.money_tables}
    money |= {name for _, name in command_guard._money}
    return command.loads and model.__tablename__ not in money


def _take_keys(ctx: ListContext, asked: Iterable[tuple[Command, Any]]) -> None:
    """The names commands under no root lock (`NoRoot.keys`), in one order."""
    names: set[str] = set()
    for command, value in asked:
        if command.no_root is None or command.no_root.keys is None:
            continue
        # read once: an iterator used up by its own check would lock nothing
        said = tuple(command.no_root.keys(value))
        if not said or not all(name.strip() for name in said):
            raise RuntimeError(f"{command.name}: it named no lock")
        names.update(said)
    if ctx.db.get_bind().dialect.name != "postgresql":
        return
    # a name taken after rows are held is out of the one order: it is tried and
    # never waited for, so no two saves can wait for each other
    late = _holding(ctx.db) is not None
    for name in sorted(names):
        said = {"k": f"dotmac.command:{ctx.tenant_id}:{name}"}
        if not late:
            ctx.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), said
            )
        elif not ctx.db.execute(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:k, 0))"), said
        ).scalar_one():
            raise ConflictError(
                "The records are being changed. Try again.", code="record_changed"
            )


def _lock(ctx: ListContext, command: Command, value: Any) -> Locked:
    db = ctx.db
    _forget(db)
    _take_keys(ctx, [(command, value)])
    targets = _targets(db, ctx, command, value)
    if (
        command.no_root is not None
        and command.no_root.rows
        and not any(targets.values())
    ):
        raise RuntimeError(f"{command.name}: it found no row to lock")
    _in_order(db, targets, named=command.name in _named.get())
    rows: dict[type, Sequence[Any]] = {}
    for model in _order(command, targets):
        rows[model] = _take(ctx, model, targets[model], _may_load(command, model))
        command_guard._hold(rows[model])
        _took(db, model)
    if _changed(targets, _targets(db, ctx, command, value), rows):
        raise ConflictError(
            "The records changed while this was asked. Try again.",
            code="record_changed",
        )
    _locked(db)
    if command.root is None and command.no_root is None:
        return Locked(rows, ctx.actor_id, ctx.tenant_id)
    _drop_unlocked(db, rows.values())
    return Locked(rows, ctx.actor_id, ctx.tenant_id, db)


def _lock_first(
    ctx: ListContext,
    command: Command,
    value: Any,
    first: Sequence[tuple[Command, Any]],
) -> list[tuple[type, Any]]:
    """The rows of this command and of those its ``then`` will run, locked
    together in the one order; a root keeps its place. Locks and nothing else:
    each still asks its own right, status and refusals when it runs."""
    db = ctx.db
    _forget(db)
    _take_keys(ctx, ((command, value), *first))
    wanted: dict[type, set[UUID]] = {}
    place: dict[type, tuple[int, int, int, str]] = {}
    for one, said in ((command, value), *first):
        for model, ids in _targets(db, ctx, one, said).items():
            spot = _where(one, model)
            place[model] = min(spot, place.get(model, spot))
            wanted.setdefault(model, set()).update(ids)
    _in_order(db, wanted)
    taken: list[tuple[type, Any]] = []
    for model in sorted(wanted, key=place.__getitem__):
        rows = _take(ctx, model, sorted(wanted[model]))
        taken.extend((model, row) for row in rows)
        _took(db, model)
    return taken


def _drop_unlocked(db: Session, locked: Iterable[Sequence[Any]]) -> None:
    """What was loaded while finding is read again after the root's lock."""
    held = {id(row) for rows in locked for row in rows}
    for row in list(db.identity_map.values()):
        if id(row) not in held:
            db.expire(row)


def _live_row(ctx: ListContext, command: Command, value: Any) -> Any | None:
    effect, model = command.effect, command.record
    assert effect is not None
    query: Any = select(model).where(
        _mine(model, ctx.tenant_id),
        getattr(model, effect.column).in_(effect.live),
        *(getattr(model, k) == v for k, v in effect.identity(value).items()),
    )
    return ctx.db.scalars(query.execution_options(populate_existing=True)).first()


def _result(command: Command, row: Any, outcome: str) -> dict[str, object]:
    by, at = command.stamp(row)
    return {
        "record": str(row.id),
        "by": by,
        "at": at.isoformat() if at else None,
        "outcome": outcome,
    }


def _before(ctx: ListContext, command: Command, value: Any) -> Any | None:
    """The effect as it stands, asked before doing it."""
    return _live_row(ctx, command, value)


def _changed(
    before: Mapping[type, Sequence[UUID]],
    after: Mapping[type, Sequence[UUID]],
    rows: Mapping[type, Sequence[Any]],
) -> bool:
    """Whether what had to be locked is no longer what was looked up."""
    return after != before or any(len(rows[m]) != len(ids) for m, ids in before.items())


def _same_effect(command: Command, row: Any, value: Any) -> dict[str, object]:
    """The effect is there: the same one is done already, another is refused."""
    assert command.effect is not None
    if _differs(command.effect, row, value):
        raise ConflictError(
            "This was already done with other content.", code="effect_differs"
        )
    return _result(command, row, ALREADY_DONE)


def _release(db: Session, rows: Iterable[object]) -> None:
    """Saved; the caller's own reading of these rows is as it was before."""
    for row in rows:
        if row in db:
            db.expire(row)


def _answered_already(
    ctx: ListContext, command: Command, refusal: Exception, once: dict[str, Any]
) -> IdempotentOutcome:
    """A refusal is not the answer to a key that already has one: the same
    request may have been done while this one waited for the locks."""

    def nothing(_db: Session) -> Mapping[str, object]:
        raise refusal

    return execute_once(
        ctx.db,
        tenant_id=ctx.tenant_id,
        scope=command.name,
        operation=nothing,
        **once,
    )


@contextmanager
def _busy() -> Iterator[None]:
    """A record another one holds too long, or two saves that wait for each
    other (the database ends one), is an answer, not a fault. Put around the
    savepoint, so it is rolled back before the person is told."""
    try:
        yield
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) not in ("55P03", "40P01"):
            raise
        raise ConflictError(
            "Someone else is changing this. Try again.", code="busy"
        ) from exc


def _by_hand(command: Command, actor_type: str, key: Key, value: Any) -> None:
    """Who may ask at all, and with what said."""
    if any(booking.reverses for booking in command.bookings()):
        if getattr(value, "day", None) is None:
            raise BadRequestError("Say which day.")
    reported = command.on_report and key.kind == "message"
    # a job may act for a person, and is still not that person at the screen
    by_job = actor_type != "user" or running_job() is not None
    if command.person_only and by_job and not reported:
        raise ForbiddenError("Only a person does this.")
    # a job acting for a person is still that person's press
    if command.job_only and (running_job() is None or actor_type == "user"):
        raise ForbiddenError("Only the system records this.")
    if command.needs_reason and not str(getattr(value, "reason", "")).strip():
        raise BadRequestError("Say why.")


def _document(
    ctx: ListContext, command: Command, booking: Booking, record_id: UUID
) -> dict[str, Any]:
    return {
        "tenant_id": ctx.tenant_id,
        "owner": command.module.code,
        "kind": booking.kind,
        "document_id": record_id,
    }


def _standing(ctx: ListContext, command: Command, record_id: UUID) -> str | None:
    """The entry that stands in the books for this record."""
    assert command.booking is not None
    return ledger_port.bound_ledger().booked(
        ctx.db, **_document(ctx, command, command.booking, record_id)
    )


def _reverses_entry_alone(ctx: ListContext, command: Command, record: Any) -> bool:
    """A record no longer in a posted state whose entry still stands: the books
    are judged, so there is always a road to correct them."""
    move, booking = command.move, command.booking
    return (
        move is not None
        and booking is not None
        and booking.reverses
        and getattr(record, move.column) not in move.from_states
        and _standing(ctx, command, record.id) is not None
    )


def _book(
    ctx: ListContext,
    command: Command,
    booking: Booking,
    value: Any,
    locked: Locked,
    record: Any,
) -> str | None:
    """One document's booking, last, in the caller's save."""
    ledger, db = ledger_port.bound_ledger(), ctx.db
    db.flush()
    document = _document(ctx, command, booking, record.id)
    if booking.reverses:
        with command_guard._outside():
            return ledger.reverse(
                db,
                **document,
                day=value.day,
                reason=value.reason,
                actor_id=ctx.actor_id,
            )
    assert booking.entry is not None
    entry = booking.entry(locked, value, record)
    if entry is None:
        return None

    def book() -> str | None:
        with command_guard._outside():
            found = ledger.book(db, **document, entry=entry, actor_id=ctx.actor_id)
            db.flush()
            return found

    def booked() -> str | None:
        found = book()
        observe(ledger, db, document, entry)
        return found

    if not booking.may_wait:
        return booked()
    try:
        with conflict_savepoint(db):
            return booked()
    except LedgerRefusal as refusal:
        with command_guard._outside():
            ledger.not_booked(
                db,
                **document,
                entry=entry,
                reason=str(refusal),
                actor_id=ctx.actor_id,
            )
            db.flush()
        return None


def _check_ground(
    ctx: ListContext,
    command: Command,
    value: Any,
    key: Key,
    actor_type: str,
    ground: Ground,
    locked: Locked,
) -> None:
    found = contributions.command_ground(ground.name)
    assert found is not None and command.move is not None  # asked before
    assert command.ground_content is not None
    act_key = f"{command.name}:{key.kind}:{key.value}"
    if len(act_key) > 200:
        act_key = f"{command.name}:{hash_token(act_key)}"[:200]
    with command_guard._outside():
        found.check(
            ctx.db,
            tenant_id=ctx.tenant_id,
            run_id=ground.run_id,
            command=command.ground_for or command.name,
            subject_id=str(command.move.record_id(value)),
            content_digest=command.ground_content(locked, value),
            refused=command.ground_refused,
            acted_by=UUID(ctx.actor_id) if actor_type == "user" else None,
            act_key=act_key,
        )
        ctx.db.flush()


def _on_ground(
    ctx: ListContext, command: Command, ground: Ground, actor_type: str
) -> None:
    """The right is not asked; who asks must still be signed in or a named job."""
    if (
        ground.name not in command.grounds
        or contributions.command_ground(ground.name) is None
    ):
        raise ForbiddenError("You do not have the right to do this.")
    job = running_job()
    if actor_type != "user" and (job is None or job != ctx.actor_id):
        raise ForbiddenError("You do not have the right to do this.")


def why_not(ctx: ListContext, command: Command, value: Any) -> str | None:
    """Why the person on the session cannot do this now, or None. Reads without
    locks, for a screen; `run_command` judges again."""
    signed = _actor(ctx.db)
    if signed is None or not _permitted(ctx, command, signed.actor_type):
        return "You do not have the right to do this."
    if command.person_only and (
        signed.actor_type != "user" or running_job() is not None
    ):
        return "Only a person does this."
    if command.job_only and (running_job() is None or signed.actor_type == "user"):
        return "Only the system records this."
    model: Any
    rows = {
        model: ctx.db.scalars(
            select(model).where(_mine(model, ctx.tenant_id), model.id.in_(ids))
        ).all()
        for model, ids in _targets(ctx.db, ctx, command, value).items()
    }
    reads = command.root is not None or command.no_root is not None
    locked = Locked(rows, ctx.actor_id, ctx.tenant_id, ctx.db if reads else None)
    if command.move is not None:
        wanted = command.move.record_id(value)
        record = next((r for r in locked.all(command.record) if r.id == wanted), None)
        if record is None:
            return "The record is not there."
        if _reverses_entry_alone(ctx, command, record):
            return None
        try:
            if _judge_state(command.move, record):
                return f"This is already {command.move.end}."
        except ConflictError as refusal:
            return str(refusal)
    if command.blocked is not None:
        found = command.blocked(locked, value)
        if found is not None:
            return str(found)
    if command.move is not None and (lacked := _still(ctx, command, record)):
        return lacked
    return None


#: Read by somebody who is not staff and can fill nothing of what is missing.
HELD_BY_COMPANY = (
    "This cannot be done yet: something is still missing on our side. "
    "It is on our list."
)


def _still(ctx: ListContext, command: Command, record: Any) -> str:
    """Said before the press. What the step's own form fills isn't listed."""
    action = _asking(command)
    if action is None or action.reverses:
        return ""
    boxes = {*action.own_sets, *(name for name, _ in action.ask)}
    found = missing(ctx, command.record, record, action.code, shown=True)
    found += missing_elsewhere(ctx, command.record, record, command.name, shown=True)
    lacked = [one for one in found if one.record or not boxes & set(one.names)]
    if action.takes_access:
        lacked = [one for one in lacked if one.source != "company"]
    if not lacked:
        return ""
    if ctx.audience != STAFF:  # the names of staff's fields are not theirs
        # the company's own need never holds them up: the step goes on
        stopping = any(one.source != "company" for one in lacked)
        return HELD_BY_COMPANY if stopping else ""
    said = f"Still missing for {action.label}: " + ", ".join(
        (f"{one.record}: " if one.record else "") + " or ".join(one.labels)
        for one in lacked
    )
    who = sorted({one.who_can for one in lacked if one.who_can})
    return said + (f". Ask {', '.join(who)}." if who else "")


def named_by_a_need(kind_code: str, code: str, pressed: str) -> bool:
    """Whether a module's need names the action ``code``, here or from a linked
    record. A company's never: its own setting must not make a fault of the
    code out of a step another one presses, and it can name only marked
    steps."""
    return any(
        (declared.code == kind_code and code in need.at) or pressed in need.at
        for declared, _ in list(kinds_by_table().values())
        for need in declared.must
        if not need.checked_in_code
    )


def _asking(command: Command) -> Any:
    """The declared action a command carries out; ``None`` where it is none."""
    declared = getattr(command.record, "__kind__", None)
    if declared is None:
        return None
    code = command.name.rpartition(".")[2]
    found = next((a for a in declared.record_actions if a.code == code), None)
    # a step moves its record; an outsider's action on a record without steps
    # doesn't
    if command.move is None and found not in declared.acts:
        return None
    return found


def _needs(
    ctx: ListContext,
    command: Command,
    record: Any,
    value: Any,
    key: Key,
    actor_type: str,
    pressed: bool,
    visitor: bool = False,
) -> list[str]:
    """What the definitions need before this step: a refusal, or the labels of
    what it goes on without: an ``even_off`` step pressed by code, and for
    somebody who is not staff whatever only the company's own needs ask.

    ``pressed``: it is the step that was pressed, or one asked together with it.
    A reversal and a step that was only reported are never held up; what they
    lack stays on the record."""
    action = _asking(command)
    if (
        action is None
        or action.reverses
        or any(booking.reverses for booking in command.bookings())
        or (command.on_report and key.kind == "message")
    ):
        return []
    given = getattr(value, "values", None) or {}
    found = missing(ctx, command.record, record, action.code, given)
    found += missing_elsewhere(ctx, command.record, record, command.name)
    if not found:
        return []
    # an automation rule is asked like a person: it ends "failed: ..."
    by_code = key.kind != "form" or (
        actor_type != "user" and not command_guard.under_a_rule()
    )
    said = [
        (f"{one.record}: " if one.record else "") + " or ".join(one.labels)
        for one in found
    ]
    if action.even_off and (by_code or not pressed):
        return said
    stopping = found
    if action.takes_access:  # nobody's own setting keeps access open
        stopping = [one for one in found if one.source != "company"]
        if not stopping:
            return said
    outsider = visitor or ctx.audience != STAFF
    if visitor or (outsider and not by_code):
        # a gap on our side never holds them up: the company is told instead
        stopping = [one for one in stopping if one.source != "company"]
        if not stopping:
            return said
    # kept by whoever asked for notes (the portal): staff see it on their list
    note(command.record.__kind__.code, record.id, action.code)  # type: ignore[attr-defined]
    if outsider:
        boxes = {*action.own_sets, *(name for name, _ in action.ask)}
        theirs = [one for one in stopping if not one.record and boxes & set(one.names)]
        if not theirs:
            raise ConflictError(HELD_BY_COMPANY, code="blocked")
        raise Incomplete(theirs)
    raise Incomplete(stopping)


def _perform(
    ctx: ListContext,
    command: Command,
    value: Any,
    key: Key,
    actor_type: str,
    made: list[tuple[type, UUID]],
    ground: Ground | None = None,
    first: Sequence[tuple[Command, Any]] = (),
    early: list[Any] | None = None,
    because: Because | None = None,
    pressed: bool = True,
) -> dict[str, object]:
    db = ctx.db
    if ground is not None:  # the proof first, then the record: a vote's order
        proof = contributions.command_ground(ground.name)
        assert proof is not None  # asked before
        with command_guard._outside():
            proof.hold(db, ctx.tenant_id, ground.run_id)
    if first:
        for model, row in _lock_first(ctx, command, value, first):
            made.append((model, row.id))
            if early is not None:
                early.append(row)
    locked = _lock(ctx, command, value)
    if ground is not None:  # before any answer: nothing is told without it
        _check_ground(ctx, command, value, key, actor_type, ground, locked)
    # before any answer: nothing is told to whoever may not do this
    if because is not None:
        assert command.consequence is not None  # asked before
        if not command.consequence(locked, value, because):
            raise ForbiddenError("You do not have the right to do this.")
    if command.effect is not None:
        existing = _before(ctx, command, value)
        if existing is not None:
            return _same_effect(command, existing, value)
    record, entry_alone = None, False
    if command.move is not None:
        wanted = command.move.record_id(value)
        record = next(r for r in locked.all(command.record) if r.id == wanted)
        entry_alone = _reverses_entry_alone(ctx, command, record)
        if not entry_alone and _judge_state(command.move, record):
            if command.booking is None or not command.booking.reverses:
                return _result(command, record, ALREADY_DONE)
            if _standing(ctx, command, record.id) is None:
                return _result(command, record, ALREADY_DONE)
            entry_alone = True
    lacked: list[str] = []
    if not entry_alone:
        if record is not None:
            # somebody's press on their own one-time link: not staff, and no code
            visitor = ground is not None and ground.name == "access_link.visit"
            lacked = _needs(
                ctx, command, record, value, key, actor_type, pressed, visitor
            )
        if command.blocked is not None:
            refusal = command.blocked(locked, value)
            if refusal is not None:
                raise refusal
        before = None
        if command.move is not None:
            before = getattr(record, command.move.column)
        added = command.rule(locked, value, ctx.now)
        db.add_all(added)
        db.flush()
        _wrote(db, "rule")
        # A row made here is held by this save, so a later command may move it.
        made.extend((type(row), row.id) for row in added if hasattr(row, "id"))
        if record is None:
            record = next(r for r in added if isinstance(r, command.record))
        elif command.move is not None:
            end = before if command.move.end is None else command.move.end
            if getattr(record, command.move.column) != end:
                raise RuntimeError(f"{command.name}: the rule did not leave {end!r}")
    reference = None
    if command.booking is not None:
        reference = _book(ctx, command, command.booking, value, locked, record)
    further: list[str] = []
    for booking in command.more_bookings:
        if entry_alone and not booking.reverses:
            continue
        assert booking.of is not None
        for document in booking.of(locked, value, record):
            found = _book(ctx, command, booking, value, locked, document)
            further.append(f"{booking.kind}:{document.id}={found or 'not booked'}")
    _wrote(db, "booking")
    details: dict[str, object] = {"key": f"{key.kind}:{key.value}"}
    if ground is not None:
        details |= {"ground": ground.name, "run": str(ground.run_id)}
    if because is not None:
        details["because"] = f"{because.command}:{because.record_id}"
    if lacked:
        details["missing"] = lacked
    if reason := str(getattr(value, "reason", "")).strip():
        details["reason"] = reason
    if command.booking is not None:
        details["booking"] = reference or "not booked"
    if further:
        details["also_booked"] = further
    write_audit_event(
        db,
        tenant_id=ctx.tenant_id,
        actor_type=actor_type,
        actor_id=ctx.actor_id,
        action=command.action,
        # the full name, under which the record's page asks (`history_rights`)
        entity_type=record_type(command.record.__table__),  # type: ignore[attr-defined]
        entity_id=str(record.id),  # type: ignore[union-attr]
        details=details,
    )
    if (action := _asking(command)) is not None:  # no longer waiting on it
        forget_note(
            db,
            ctx.tenant_id,
            command.record.__kind__.code,  # type: ignore[attr-defined]
            record.id,  # type: ignore[union-attr]
            action.code,
            command.name,
        )
        if lacked:  # it went on: the company is told what is still missing
            went = (command.record.__kind__.code, record.id, WENT_ON + action.code)  # type: ignore[attr-defined,union-attr]
            save_notes(db, ctx.tenant_id, {went})
    db.flush()
    _wrote(db, "audit")
    return _result(command, record, DONE)


def _answer(
    ctx: ListContext, command: Command, result: Mapping[str, Any], outcome: str
) -> Answer:
    record_id = UUID(str(result["record"]))
    at = result.get("at")
    return Answer(
        outcome,
        record_id,
        result.get("by"),
        datetime.fromisoformat(at) if at else None,
        _state_now(ctx, command, record_id),
        None
        if command.booking is None
        else _standing(ctx, command, record_id) is not None,
    )


def _clash(exc: IntegrityError, command: Command) -> bool:
    diag = getattr(exc.orig, "diag", None)
    return command.effect is not None and (
        getattr(diag, "constraint_name", None) == command.effect.constraint
    )


def run_command(
    ctx: ListContext,
    command: Command,
    value: Any,
    key: Key,
    *,
    ground: Ground | None = None,
    then: Callable[[], None] | None = None,
    first: Sequence[tuple[Command, Any]] = (),
) -> Answer:
    """Do ``command`` once. ``value`` is a dataclass; the caller's transaction
    saves.

    Raises `ForbiddenError`, `NotFoundError` or a `ConflictError` whose ``code``
    is ``effect_differs``, ``request_differs``, ``record_changed`` or
    ``wrong_state``, or the module's own refusal.

    With ``ground`` the command's right is not asked; the module that declares
    the ground checks it inside, after the locks.

    ``then()``: what is booked after the status, in the same command and save,
    only when it was done now; refused, the status is undone too. The record's
    own status is closed again there. Only a command that says ``then``.

    ``first``: ``(command, value)`` of what ``then`` will run. Their rows are
    locked with this command's, after a ground's proof, in the one order. No
    other lock is taken inside ``then``: a command named here whose rows changed
    meanwhile says to try again, one not named is a `LockOrderError`.
    """
    if command.carried:
        raise RuntimeError(f"{command.name}: its module's function carries it")
    if then is not None and not command.then:
        raise RuntimeError(f"{command.name}: it declares no then")
    if first and then is None:
        raise RuntimeError(f"{command.name}: first names what its then runs")
    actor_type = _signed_in(ctx, key)
    because: Because | None = None
    if ground is not None:
        _on_ground(ctx, command, ground, actor_type)
    elif not _permitted(ctx, command, actor_type):
        because = _follows(command, actor_type)
        if because is None:
            raise ForbiddenError("You do not have the right to do this.")
    _by_hand(command, actor_type, key, value)

    taken: list[tuple[type, UUID]] = []
    early: list[Any] = []

    def operation(_db: Session) -> Mapping[str, object]:
        tables = [model.__table__ for model in command.writes]  # type: ignore[attr-defined]
        opened = [model.__table__ for model in command.opens]  # type: ignore[attr-defined]
        with (
            _steps_by_action(tables, opened),
            command_guard._running_command(
                command.module,
                command.writes,
                command.opens,
                rooted=command.root is not None,
            ),
        ):
            with (
                _limited(ctx),
                command_guard._road_open(ctx.db, command.module, command.writes),
            ):
                result = _perform(
                    ctx,
                    command,
                    value,
                    key,
                    actor_type,
                    taken,
                    ground,
                    first,
                    early,
                    because,
                    pressed,
                )
            rows: list[Any] = command_guard._held_rows()
            taken.extend((type(row), row.id) for row in rows)
            _release(ctx.db, [*early, *rows])
        if then is not None and result["outcome"] == DONE:
            before = ctx.db.info.get(_HELD)
            _remember(ctx.db, taken)  # so a command in it is checked on order
            named = _named.set(frozenset(one.name for one, _ in first))
            # in it an unnamed command is a fault, also under `run_together`
            alone = _together.set(False)
            # no chains: what itself only followed opens nothing further
            opens = _because.set(
                None
                if because is not None
                else (
                    Because(
                        command.module.code,
                        command.name,
                        UUID(str(result["record"])),
                    ),
                    tuple(command.module.consequences.get(command.name, ())),
                )
            )
            try:
                with _limited(ctx), _then_open(command.module):
                    then()
                    ctx.db.flush()
            except BaseException:  # the savepoint gives the locks up again
                if before is None:
                    ctx.db.info.pop(_HELD, None)
                else:
                    ctx.db.info[_HELD] = before
                raise
            finally:
                _together.reset(alone)
                _because.reset(opens)
                _named.reset(named)
        return result

    asked = _fingerprint(command, value, ctx)
    if ground is not None:  # another proof is another request
        asked = hash_token(f"{asked}:{ground.name}:{ground.run_id}")
    if because is not None:  # the same, for another record's sake
        asked = hash_token(f"{asked}:{because.command}:{because.record_id}")
    once: dict[str, Any] = {
        "key": f"{key.kind}:{key.value}",
        "fingerprint": asked,
    }
    action = _asking(command)
    step = (
        getattr(getattr(command.record, "__kind__", None), "code", command.name),
        command.name.rpartition(".")[2],
        command.move.record_id(value) if command.move is not None else None,
    )
    marked = action is not None and bool(action.even_off or action.reverses)
    together = _asked.get()
    in_together = _asked.set(False)  # what runs below is not asked together
    try:
        try:
            with (
                pressing(
                    step,
                    marked=marked,
                    reported=command.on_report and key.kind == "message",
                    named=None
                    if action is None
                    else partial(named_by_a_need, step[0], step[1], command.name),
                ) as own,
                _busy(),
                ledger_port.command_running(),
            ):
                pressed = own or together
                outcome = execute_once(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    scope=command.name,
                    operation=operation,
                    **once,
                )
        except (DomainError, ValueError) as refusal:
            outcome = _answered_already(ctx, command, refusal, once)
    except IdempotencyConflict as exc:
        raise ConflictError(
            "This request was already used for something else.",
            code="request_differs",
        ) from exc
    except IntegrityError as exc:
        # Two requests with no record in common: the database refused the
        # second effect. Read the first and answer as if it had been seen.
        if not _clash(exc, command):
            raise
        existing = _live_row(ctx, command, value)
        if existing is None:
            raise
        result = dict(_same_effect(command, existing, value))
        return _answer(ctx, command, result, ALREADY_DONE)
    finally:
        _asked.reset(in_together)
    # Only now: a savepoint rolled back gives its locks up again.
    _remember(ctx.db, taken)
    result = dict(outcome.result)
    shown = REPEAT if outcome.replayed else str(result["outcome"])
    return _answer(ctx, command, result, shown)


class Call(NamedTuple):
    """One command of several for `run_together`."""

    command: Command
    value: Any
    key: Key
    then: Callable[[], None] | None = None


def lock_together(ctx: ListContext, calls: Sequence[tuple[Command, Any, Key]]) -> None:
    """Lock every row these commands name, in the one order, for a caller that
    then runs them one by one in this same save. A row somebody holds is an
    answer and not an endless wait."""
    with _busy(), conflict_savepoint(ctx.db), _limited(ctx):
        _lock_all(ctx, calls)


def _lock_all(
    ctx: ListContext, calls: Sequence[Call | tuple[Command, Any, Key]]
) -> None:
    """Every row every command names, in the one order, before any of them runs."""
    db = ctx.db
    _forget(db)
    _take_keys(ctx, [(command, value) for command, value, *_ in calls])
    wanted: dict[type, set[UUID]] = {}
    place: dict[type, tuple[int, int, int, str]] = {}
    for command, value, *_ in calls:
        for model, ids in _targets(db, ctx, command, value).items():
            place[model] = _place(command.module, model)
            wanted.setdefault(model, set()).update(ids)
    _in_order(db, wanted)
    for model in sorted(wanted, key=place.__getitem__):
        _take(ctx, model, sorted(wanted[model]))
        _took(db, model)
    _remember(db, ((m, i) for m, ids in wanted.items() for i in ids))
    _locked(db)


@contextmanager
def _all_named() -> Iterator[None]:
    token = _together.set(True)
    try:
        yield
    finally:
        _together.reset(token)


def run_together(
    ctx: ListContext, calls: Sequence[Call | tuple[Command, Any, Key]]
) -> list[Answer]:
    """Several commands in the caller's one save: all locks first, in one order,
    then each as `run_command` does it. All are saved or, on any error the caller
    lets through, none. A call with a ``then`` is a `Call`; its ``then`` runs
    directly after its own command, before the next."""
    said = [Call(*call) for call in calls]
    for call in said:
        actor_type = _signed_in(ctx, call.key)
        if not _permitted(ctx, call.command, actor_type):
            raise ForbiddenError("You do not have the right to do this.")
        _by_hand(call.command, actor_type, call.key, call.value)
    held = ctx.db.info.get(_HELD)
    try:
        with _busy(), conflict_savepoint(ctx.db), _all_named():
            with _limited(ctx):
                _lock_all(ctx, said)
            answers = []
            for c in said:
                token = _asked.set(True)
                try:
                    answers.append(
                        run_command(ctx, c.command, c.value, c.key, then=c.then)
                    )
                finally:
                    _asked.reset(token)
            return answers
    except BaseException:
        # The savepoint gave up what these took.
        if held is None:
            ctx.db.info.pop(_HELD, None)
        else:
            ctx.db.info[_HELD] = held
        raise


__all__ = [
    "ALREADY_DONE",
    "Answer",
    "Because",
    "Call",
    "Command",
    "DONE",
    "IDLE_SECONDS",
    "Effect",
    "Equality",
    "Ground",
    "grounded_commands",
    "Key",
    "LOCK_WAIT_SECONDS",
    "LockOrderError",
    "Locked",
    "Move",
    "NoRoot",
    "REPEAT",
    "STATEMENT_SECONDS",
    "root_problems",
    "run_command",
    "run_together",
    "why_not",
]

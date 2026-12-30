"""What an action would do, shown before it is done.

The preview is the command itself, run in a savepoint that is rolled back; what
it changed is read from the change lines the audit writes in the same save.
Confirming sends back the seal of what was shown: the command runs again, and if
its outcome is another one nothing is saved and the new outcome is shown.

A person sees only the records and fields they may read. The rest is a count:
per module, of messages, of other rows. All of it is in the seal, which is keyed
and takes the stored values, private ones included; only the time of the run
itself is left out. Without a matching seal nothing is saved.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import event

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_columns import audit_covers, holds_messages
from dotmac_kernel.audit_record import (
    CREATED_ACTION,
    DELETED_ACTION,
    RECORD_ACTIONS,
    _writes,
)
from dotmac_kernel.booking import ledger_writes
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.chosen import retired_said
from dotmac_kernel.commands import DONE, Answer, Key
from dotmac_kernel.dataset_query import QueryRefused, _ids_seen, record_shown
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import Kind, field_of, kind_of, kinds_by_table
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_of import dataset_for
from dotmac_kernel.lists import ListContext, RecordChanged, Worked, purpose_key
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.models import Base
from dotmac_kernel.preview_guard import nothing_leaves
from dotmac_kernel.record_actions import (
    carry_out,
    previewable,
    previewed_actions,
    tables_written,
)
from dotmac_kernel.record_numbers import giving_declared, is_number
from dotmac_kernel.record_secrets import SecretValue, open_secret_of
from dotmac_kernel.web_surfaces import STAFF

_NOT_READ = ("id", "version")
#: Its writes are the numbers themselves: judged by who asked for one.
_NUMBERING = "mod_numbering"
#: The kernel's own that says nothing about the outcome: the audit, and that the
#: request was seen.
_UNSAID = frozenset({"audit_events", "idempotency_records"})
_MESSAGES = frozenset({"outbox_events", "platform_outbox_events"})
log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Change:
    """One record this person may read, as the action would leave it."""

    kind: str
    #: ``new``, ``changed`` or ``removed``.
    how: str
    title: str
    #: ``(label, before, after)``; ``None`` where the value is not shown.
    fields: tuple[tuple[str, str | None, str | None], ...]


@dataclass(frozen=True, slots=True)
class Preview:
    changes: tuple[Change, ...]
    #: ``(module, how many)``: changes this person may not read.
    others: tuple[tuple[str, int], ...]
    seal: str
    #: Messages that would be sent, and other rows written beside the records.
    messages: int = 0
    other: int = 0
    #: Set where the action works its answer out instead of being tried.
    worked: Worked | None = None


class PreviewRefused(RecordChanged):
    """The command can't be shown: it writes what the seal can't know of, or
    spends a number no field says it takes. Nothing was saved."""

    def __init__(self, what: str) -> None:
        log.warning("no preview: %s", what)  # table names stay in the log
        super().__init__("This action can't be shown first.")
        self.what = what


class PreviewAsked(RecordChanged):
    """Nothing was saved: this is what would happen. Raised out of the run, so
    that everything it wrote is rolled back."""

    def __init__(self, preview: Preview, *, differs: bool) -> None:
        super().__init__("the action was shown, not done")
        self.preview = preview
        #: A seal was sent and the outcome is another one by now.
        self.differs = differs


_ASKED: ContextVar[str | None] = ContextVar("dotmac_preview_asked", default=None)


@contextmanager
def asking(seal: str | None) -> Iterator[None]:
    """``None``: run as ever. ``""``: show, don't do. A seal: do what was shown."""
    token = _ASKED.set(seal)
    try:
        yield
    finally:
        _ASKED.reset(token)


@contextmanager
def _watched(connection: Any) -> Iterator[tuple[list[str], dict[str, int]]]:
    """What the command writes that a preview can't vouch for, and the rows it
    writes to the kernel's own tables."""
    found: list[str] = []
    kernel: dict[str, int] = {}

    def watch(_c: Any, cursor: Any, statement: str, *_: Any) -> None:
        for _verb, schema, name in _writes(statement):
            if not schema.startswith("mod_"):
                if name not in _UNSAID:
                    rows = max(getattr(cursor, "rowcount", 1), 0)
                    kernel[name] = kernel.get(name, 0) + rows
            elif schema == _NUMBERING:
                if not giving_declared():
                    found.append("a number no field says it takes")
            elif _message_table(f"{schema}.{name}"):
                rows = max(getattr(cursor, "rowcount", 1), 0)
                known = f"{schema}.{name}"
                kernel[known] = kernel.get(known, 0) + rows
            elif not _covered(schema, name):
                found.append(f"{schema}.{name}")

    event.listen(connection, "after_cursor_execute", watch)
    try:
        yield found, kernel
    finally:
        event.remove(connection, "after_cursor_execute", watch)


def _message_table(name: str) -> bool:
    """A module's own table of messages (``audit_columns.message_rows``)."""
    table = Base.metadata.tables.get(name)
    return name in _MESSAGES or (table is not None and holds_messages(table))


def _covered(schema: str, name: str) -> bool:
    """The audit says every change of this table; an unknown one it doesn't."""
    table = Base.metadata.tables.get(f"{schema}.{name}")
    return table is not None and audit_covers(table)


def unaudited_previews() -> tuple[str, ...]:
    """``table: kind.action, ...`` for each table a previewed action declares it
    writes that the preview would refuse, then the actions not checked."""
    ledger = ledger_writes()
    found: dict[str, set[str]] = {}
    unchecked: list[str] = []
    for model, code, _asks, books in previewed_actions():
        kind = kind_of(model.__table__)  # type: ignore[attr-defined]
        assert kind is not None
        named = f"{kind.code}.{code}"
        tables = tables_written(model, code)
        if tables is None or (books and ledger is None):
            unchecked.append(f"{named}: not checked")
            continue
        booked = ledger if books and ledger else ()
        for table in (*tables, *(one.__table__ for one in booked)):  # type: ignore[attr-defined]
            if not (
                table.schema == _NUMBERING
                or audit_covers(table)
                or holds_messages(table)
            ):
                found.setdefault(table.fullname, set()).add(named)
    lines = [f"{t}: {', '.join(sorted(a))}" for t, a in sorted(found.items())]
    return (*lines, *sorted(unchecked))


class CalculationWrote(RuntimeError):
    """A function that works an answer out tried to change something."""


WorksOut = Callable[[ListContext, str, Mapping[str, Any]], Worked]


def _read_only(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
    if any(True for _ in _writes(statement)):
        raise CalculationWrote("an answer is worked out by reading only")


_IDENT = r'(?:"(?:[^"]|"")*"|\w+)'
_NAMED = rf"{_IDENT}(?:\s*\.\s*{_IDENT})*"
#: Group 1 keeps quoted text and comments as they are; the rest is the clause.
_LOCKING = re.compile(
    r"""(\b[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*'"""
    r'|"(?:[^"]|"")*"|--[^\n]*|/\*(?s:.*?)\*/)'
    r"|\s*\bFOR\s+(?:NO\s+KEY\s+UPDATE|UPDATE|KEY\s+SHARE|SHARE)\b"
    rf"(?:\s+OF\s+{_NAMED}(?:\s*,\s*{_NAMED})*)?"
    r"(?:\s+(?:NOWAIT|SKIP\s+LOCKED))?",
    re.IGNORECASE,
)


def _no_row_lock(
    _c: Any, _cursor: Any, statement: str, parameters: Any, *_: Any
) -> tuple[str, Any]:
    """A calculation takes no row lock: it would go with the savepoint anyway,
    and PostgreSQL refuses it in a read-only one."""
    return _LOCKING.sub(lambda m: m[1] or "", statement), parameters


def work_out(
    ctx: ListContext,
    works_out: WorksOut,
    record_id: str,
    values: Mapping[str, Any],
) -> Worked:
    """The answer, from a session that can't write: PostgreSQL refuses a write
    in a read-only savepoint, and so does the guard on the connection."""
    db = ctx.db
    db.flush()
    held = db.begin_nested()
    try:
        connection = db.connection()
        if connection.dialect.name == "postgresql":
            # undone with the savepoint
            connection.exec_driver_sql("SET LOCAL transaction_read_only = on")
        # first, so that the guard reads the statement without its lock
        event.listen(connection, "before_cursor_execute", _no_row_lock, retval=True)
        event.listen(connection, "before_cursor_execute", _read_only)
        try:
            with nothing_leaves() as left, db.no_autoflush:
                found = works_out(ctx, record_id, dict(values))
                changed = db.new or db.deleted or any(map(db.is_modified, db.dirty))
            if left or changed:
                raise CalculationWrote("an answer is worked out by reading only")
        finally:
            event.remove(connection, "before_cursor_execute", _read_only)
            event.remove(connection, "before_cursor_execute", _no_row_lock)
    finally:
        held.rollback()
    return found


def worked_seal(
    ctx: ListContext,
    code: str,
    record_id: str,
    values: Mapping[str, Any],
    worked: Worked,
) -> str:
    """The fingerprint of what was shown, to this person, for these answers."""
    body = json.dumps(
        [
            str(ctx.tenant_id),
            ctx.actor_id,
            code,
            record_id,
            values,
            [worked.columns, worked.rows if worked.compared else ()],
            [(label, str(amount)) for label, amount in worked.totals]
            if worked.compared
            else [],
            *([sorted(worked.bound)] if worked.bound else []),
        ],
        default=str,
        sort_keys=True,
    )
    seal = hmac.new(purpose_key("records.preview"), body.encode(), hashlib.sha256)
    return seal.hexdigest()[:32]


@dataclass
class _Pressed:
    code: str
    record_id: str
    seal: str
    #: ``() -> (answer, its fingerprint)``, worked out now.
    now: Callable[[], tuple[Worked, str]]
    checked: bool = False


_PRESSED: ContextVar[_Pressed | None] = ContextVar("dotmac_pressed", default=None)


@contextmanager
def calculated(
    ctx: ListContext,
    code: str,
    record_id: str,
    values: Mapping[str, Any],
    works_out: WorksOut,
) -> Iterator[None]:
    """Around a command whose action works its answer out. Asked to show: the
    answer is raised and nothing runs. Pressed with a fingerprint: the command
    must call `confirm_worked`, or nothing is saved. Asked by no page: as ever."""
    seal = _ASKED.get()
    if seal is None:
        yield
        return

    def now() -> tuple[Worked, str]:
        found = work_out(ctx, works_out, record_id, values)
        return found, worked_seal(ctx, code, record_id, values, found)

    if not seal:
        found, shown = now()
        raise PreviewAsked(Preview((), (), shown, worked=found), differs=False)
    pressed = _Pressed(code, record_id, seal, now)
    token = _PRESSED.set(pressed)
    try:
        yield
        if not pressed.checked:
            raise RuntimeError(f"{code}: its command never confirmed the answer")
    finally:
        _PRESSED.reset(token)


def confirm_worked(
    code: str = "", record_id: str = "", *, needed: bool = False
) -> None:
    """Called by the command after it has locked what the answer depends on:
    the answer is worked out again and, if it is another one by now, nothing is
    saved and the new one is shown. ``code`` and ``record_id`` narrow it to the
    action that was pressed. The calculation itself takes no row lock, so the
    command takes its own before this call. ``needed``: refused where nobody was
    shown an answer, whoever asks."""
    pressed = _PRESSED.get()
    if pressed is None or (
        code and (code, record_id) != (pressed.code, pressed.record_id)
    ):
        if needed:
            raise ConflictError(
                "This is done only after it was shown: look at what it comes to, "
                "then confirm.",
                code="not_shown",
            )
        return
    found, shown = pressed.now()
    pressed.checked = True
    if not hmac.compare_digest(pressed.seal, shown):
        raise PreviewAsked(Preview((), (), shown, worked=found), differs=True)


def run_shown(
    ctx: ListContext,
    model: type,
    code: str,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """``carry_out``, as `asking` says. Every right is asked by ``carry_out``."""
    seal = _ASKED.get()

    def run() -> Answer:
        # what the command starts itself is part of it, not asked about again
        with asking(None):
            return carry_out(
                ctx,
                model,
                code,
                record_id,
                key=key,
                reason=reason,
                day=day,
                values=values,
            )

    if seal is None or not previewable(model, code):
        return run()
    db = ctx.db
    db.flush()
    held = db.begin_nested()
    try:
        before = {line.id for line in _lines(ctx)}
        sent_before = {i for i, _ in _sent(ctx)}
        with _watched(db.connection()) as (unsaid, kernel), nothing_leaves() as left:
            try:
                answer = run()
                db.flush()
            finally:
                # named even where the command swallowed or reworded it
                if unsaid or left:
                    raise PreviewRefused(", ".join(dict.fromkeys(unsaid + left)))
            lines = [line for line in _lines(ctx) if line.id not in before]
            kinds = sorted(k for i, k in _sent(ctx) if i not in sent_before)
            shown = describe(
                ctx, f"{code}:{record_id}", lines, kernel=kernel, sent=kinds
            )
        if seal and hmac.compare_digest(seal, shown.seal):
            held.commit()
            return answer
        held.rollback()
        # a repeat of what was already done writes nothing and is answered
        if answer.outcome != DONE and not lines:
            return answer
        raise PreviewAsked(shown, differs=bool(seal))
    except BaseException:
        if held.is_active:
            held.rollback()
        raise


def _sent(ctx: ListContext) -> list[tuple[UUID, str]]:
    """The messages this transaction put in the outbox."""
    return [
        (row.id, row.event_type)
        for row in ctx.db.scalars(
            sa.select(OutboxEvent).where(
                OutboxEvent.tenant_id == ctx.tenant_id,
                OutboxEvent.created_at == sa.func.now(),
            )
        )
    ]


def _lines(ctx: ListContext) -> list[Any]:
    """The change lines of this transaction."""
    return list(
        ctx.db.scalars(
            sa.select(AuditEvent).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.action.in_(RECORD_ACTIONS),
                AuditEvent.created_at == sa.func.now(),
            )
        )
    )


def describe(
    ctx: ListContext,
    what: str,
    lines: list[Any],
    *,
    kernel: Mapping[str, int] | None = None,
    sent: list[str] | None = None,
) -> Preview:
    """What the change lines say, for this person, and the seal of all of it."""
    known = kinds_by_table()
    new = {line.entity_id for line in lines if line.action == CREATED_ACTION}
    canon: list[str] = []
    changes: list[Change] = []
    others: dict[str, int] = {}
    for line in lines:
        found = known.get(line.entity_type)
        details: Mapping[str, Any] = line.details or {}
        fields = details.get("changes")
        fields = fields if isinstance(fields, list) else []
        canon.append(
            json.dumps(
                [
                    line.entity_type,
                    line.action,
                    "new" if line.entity_id in new else line.entity_id,
                    details.get("rows"),
                    _sealed(ctx, line, fields, new),
                ],
                default=str,
                sort_keys=True,
            )
        )
        shown = None if found is None else _shown(ctx, found, line, fields)
        if shown is not None:
            changes.append(shown)
        elif line.entity_type.startswith("mod_"):
            module = line.entity_type.split(".", 1)[0].removeprefix("mod_")
            others[module] = others.get(module, 0) + 1
    rows = sorted((kernel or {}).items())
    body = json.dumps(
        [str(ctx.tenant_id), ctx.actor_id, what, sorted(canon), rows, sent or []]
    )
    seal = hmac.new(purpose_key("records.preview"), body.encode(), hashlib.sha256)
    messages = sum(n for name, n in rows if _message_table(name))
    return Preview(
        tuple(changes),
        tuple(sorted(others.items())),
        seal.hexdigest()[:32],
        messages=messages,
        other=sum(n for _, n in rows) - messages,
    )


def _sealed(
    ctx: ListContext,
    line: Any,
    fields: list[Mapping[str, Any]],
    new: set[str | None],
) -> list[tuple[str, str]]:
    """Each changed field with its stored value, private and database-worked
    ones too. A time counts by its day; numbers are left out."""
    table = Base.metadata.tables.get(line.entity_type)
    record_id: UUID | None = None
    row: Any = None
    if table is not None and line.action != DELETED_ACTION and "id" in table.c:
        try:
            record_id = UUID(str(line.entity_id))
        except ValueError:
            record_id = None
        if record_id is not None:
            row = ctx.db.execute(
                sa.select(table).where(table.c.id == record_id)
            ).one_or_none()
    out = []
    for item in fields:
        name = item["field"]
        column = None if table is None else table.c.get(name)
        if name in _NOT_READ or (column is not None and is_number(column)):
            continue
        value = item.get("new", item.get("old"))
        if row is not None and column is not None:
            value = row._mapping[column]
            if isinstance(value, SecretValue):  # sealed anew at each write
                held = SimpleNamespace(
                    id=record_id,
                    tenant_id=ctx.tenant_id,
                    __table__=table,
                    **{name: value},
                )
                value = open_secret_of(held, name)
        if isinstance(value, datetime):  # by its day: each run has its own time
            at = value if value.tzinfo else value.replace(tzinfo=UTC)
            value = company_day(ctx.db, ctx.tenant_id, at).isoformat()
        out.append((name, "new" if str(value) in new else str(value)))
    return sorted(out)


def _shown(
    ctx: ListContext,
    found: tuple[Kind, type],
    line: Any,
    fields: list[Mapping[str, Any]],
) -> Change | None:
    """The line as this person may see it, or ``None``: counted, not shown.
    Anything that can't be established is not shown."""
    kind, model = found
    table: Any = model.__table__  # type: ignore[attr-defined]
    staff = ctx.audience == STAFF
    right = kind.read if staff else kind.audience_right(ctx.audience)
    if line.action == DELETED_ACTION or not ctx.can(right):
        return None
    try:
        record_id = UUID(str(line.entity_id))
        data = dataset_for(ctx, f"{kind.read.split('.', 1)[0]}.{kind.code}")
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        seen = _ids_seen(kind.code, TenantScope(ctx.tenant_id), viewer)
    except (ValueError, QueryRefused):
        return None
    if seen is None:
        return None
    row = ctx.db.execute(
        sa.select(table).where(
            table.c.tenant_id == ctx.tenant_id,
            table.c.id == record_id,
            *(table.c.id.in_(ids) for ids in seen),
        )
    ).one_or_none()
    if row is None:
        return None
    try:
        record_shown(ctx.db, TenantScope(ctx.tenant_id), viewer, kind.code, [record_id])
    except QueryRefused:
        return None
    columns = {
        c.name: c
        for c in data.columns
        if (
            (not c.permission or ctx.can(c.permission))
            if staff
            else ctx.audience in c.to
        )
    }
    out = []
    for item in fields:
        column = columns.get(item["field"])
        # a number is not spent by a preview, so none is shown
        if column is None or is_number(table.c[column.name]):
            continue
        said = field_of(table.c[column.name])
        # a link is an id and a private value is not in the line: "changed"
        hidden = item.get("private") or (said is not None and said.link)
        out.append(
            (
                column.label or column.name.replace("_", " ").capitalize(),
                None if hidden else _word(item.get("old")),
                None if hidden else _word(item.get("new")),
            )
        )
    title = kind.title
    named = (
        str(getattr(row, title))
        if title in columns and not is_number(table.c[title])
        else ""
    )
    if named:  # D-1759: a computed name where the data has one, not the stored one
        named = retired_said(ctx, table, record_id, named)
    how = "new" if line.action == CREATED_ACTION else "changed"
    return Change(kind.name, how, named, tuple(out))


def _word(value: Any) -> str:
    return "" if value is None else str(value).replace("_", " ")


__all__ = [
    "CalculationWrote",
    "Change",
    "Preview",
    "PreviewAsked",
    "PreviewRefused",
    "asking",
    "calculated",
    "confirm_worked",
    "describe",
    "run_shown",
    "unaudited_previews",
    "work_out",
    "worked_seal",
]

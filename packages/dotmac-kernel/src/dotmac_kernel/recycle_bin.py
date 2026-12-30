"""Delete and restore for ordinary records: the contract every module follows.

A module that lets a record be deleted puts :class:`BinMarked` on the record's
tables, adds the two columns with
``dotmac_kernel.migrations.recycle_bin.add_deletion_marks`` and declares a
:class:`RecordTypeSpec` to the module that runs the bin. A deleted row stays in
its own table, marked, so links to it and its tenant row security keep working.

Only the record itself is marked. Its child tables (:class:`ChildTable`) get a
policy that follows it (``add_follow_policy``): their rows show only while the
parent shows, and a child cannot be added to a deleted parent.

PostgreSQL hides marked rows: the helper adds one restrictive row policy per
table, so ORM, Core and raw SQL statements alike do not see them. Only
:func:`deleted_visible` opens the policy, for the current transaction, and only
the bin may call it. :func:`require_hiding` refuses a database where a marked
table has no such policy, or a sign-in that bypasses row security. SQLite has no
row policies: nothing here proves hiding on it.

One delete, restore or removal is one :func:`deleted_visible` block, so it
happens fully or not at all however many tables or modules it touches. Tables
need ``id`` and ``tenant_id``; control-plane tables have no tenant and cannot
use the bin.

Uniqueness that a deleted row must give up (an email, a username) is declared
with :func:`live_unique_index`. Document and account numbers stay fully unique.

Pure contract and session helpers: no engine, no tables, no web.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, Protocol
from uuid import UUID

from sqlalchemy import (
    DateTime,
    Index,
    Uuid,
    delete,
    func,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_kernel.audit import resolve_event_attribution
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.write_rules import by_bin

if TYPE_CHECKING:
    from dotmac_kernel.datasets import Viewer

#: The transaction-local setting that opens the row policy.
SHOW_DELETED: Final = "app.show_deleted"
#: The policy's condition, as PostgreSQL prints it back.
HIDE_DELETED: Final = (
    "((deleted_at IS NULL) OR "
    "(current_setting('app.show_deleted'::text, true) = 'on'::text))"
)

_CODE_RE: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_PATH_RE: Final = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")
_MAX_DAYS: Final = 3650
_LIVE: Final = "deleted_at IS NULL"


class RecordTypeError(ValueError):
    """A record type is declared wrongly, or cannot be kept safely."""


class RemovalBlocked(RuntimeError):
    """A handler's refusal to remove: the item stays in the bin. The message is
    shown to a person, so it quotes no record's content."""


class RestoreConflict(RuntimeError):
    """Something stands in the way of restoring."""

    def __init__(
        self, constraint: str | None = None, *, reason: str | None = None
    ) -> None:
        #: Which uniqueness rule clashes; never the value that does.
        self.constraint = constraint
        #: Why, when it is not a taken value.
        self.reason = reason
        super().__init__(
            f"cannot restore: {reason}"
            if reason
            else "cannot restore: a value this record used has been taken"
            + (f" ({constraint})" if constraint else "")
        )


def follow_policy_name(table: str, column: str) -> str:
    return f"{table}_follows_{column}"


def follow_condition(table: str, column: str, parent: str) -> str:
    """The policy's condition; `parent` is schema-qualified."""
    return (
        f"EXISTS (SELECT 1 FROM {parent} p WHERE p.tenant_id = {table}.tenant_id "  # noqa: S608 - names only
        f"AND p.id = {table}.{column})"
    )


class BinMarked:
    """The two columns of a table whose rows can be deleted and restored."""

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The delete that took the row, so one restore returns all of it.
    bin_entry_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


def live_unique_index(name: str, *columns: Any) -> Index:
    """Unique among rows that are not deleted."""
    return Index(
        name,
        *columns,
        unique=True,
        postgresql_where=text(_LIVE),
        sqlite_where=text(_LIVE),
    )


def _set(db: Session, value: str) -> None:
    db.execute(
        text("SELECT set_config(:name, :value, true)"),
        {"name": SHOW_DELETED, "value": value},
    )


def _current(db: Session) -> str:
    value = db.scalar(
        text("SELECT current_setting(:name, true)"), {"name": SHOW_DELETED}
    )
    return str(value or "")


@contextmanager
def deleted_visible(db: Session) -> Iterator[None]:
    """Show and allow marked rows, all or nothing, for the bin's own work.

    A savepoint: an error undoes every change made inside and closes the policy
    again. Loaded objects are expired on the way out, so none read here is
    handed out afterwards without asking the database."""
    previous = _current(db)
    try:
        with conflict_savepoint(db):
            _set(db, "on")
            yield
            db.flush()
            _set(db, previous)
    finally:
        db.expire_all()


def _require_visible(db: Session) -> None:
    if _current(db) != "on":
        raise RecordTypeError("this works on deleted rows: only the bin may call it")


def lock_live(
    db: Session, scope: TenantScope, model: type[Any], record_id: UUID
) -> bool:
    """Lock one live row until the transaction ends; False when there is none.

    A delete locks the record first, so a child being added to it finishes
    before the children are marked. A handler restoring a child calls this on
    the parent and raises `RestoreConflict` when it is in the bin."""
    found = db.scalar(
        select(model.id)
        .where(
            model.tenant_id == scope.tenant_id,
            model.id == record_id,
            model.deleted_at.is_(None),
        )
        .with_for_update()
    )
    return found is not None


def mark_deleted(
    db: Session,
    scope: TenantScope,
    model: type[Any],
    *where: Any,
    entry_id: UUID,
    now: datetime,
) -> int:
    """Mark the live rows of `model` that match, under one bin entry. Rows
    already deleted keep the entry that took them."""
    _require_visible(db)
    db.flush()
    ids = set(
        db.scalars(
            update(model)
            .where(model.tenant_id == scope.tenant_id, model.deleted_at.is_(None))
            .where(*where)
            .values(deleted_at=now, bin_entry_id=entry_id)
            .returning(model.id),
            execution_options={"synchronize_session": False},
        )
    )
    _forget(db, model, ids)
    return len(ids)


def restore_marked(
    db: Session, scope: TenantScope, entry_id: UUID, *models: type[Any]
) -> int:
    """Return what one delete took, or raise `RestoreConflict`, which undoes
    the whole surrounding `deleted_visible` block."""
    _require_visible(db)
    restored = 0
    try:
        with conflict_savepoint(db):
            for model in models:
                restored += len(
                    list(
                        db.scalars(
                            update(model)
                            .where(
                                model.tenant_id == scope.tenant_id,
                                model.bin_entry_id == entry_id,
                            )
                            .values(deleted_at=None, bin_entry_id=None)
                            .returning(model.id),
                            execution_options={"synchronize_session": False},
                        )
                    )
                )
    except IntegrityError as error:
        diagnostics = getattr(error.orig, "diag", None)
        raise RestoreConflict(getattr(diagnostics, "constraint_name", None)) from error
    db.expire_all()
    return restored


def remove_record(
    db: Session, scope: TenantScope, model: type[Any], record_id: UUID
) -> None:
    """Delete a record in the bin for good, with everything declared to go with
    it. On PostgreSQL the database refuses a row the bin may not remove now and
    writes the removal's audit line."""
    _require_visible(db)
    db.flush()
    if db.get_bind().dialect.name == "postgresql":
        table = model.__table__
        db.execute(
            text(
                "SELECT public.remove_binned_record("
                ":schema, :table, :tenant, :record, :source)"
            ),
            {
                "schema": table.schema or "public",
                "table": table.name,
                "tenant": scope.tenant_id,
                "record": record_id,
                "source": resolve_event_attribution(None),
            },
        )
    else:
        with by_bin():
            db.execute(
                delete(model).where(
                    model.tenant_id == scope.tenant_id, model.id == record_id
                ),
                execution_options={"synchronize_session": False},
            )
    db.expire_all()


def any_row_including_deleted(db: Session, statement: Any) -> bool:
    """Whether the statement finds a row, deleted ones included. It answers yes
    or no and nothing else, so a caller sees no deleted row through it."""
    with deleted_visible(db):
        return db.execute(statement.limit(1)).first() is not None


def awaits_removal(
    db: Session, scope: TenantScope, model: type[Any], record_id: object
) -> bool:
    """Whether this row is in the bin and can still come back. For work that
    waits for a restore instead of treating the record as gone."""
    with deleted_visible(db):
        found = db.scalar(
            select(model.id).where(
                model.tenant_id == scope.tenant_id,
                model.id == record_id,
                model.bin_entry_id.is_not(None),
            )
        )
    return found is not None


def marked_rows(scope: TenantScope, model: type[Any], entry_id: UUID) -> Any:
    """A query for what one delete took: how a handler reads it back."""
    return select(model).where(
        model.tenant_id == scope.tenant_id, model.bin_entry_id == entry_id
    )


def _forget(db: Session, model: type[Any], ids: set[object]) -> None:
    for item in list(db.identity_map.values()):
        state = inspect(item)
        identity = state.identity if state is not None else None
        if isinstance(item, model) and identity and identity[0] in ids:
            db.expunge(item)
    db.expire_all()


_ROLE_BYPASS: Final = text(
    "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
)
#: Every marked table, with what is wrong with how it hides its deleted rows.
_UNHIDDEN: Final = text(
    """
    SELECT n.nspname || '.' || c.relname
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_attribute a ON a.attrelid = c.oid
    WHERE a.attname = 'bin_entry_id' AND NOT a.attisdropped
      AND c.relkind IN ('r', 'p')
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND n.nspname NOT LIKE 'pg\\_%'
      AND NOT (
        c.relrowsecurity
        AND (c.relforcerowsecurity
             OR NOT pg_has_role(current_user, c.relowner, 'USAGE'))
        AND EXISTS (
          SELECT 1 FROM pg_policy p
          WHERE p.polrelid = c.oid AND NOT p.polpermissive AND p.polcmd = '*'
            AND p.polroles = '{0}' AND p.polwithcheck IS NULL
            AND pg_get_expr(p.polqual, p.polrelid) = :expression
        )
      )
    ORDER BY 1
    """
)


_FOLLOW_POLICY: Final = text(
    """
    SELECT pg_get_expr(p.polqual, p.polrelid)
    FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid
    WHERE p.polrelid = to_regclass(:table) AND p.polname = :name
      AND NOT p.polpermissive AND p.polcmd = '*' AND p.polroles = '{0}'
      AND p.polwithcheck IS NULL AND c.relrowsecurity
      AND (c.relforcerowsecurity
           OR NOT pg_has_role(current_user, c.relowner, 'USAGE'))
    """
)


def _table_name(model: type[Any]) -> str:
    table = model.__table__
    return f"{table.schema}.{table.name}" if table.schema else table.name


def _plain_expression(expression: str, parent: str) -> str:
    """PostgreSQL prints the schema or leaves it out with the search path."""
    schema, _, name = parent.rpartition(".")
    if schema:
        expression = expression.replace(f"{schema}.{name} ", f"{name} ")
    return " ".join(expression.split())


def _require_follows(
    db: Session, parent: type[Any], child: type[Any], column: str
) -> None:
    table = child.__table__.name
    parent_name = parent.__table__.name
    expected = (
        f"(EXISTS ( SELECT 1 FROM {parent_name} p WHERE "  # noqa: S608 - names only
        f"((p.tenant_id = {table}.tenant_id) AND (p.id = {table}.{column}))))"
    )
    found = db.scalar(
        _FOLLOW_POLICY,
        {"table": _table_name(child), "name": follow_policy_name(table, column)},
    )
    if found is None or _plain_expression(found, _table_name(parent)) != expected:
        raise RecordTypeError(
            f"rows of {_table_name(child)} do not follow {_table_name(parent)}"
        )


def require_hiding(
    db: Session,
    models: Iterable[type[Any]] = (),
    follows: Iterable[tuple[type[Any], type[Any], str]] = (),
) -> None:
    """Refuse to use the bin unless the database really hides deleted rows,
    and the child rows of a deleted record.

    `follows` is (parent model, child model, column) for each child table."""
    if db.get_bind().dialect.name != "postgresql":
        raise RecordTypeError("the recycle bin needs PostgreSQL row security")
    if db.scalar(_ROLE_BYPASS):
        raise RecordTypeError("this database sign-in bypasses row security")
    unhidden = list(db.scalars(_UNHIDDEN, {"expression": HIDE_DELETED}))
    if unhidden:
        raise RecordTypeError(f"deleted rows are not hidden on {unhidden}")
    for parent, child, column in follows:
        _require_follows(db, parent, child, column)
    for model in models:
        name = _table_name(model)
        marked = db.scalar(
            text(
                "SELECT count(*) FROM pg_attribute WHERE attrelid = "
                "to_regclass(:name) AND attname IN ('deleted_at', 'bin_entry_id')"
            ),
            {"name": name},
        )
        if marked != 2:
            raise RecordTypeError(f"{name} has no deletion marks in this database")


@dataclass(frozen=True)
class PersonQuery:
    person_id: UUID | None = None
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    number: str | None = None


@dataclass(frozen=True)
class RecordHit:
    record_id: UUID
    label: str
    #: Set when the record names the person by id, not only by what was typed.
    person_id: UUID | None = None
    #: Which part of the query matched.
    matched: str = ""


@dataclass(frozen=True)
class PreviewLine:
    label: str
    count: int


@dataclass(frozen=True)
class DeletePreview:
    goes: tuple[PreviewLine, ...] = ()
    stays: tuple[PreviewLine, ...] = ()
    #: Why this record may not be deleted, or None.
    refused: str | None = None


#: In ``pointing_at``'s answer where something the viewer may not be told of
#: points at the record too: no kind, no count.
HIDDEN_REASON: Final = PreviewLine("", 0)


#: File name to rows.
ExportRows = Mapping[str, Sequence[Mapping[str, object]]]


class RecordHandler(Protocol):
    """What the owning module does with one of its records. It is the only
    writer of its tables, and works inside the caller's transaction.

    A handler never commits or rolls back: the caller's transaction also holds
    the bin entry and its audit line.

    ``delete``, ``restore``, ``remove`` and ``parts`` are called inside
    `deleted_visible`, so reads there see deleted rows. The bin has locked the
    record before ``delete``. Rows of the declared child tables follow the
    record, so ``delete`` and ``restore`` leave them alone, and ``remove``
    empties them by parent. A record type that is itself a child of another
    raises `RestoreConflict` from ``restore`` while that parent is in the bin."""

    def find(
        self, db: Session, scope: TenantScope, query: PersonQuery
    ) -> Sequence[RecordHit]: ...

    def preview(
        self, db: Session, scope: TenantScope, record_id: UUID
    ) -> DeletePreview: ...

    def export(
        self, db: Session, scope: TenantScope, record_id: UUID
    ) -> ExportRows: ...

    def delete(
        self,
        db: Session,
        scope: TenantScope,
        record_id: UUID,
        entry_id: UUID,
        now: datetime,
    ) -> None: ...

    def restore(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        """Raise `RestoreConflict` when something has been taken since."""
        ...

    def remove(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        """Empty the record for good, leaving ids and dates, and release what
        other modules keep for it (its files)."""
        ...

    def parts(self, db: Session, scope: TenantScope, record_id: UUID) -> Iterable[UUID]:
        """Ids of what belongs to the record outside its declared tables (its
        files), so a hold on one of them keeps the record. Reads only."""
        ...


_HANDLER_METHODS: Final = (
    "find",
    "preview",
    "export",
    "delete",
    "restore",
    "remove",
    "parts",
)


@dataclass(frozen=True)
class ChildTable:
    """A table whose rows belong to a record and follow it, not marked itself.

    Its migration calls ``add_follow_policy`` with the same column."""

    #: `package.module:Model`.
    model: str
    #: The column holding the record's id.
    column: str


@dataclass(frozen=True)
class RecordTypeSpec:
    """One kind of record that can be deleted, restored and exported."""

    code: str
    label: str
    #: `package.module:object` implementing `RecordHandler`.
    handler: str
    #: `package.module:Model` for every table one delete marks. The first holds
    #: the record itself: its ``id`` is the record id.
    models: tuple[str, ...]
    default_days: int = 30
    #: The tables that follow the first of `models`.
    children: tuple[ChildTable, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not _CODE_RE.fullmatch(self.code):
            raise RecordTypeError(
                f"record type {self.code!r} must be lowercase 'module.name'"
            )
        if not self.label.strip():
            raise RecordTypeError(f"{self.code}: a label is required")
        if not self.models:
            raise RecordTypeError(f"{self.code}: name the tables a delete marks")
        for path in (self.handler, *self.models):
            if not _PATH_RE.fullmatch(path):
                raise RecordTypeError(f"{self.code}: {path!r} is not 'module:name'")
        for child in self.children:
            if not isinstance(child, ChildTable) or not _PATH_RE.fullmatch(child.model):
                raise RecordTypeError(f"{self.code}: a child is a ChildTable")
            if not child.column.isidentifier():
                raise RecordTypeError(f"{self.code}: {child.column!r} is not a column")
        if type(self.default_days) is not int or not 0 <= self.default_days <= (
            _MAX_DAYS
        ):
            raise RecordTypeError(f"{self.code}: default_days is 0 to {_MAX_DAYS}")


def pointing_at(
    db: Session,
    tenant_id: UUID,
    spec: RecordTypeSpec,
    record_id: UUID,
    viewer: Viewer | None = None,
) -> tuple[PreviewLine, ...]:
    """Who still points at the record, before it goes to the bin: nothing where
    its kind lets it go.

    Seen: foreign keys to the record and optional references (``of=``). Not its
    own parts (the type's tables, and links the database removes with it), not
    rows in the bin, and not an id kept without either.

    What ``viewer`` may not read is neither named nor counted: the answer then
    holds ``HIDDEN_REASON`` beside the lines they may be told of. Nobody named:
    every ordinary record is named and no private one."""
    from dotmac_kernel._in_use import scoped
    from dotmac_kernel.doctype import _USED_BY, kind_of
    from dotmac_kernel.private_records import unknown_among

    root: Any = load(spec.models[0]).__table__
    declared = kind_of(root)
    if declared is not None and declared.bin_lets_go:
        return ()
    own = {load(path).__table__ for path in spec.models}
    own |= {load(child.model).__table__ for child in spec.children}
    links: set[tuple[Any, Any]] = set(_USED_BY.get(root.fullname, ()))
    for table in root.metadata.tables.values():
        for key in table.foreign_key_constraints:
            if key.referred_table is not root:
                continue
            if (key.ondelete or "").upper() == "CASCADE":
                continue
            links |= {
                (table, element.parent.name)
                for element in key.elements
                if element.column is root.c.id
            }
    found: dict[str, int] = {}
    unnamed = False
    for table, column in sorted(links, key=lambda item: (item[0].fullname, item[1])):
        if table in own or not inspect(db.connection()).has_table(
            table.name, schema=table.schema
        ):
            continue
        where = [table.c[column] == record_id, *scoped(table, tenant_id)]
        if "deleted_at" in table.c:
            where.append(table.c.deleted_at.is_(None))
        if table is root:
            where.append(table.c.id != record_id)
        count = db.scalar(select(func.count()).select_from(table).where(*where)) or 0
        if count:
            kind = kind_of(table)
            if kind is not None and (
                (viewer is not None and not viewer.holds(kind.read))
                or (
                    kind.never_out
                    and unknown_among(db, tenant_id, viewer, kind.code, table, where)
                )
            ):
                unnamed = True
                continue
            label = kind.plural if kind else table.name.replace("_", " ").capitalize()
            found[label] = found.get(label, 0) + count
    lines = tuple(PreviewLine(label, count) for label, count in found.items())
    return (*lines, HIDDEN_REASON) if unnamed else lines


def load(path: str) -> Any:
    """The object a `module:name` path names."""
    module, _, name = path.partition(":")
    try:
        return getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as error:
        raise RecordTypeError(f"cannot load {path!r}") from error


def check_record_types(entries: tuple[object, ...]) -> None:
    """Refuse to start where a declared record type could not be kept safely.

    The owner of the extension point passes this as its `on_install`."""
    for spec in entries:
        if not isinstance(spec, RecordTypeSpec):
            raise RecordTypeError(f"{spec!r} is not a record type")
        handler = load(spec.handler)
        missing = [
            name
            for name in _HANDLER_METHODS
            if not callable(getattr(handler, name, None))
        ]
        if missing:
            raise RecordTypeError(f"{spec.code}: its handler has no {missing}")
        for path in spec.models:
            model = load(path)
            if not (isinstance(model, type) and issubclass(model, BinMarked)):
                raise RecordTypeError(
                    f"{spec.code}: {path} has no deletion marks, so its deleted "
                    "rows would show"
                )
            columns = getattr(getattr(model, "__table__", None), "columns", {})
            if "id" not in columns or "tenant_id" not in columns:
                raise RecordTypeError(f"{spec.code}: {path} needs id and tenant_id")
        for child in spec.children:
            model = load(child.model)
            columns = getattr(getattr(model, "__table__", None), "columns", {})
            if not {"id", "tenant_id", child.column} <= set(columns.keys()):
                raise RecordTypeError(
                    f"{spec.code}: {child.model} needs id, tenant_id and {child.column}"
                )


__all__ = [
    "any_row_including_deleted",
    "awaits_removal",
    "HIDE_DELETED",
    "SHOW_DELETED",
    "BinMarked",
    "ChildTable",
    "DeletePreview",
    "ExportRows",
    "HIDDEN_REASON",
    "PersonQuery",
    "PreviewLine",
    "RecordHandler",
    "RecordHit",
    "RecordTypeError",
    "RecordTypeSpec",
    "RemovalBlocked",
    "RestoreConflict",
    "check_record_types",
    "deleted_visible",
    "follow_condition",
    "follow_policy_name",
    "live_unique_index",
    "load",
    "lock_live",
    "mark_deleted",
    "pointing_at",
    "marked_rows",
    "require_hiding",
    "remove_record",
    "restore_marked",
]

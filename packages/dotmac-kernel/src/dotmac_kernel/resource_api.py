"""Resource API kit: declare a resource, get the publishing mechanics (ADR-0079).

An app that owns records publishes them through ``/api/v1/<resource>``. The
plumbing every such resource needs is the same, and this module is that
plumbing so an adopter DECLARES a ``ResourceDeclaration`` instead of writing it:

* an opaque, tamper-evident **cursor** (``encode_cursor`` / ``decode_cursor``);
* a **changes feed** (``changes_page``) that pages by keyset on
  ``(updated_at, id)``, never by offset, and never serves a row that is not yet
  **settled**;
* the **tombstone** shape for a delete or a void (``Tombstone``);
* a **completeness summary** (``summarize``): a count and a digest over
  ``(id, version)`` for a window, plus the means to re-read that window;
* **exact-scope read keys** built on the kernel machine keys
  (``ResourceScopes``): read, contact-read and import-write are separate exact
  scopes, none of them a wildcard, and read and import-write never share a key.

## What "settled" means, and what is guaranteed

The feed orders by ``updated_at``. A transaction that stamps a row and commits
later makes it visible AFTER a reader may have advanced past its stamp, so a
bare ``updated_at`` cursor can skip it. Three controls bound that, none of them
absolute:

1. **Database clock (B1).** The horizon is ``clock_timestamp() - settle_horizon``
   computed IN the database, never from the reader's Python clock.
2. **Unfinished-save fence (B2, PostgreSQL).** The effective horizon is the
   LEAST of that and the start of the oldest unfinished save of a stamped row in
   this database, by any login. The stamping trigger marks every save with a
   shared, transaction-scoped advisory lock whose key is the second the
   transaction started; ``public.dotmac_oldest_unfinished_save()`` (kernel
   migration ``0053_settle_save_mark``) reads the oldest such key from
   ``pg_locks``. Every role can see ``pg_locks``, so nothing needs
   ``pg_read_all_stats``, a superuser or ``SECURITY DEFINER``. The lock ends with
   the transaction: commit, rollback or a lost connection; a prepared
   transaction keeps it. A transaction that has saved no stamped row (a long
   report, autovacuum, replication) holds nothing back. It is refused with
   ``ResourceUnavailableError``, whatever ``unseen_sessions`` says, when the
   function is missing, may not be executed or gives no answer (it gives none on
   a standby, which cannot see the primary's locks), or when the
   published table has no enabled stamping trigger that marks. A trigger made
   by an earlier kernel is replaced by running ``drop_stamping_trigger_ddl``
   then ``stamping_trigger_ddl`` in ONE transaction: that waits for the saves in
   progress. Not PostgreSQL (the unit-test SQLite): nothing can be fenced, so
   ``unseen_sessions="refuse"`` (default) raises and only an explicit
   ``"horizon_only"`` gets the hold-back alone, with ``fence`` saying
   ``horizon_only_non_postgres``.
3. **Trigger stamping (B3).** ``updated_at`` and ``version`` are stamped by a
   database trigger (``stamping_trigger_ddl``), not by application code. The
   kernel ``TimestampMixin`` is NOT enough: its ``onupdate`` uses the writer's
   application clock at flush time while inserts use the database ``now()``,
   which breaks the single-clock precondition. A declaration must attest
   ``stamped_by_trigger=True`` and adopters verify it with
   ``stamping_trigger_installed``.

Residuals, stated plainly: a save made with triggers switched off
(``session_replication_role = replica``) is neither stamped nor fenced; any role
that can run SQL can take the same advisory keys and so hold publishing back
(never make it run ahead); batch jobs must commit in
batches shorter than the horizon; a logical restore or clock step can move
stamps backwards. The consumer treats the feed as at-least-once and
de-duplicates on ``(id, version)``, and a period is closed only on a summary
computed at close time (``verify_period``) with ``changes_page(since=...)`` as
the re-read path when it does not match.

## What a published resource must be

* ``version``: an integer that increases on EVERY change. ``updated_at`` is
  metadata and is not the identity of a change.
* A delete is a SOFT delete: the row stays, ``deleted_at`` is set, ``version``
  and ``updated_at`` advance, and the feed emits a ``Tombstone``. A hard-deleted
  row cannot be told about, so a resource that is published must not be hard
  deleted.

## Not a secret

The cursor is opaque so that callers do not build on its structure. Its checksum
detects corruption and accidental edits; it is not authentication. A forged
cursor can only move a caller to another position inside data its key is already
allowed to read, because every page re-checks the key's scope and tenant.

Receives a ``Session``; issues SELECTs only; never commits.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_kernel.doctype import seen_through
from dotmac_kernel.exceptions import BadRequestError, DomainError, ForbiddenError
from dotmac_kernel.machine_auth import MachinePrincipal, require_machine_scope

#: Default hold-back. Longer than any write transaction a resource should have.
DEFAULT_SETTLE_HORIZON = timedelta(seconds=60)
#: A horizon below this is refused: it would reintroduce the skipped-commit hole.
MIN_SETTLE_HORIZON = timedelta(seconds=1)
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
#: Widest window a single summary may cover (B12). Close long periods in slices.
DEFAULT_MAX_SUMMARY_WINDOW = timedelta(days=93)
CURSOR_VERSION = 1

UnseenSessionsPolicy = Literal["refuse", "horizon_only"]

_IDENT = re.compile(r"[a-z_][a-z0-9_]*")


class InvalidCursorError(BadRequestError):
    """The cursor is not one this resource issued (corrupt, edited or foreign)."""


class ResourceUnavailableError(DomainError):
    """The settle fence cannot be established, so completeness cannot be claimed."""


class ResourceGoneError(DomainError):
    """The record or its file is not there, or no longer."""


class FileTooLargeError(DomainError):
    """A file beyond what leaves with a record."""


# --- scope declaration --------------------------------------------------------


def _check_scope(label: str, scope: str) -> str:
    if not scope or scope.strip() != scope or any(c.isspace() for c in scope):
        raise ValueError(f"{label} scope {scope!r} must be a non-empty, trimmed key")
    if "*" in scope:
        raise ValueError(
            f"{label} scope {scope!r} contains a wildcard; machine scopes are exact"
        )
    return scope


@dataclass(frozen=True, slots=True)
class ResourceScopes:
    """The exact machine scopes a resource is published under.

    ``read`` opens the resource without contact details. ``contact_read`` is a
    SEPARATE scope for email, phone and service address; a resource that declares
    ``contact_fields`` but no ``contact_read`` never exposes them at all.
    ``import_write`` admits the idempotent import API and nothing else. The
    four must be distinct, and a key holding ``import_write`` is refused by the
    feed and summary while a key holding ``read`` or ``contact_read`` is refused
    by the import API (B9): no key both reads and writes a resource.
    ``file_read`` is a further scope: only its keys are told of a record's
    files, and may fetch one.
    """

    read: str
    contact_read: str | None = None
    import_write: str | None = None
    file_read: str | None = None

    def __post_init__(self) -> None:
        declared = {"read": self.read}
        if self.contact_read is not None:
            declared["contact_read"] = self.contact_read
        if self.import_write is not None:
            declared["import_write"] = self.import_write
        if self.file_read is not None:
            declared["file_read"] = self.file_read
        for label, scope in declared.items():
            _check_scope(label, scope)
        if len(set(declared.values())) != len(declared):
            raise ValueError(
                "read, contact_read, import_write and file_read must be distinct"
            )


@dataclass(frozen=True, slots=True)
class SentFile:
    """A file of a published record, as the list names it."""

    id: str
    name: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ResourceDeclaration:
    """Everything the kit needs to publish one resource.

    ``model`` is a mapped class; the ``*_column`` fields name its attributes.
    ``serialize`` returns the Starter module's own schema for a live row (the
    canonical shape is the owning module's, not the kit's). Contact fields named
    in ``contact_fields`` are removed at ANY depth unless the caller holds
    ``scopes.contact_read``.

    ``stamped_by_trigger`` is an attestation with no default: the published
    table's ``updated_at`` and ``version`` are stamped by the database trigger
    from ``stamping_trigger_ddl``, not by application code. ``False`` is refused.
    ``tenant_id_column`` (default ``tenant_id``; ``None`` only for a table with
    no tenant column) scopes every read to the key's tenant.
    """

    name: str
    model: Any
    scopes: ResourceScopes
    serialize: Callable[[Any], Mapping[str, Any]]
    stamped_by_trigger: bool
    id_column: str = "id"
    version_column: str = "version"
    updated_at_column: str = "updated_at"
    deleted_at_column: str | None = "deleted_at"
    tenant_id_column: str | None = "tenant_id"
    contact_fields: frozenset[str] = field(default_factory=frozenset)
    settle_horizon: timedelta = DEFAULT_SETTLE_HORIZON
    max_summary_window: timedelta = DEFAULT_MAX_SUMMARY_WINDOW
    unseen_sessions: UnseenSessionsPolicy = "refuse"
    api_version: str = "v1"
    #: ``(db, principal) -> SQL condition``: which rows this caller is told of.
    rows_for: Callable[[Session, MachinePrincipal], Any] | None = None
    #: ``(db, principal) -> select of ids`` this caller may have been sent and no
    #: longer is, or ``None``. The summary names them, so that the caller leaves
    #: them out of its comparison. Only for rows whose ids it may know.
    left_out: Callable[[Session, MachinePrincipal], Any] | None = None
    #: ``(db, principal, row)``: the files that leave with this record now.
    files: Callable[[Session, MachinePrincipal, Any], Sequence[SentFile]] | None = None
    #: ``(db, principal, row, file_id)``: the bytes of one file ``files`` names.
    file_bytes: (
        Callable[[Session, MachinePrincipal, Any, str], Iterable[bytes]] | None
    ) = None
    #: The words a record's own ``checksum`` covers, where it carries one. The
    #: reader counts it again over what arrives, so the list publishes them all
    #: (``publish_router`` refuses to start otherwise).
    sealed: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        self._refuse_parented()
        sends = (self.files, self.file_bytes, self.scopes.file_read)
        if any(part is None for part in sends) != all(part is None for part in sends):
            raise ValueError("files, file_bytes and the file scope come together")
        if not self.name or not all(c.isalnum() or c in "-_" for c in self.name):
            raise ValueError(f"resource name {self.name!r} must be [A-Za-z0-9_-]+")
        if self.stamped_by_trigger is not True:
            raise ValueError(
                "a published resource must stamp updated_at and version by a "
                "database trigger (stamping_trigger_ddl); application-clock "
                "stamping breaks the single-clock precondition"
            )
        if self.settle_horizon < MIN_SETTLE_HORIZON:
            raise ValueError(
                f"settle_horizon {self.settle_horizon} is below the minimum "
                f"{MIN_SETTLE_HORIZON}; a shorter hold-back can skip a late commit"
            )
        if self.max_summary_window <= timedelta(0):
            raise ValueError("max_summary_window must be positive")
        if self.unseen_sessions not in ("refuse", "horizon_only"):
            raise ValueError("unseen_sessions must be 'refuse' or 'horizon_only'")
        for label, attribute in (
            ("id_column", self.id_column),
            ("version_column", self.version_column),
            ("updated_at_column", self.updated_at_column),
            ("deleted_at_column", self.deleted_at_column),
            ("tenant_id_column", self.tenant_id_column),
        ):
            if attribute is not None and not hasattr(self.model, attribute):
                raise ValueError(f"{label} {attribute!r} is not on the model")

    def _refuse_parented(self) -> None:
        """A machine key is no person, so a record seen only through another one
        cannot be judged for it: such a model is not published."""
        table = getattr(self.model, "__table__", None)
        if table is not None and seen_through(table):
            raise ValueError(
                f"resource {self.name!r}: its records are seen through others"
            )

    def column(self, attribute: str) -> Any:
        return getattr(self.model, attribute)

    def read_dependency(self) -> Any:
        """FastAPI dependency admitting exactly the keys holding ``scopes.read``."""
        return require_machine_scope(self.scopes.read)

    def import_dependency(self) -> Any:
        if self.scopes.import_write is None:
            raise ValueError(f"resource {self.name!r} declares no import scope")
        return require_machine_scope(self.scopes.import_write)


#: Said to a key that names no application, on a list meant for one.
UNNAMED_KEY: Final = (
    "This key names no application. Replace it on the issuing application's "
    "Keys page."
)


def _tells_apart(declaration: ResourceDeclaration) -> bool:
    """Whether what the list says depends on which application asks."""
    return declaration.rows_for is not None or declaration.left_out is not None


def require_read(principal: MachinePrincipal, declaration: ResourceDeclaration) -> None:
    """Refuse a key that lacks the exact read scope, or that also holds import-write.

    Enforced inside the helpers as well as by the route dependency, so a route
    that forgets the dependency still cannot publish to a key outside its scope.
    """
    if not principal.has_scope(declaration.scopes.read):
        raise ForbiddenError(
            f"machine credential {principal.label!r} does not carry scope "
            f"{declaration.scopes.read!r}"
        )
    # refused, never answered with an empty list: a person has to see why
    if _tells_apart(declaration) and not principal.named:
        raise ForbiddenError(UNNAMED_KEY)
    write = declaration.scopes.import_write
    if write is not None and principal.has_scope(write):
        raise ForbiddenError(
            f"machine credential {principal.label!r} holds the import scope for "
            f"{declaration.name!r}; a key may read or write a resource, not both"
        )


def check_session_tenant(db: Session, principal: MachinePrincipal) -> None:
    """Refuse a key whose tenant is not the tenant the session is scoped to (B11).

    On PostgreSQL the session tenant is ``app.current_tenant`` (what RLS keys on).
    Unset is refused: a reader with no established tenant must not be served.
    Other dialects (the unit-test SQLite) have no session tenant; the per-row
    ``tenant_id`` filter still applies.
    """
    if db.get_bind().dialect.name != "postgresql":
        return
    current = db.execute(
        sa.text("SELECT current_setting('app.current_tenant', true)")
    ).scalar_one()
    if not current:
        raise ForbiddenError("no tenant is established for this session")
    if str(current).lower() != str(principal.tenant_id).lower():
        raise ForbiddenError("the key's tenant is not the session tenant")


# --- trigger stamping ---------------------------------------------------------


def _ident(value: str) -> str:
    if not _IDENT.fullmatch(value):
        raise ValueError(f"{value!r} is not a plain lower-case SQL identifier")
    return value


def _trigger_names(table: str, schema: str | None) -> tuple[str, str, str]:
    table = _ident(table)
    qualified_table = f"{_ident(schema)}.{table}" if schema else table
    prefix = f"{_ident(schema)}." if schema else ""
    return qualified_table, f"{prefix}dotmac_stamp_{table}", f"dotmac_stamp_{table}"


def stamping_trigger_ddl(
    table: str,
    *,
    schema: str | None = None,
    updated_at_column: str = "updated_at",
    version_column: str = "version",
) -> tuple[str, ...]:
    """PostgreSQL DDL that stamps ``updated_at`` and ``version`` in the database.

    Every INSERT or UPDATE first marks the transaction as an unfinished save,
    which ``settle_bound`` reads. INSERT sets ``version = 1`` and
    ``updated_at = clock_timestamp()``; an UPDATE that changes any column sets
    ``version = OLD.version + 1`` and a fresh
    ``updated_at``, whatever the statement supplied, so application code cannot
    forge or forget either. Run each statement in the owning module's migration.
    """
    qualified_table, function, trigger = _trigger_names(table, schema)
    updated, version = _ident(updated_at_column), _ident(version_column)
    return (
        f"CREATE OR REPLACE FUNCTION {function}() RETURNS trigger "
        "LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$ BEGIN "
        f"{_SAVE_MARK} "
        "IF TG_OP = 'INSERT' THEN "
        f"NEW.{version} := 1; NEW.{updated} := clock_timestamp(); "
        f"ELSIF NEW IS DISTINCT FROM OLD THEN "
        f"NEW.{version} := OLD.{version} + 1; NEW.{updated} := clock_timestamp(); "
        "END IF; RETURN NEW; END $$",
        f"CREATE TRIGGER {trigger} BEFORE INSERT OR UPDATE ON {qualified_table} "
        f"FOR EACH ROW EXECUTE FUNCTION {function}()",
    )


def drop_stamping_trigger_ddl(
    table: str, *, schema: str | None = None
) -> tuple[str, ...]:
    qualified_table, function, trigger = _trigger_names(table, schema)
    return (
        f"DROP TRIGGER IF EXISTS {trigger} ON {qualified_table}",
        f"DROP FUNCTION IF EXISTS {function}()",
    )


def stamping_trigger_installed(
    db: Session, table: str, *, schema: str | None = None
) -> bool | None:
    """True if the trigger is installed and enabled; ``None`` off PostgreSQL."""
    if db.get_bind().dialect.name != "postgresql":
        return None
    qualified_table, _function, trigger = _trigger_names(table, schema)
    found = db.execute(
        sa.text(
            "SELECT 1 FROM pg_trigger WHERE tgrelid = CAST(:rel AS regclass) "
            "AND tgname = :name AND NOT tgisinternal AND tgenabled <> 'D'"
        ),
        {"rel": qualified_table, "name": trigger},
    ).first()
    return found is not None


# --- tombstone and change envelope -------------------------------------------


@dataclass(frozen=True, slots=True)
class Tombstone:
    """A delete or void, published as a record rather than as a missing row."""

    id: str
    version: int
    deleted_at: datetime | None
    updated_at: datetime

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "deleted": True,
            "deleted_at": _iso(self.deleted_at) if self.deleted_at else None,
            "updated_at": _iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class ChangeItem:
    id: str
    version: int
    updated_at: datetime
    record: Mapping[str, Any] | None
    tombstone: Tombstone | None

    @property
    def deleted(self) -> bool:
        return self.tombstone is not None

    def as_dict(self) -> dict[str, Any]:
        if self.tombstone is not None:
            return self.tombstone.as_dict()
        return {
            "id": self.id,
            "version": self.version,
            "deleted": False,
            "updated_at": _iso(self.updated_at),
            "record": dict(self.record or {}),
        }


@dataclass(frozen=True, slots=True)
class ChangesPage:
    items: tuple[ChangeItem, ...]
    #: Pass back as ``after``. Unchanged from the input when the page is empty.
    next_cursor: str | None
    has_more: bool
    #: Rows at or after this instant were withheld as not yet settled.
    horizon: datetime
    #: How the horizon was fenced: ``complete`` or
    #: ``horizon_only_non_postgres``.
    fence: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": [item.as_dict() for item in self.items],
            "next_cursor": self.next_cursor,
            "has_more": self.has_more,
            "horizon": _iso(self.horizon),
            "fence": self.fence,
        }


# --- cursor -------------------------------------------------------------------


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso(value: datetime) -> str:
    return _utc(value).isoformat(timespec="microseconds")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode_cursor(resource: str, updated_at: datetime, record_id: object) -> str:
    """The opaque position just AFTER ``(updated_at, record_id)`` on ``resource``."""
    body = json.dumps(
        {
            "v": CURSOR_VERSION,
            "r": resource,
            "t": _iso(updated_at),
            "i": str(record_id),
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"{_b64(body)}.{_b64(hashlib.sha256(body).digest()[:8])}"


def decode_cursor(resource: str, cursor: str) -> tuple[datetime, str]:
    """Return ``(updated_at, id)``; raise ``InvalidCursorError`` on anything else.

    A cursor issued for another resource is refused, so a position cannot be
    carried from one feed to another.
    """
    try:
        body_text, check_text = cursor.split(".")
        body = _unb64(body_text)
        if not hmac.compare_digest(
            _unb64(check_text), hashlib.sha256(body).digest()[:8]
        ):
            raise ValueError("checksum")
        payload = json.loads(body)
        if payload["v"] != CURSOR_VERSION or payload["r"] != resource:
            raise ValueError("version or resource")
        return _utc(datetime.fromisoformat(payload["t"])), str(payload["i"])
    except (ValueError, KeyError, TypeError, binascii.Error, UnicodeDecodeError):
        raise InvalidCursorError("cursor is not valid for this resource") from None


# --- settle bound (B1, B2) ----------------------------------------------------


def require_read_committed(db: Session) -> None:
    """Refuse unless the transaction is READ COMMITTED (PostgreSQL only).

    The settle fence and the import lock are correct only when each statement
    sees a fresh snapshot: under REPEATABLE READ an earlier SELECT fixes the
    snapshot before the bound is computed or the lock is taken.
    """
    level = db.execute(
        sa.text("SELECT current_setting('transaction_isolation')")
    ).scalar_one()
    if level != "read committed":
        raise ResourceUnavailableError(
            f"transaction isolation is {level!r}; the settle fence and import "
            "lock require 'read committed'"
        )


@dataclass(frozen=True, slots=True)
class SettleBound:
    horizon: datetime
    fence: str
    #: The database clock when the bound was computed.
    computed_at: datetime


#: The ``fence`` value of a complete list. Receivers accept only this.
_COMPLETE_FENCE = "complete"

#: First key of the advisory lock that marks an unfinished save ("DmSv"). The
#: second is whole seconds from ``_MARK_EPOCH`` to the transaction's start.
#: ``0053_settle_save_mark`` reads the same two numbers.
_MARK_CLASS = 1148015478
_MARK_EPOCH = 1577836800
_SAVE_MARK = (
    f"PERFORM pg_catalog.pg_advisory_xact_lock_shared({_MARK_CLASS}, "
    "pg_catalog.floor(EXTRACT(EPOCH FROM pg_catalog.transaction_timestamp()) "
    f"- {_MARK_EPOCH})::pg_catalog.int4);"
)

_PG_FENCE_READY = sa.text(
    """
    SELECT pg_catalog.has_function_privilege(
             pg_catalog.to_regprocedure('public.dotmac_oldest_unfinished_save()'),
             'EXECUTE') AS callable,
           EXISTS (
             SELECT 1 FROM pg_catalog.pg_trigger t
              JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
             WHERE t.tgrelid = pg_catalog.to_regclass(:relation)
               AND t.tgname = :trigger AND NOT t.tgisinternal
               AND t.tgenabled IN ('O', 'A')
               AND pg_catalog.strpos(p.prosrc, :mark) > 0
           ) AS marked
    """
)

_PG_BOUND = sa.text(
    """
    SELECT b.computed_at,
           CASE WHEN b.oldest IS NOT NULL THEN LEAST(
             b.computed_at - pg_catalog.make_interval(secs => :secs), b.oldest)
           END AS horizon
      FROM (SELECT pg_catalog.clock_timestamp() AS computed_at,
                   public.dotmac_oldest_unfinished_save() AS oldest) b
    """
)


def settle_bound(
    db: Session, declaration: ResourceDeclaration, *, now: datetime | None = None
) -> SettleBound:
    """The instant before which rows are settled, from the DATABASE clock.

    ``now`` is a test seam honoured only off PostgreSQL; on PostgreSQL the
    database clock and the unfinished-save fence decide, and the call refuses
    with ``ResourceUnavailableError`` if that fence cannot be established. Off
    PostgreSQL no fence exists, so the call refuses unless the declaration chose
    ``unseen_sessions="horizon_only"``; it never passes silently.
    """
    seconds = declaration.settle_horizon.total_seconds()
    if db.get_bind().dialect.name == "postgresql":
        require_read_committed(db)
        table = declaration.model.__table__
        ready = db.execute(
            _PG_FENCE_READY,
            {
                "relation": table.fullname,
                "trigger": f"dotmac_stamp_{table.name}",
                "mark": _SAVE_MARK,
            },
        ).one()
        if ready.callable is not True:
            raise ResourceUnavailableError(
                "public.dotmac_oldest_unfinished_save() is missing or may not be "
                "executed by this role (kernel migration 0053_settle_save_mark), "
                "so completeness cannot be claimed"
            )
        if not ready.marked:
            raise ResourceUnavailableError(
                f"{table.fullname} has no enabled stamping trigger that marks "
                "unfinished saves; run drop_stamping_trigger_ddl then "
                "stamping_trigger_ddl for it in one transaction"
            )
        row = db.execute(_PG_BOUND, {"secs": seconds}).one()
        if row.horizon is None:
            raise ResourceUnavailableError(
                "the unfinished-save function gave no answer, so completeness "
                "cannot be claimed"
            )
        return SettleBound(
            horizon=_utc(row.horizon),
            fence=_COMPLETE_FENCE,
            computed_at=_utc(row.computed_at),
        )
    if declaration.unseen_sessions == "refuse":
        raise ResourceUnavailableError(
            "open transactions cannot be fenced on a non-PostgreSQL session, so "
            "completeness cannot be claimed. Declare "
            "unseen_sessions='horizon_only' on the resource to rely on the "
            "hold-back alone"
        )
    clock = _utc(
        now if now is not None else db.execute(sa.select(sa.func.now())).scalar_one()
    )
    return SettleBound(
        horizon=clock - declaration.settle_horizon,
        fence="horizon_only_non_postgres",
        computed_at=clock,
    )


# --- shaping -------------------------------------------------------------------


def _strip_contact(value: Any, names: frozenset[str]) -> Any:
    """Remove contact fields at ANY depth, in mappings inside lists inside mappings."""
    if isinstance(value, Mapping):
        return {
            key: _strip_contact(item, names)
            for key, item in value.items()
            if key not in names
        }
    if isinstance(value, list | tuple):
        return [_strip_contact(item, names) for item in value]
    return value


def _shape(
    declaration: ResourceDeclaration, principal: MachinePrincipal, row: Any
) -> Mapping[str, Any]:
    record = dict(declaration.serialize(row))
    contact = declaration.contact_fields
    scope = declaration.scopes.contact_read
    if contact and not (scope is not None and principal.has_scope(scope)):
        record = _strip_contact(record, contact)
    return record


def _file_scope(declaration: ResourceDeclaration, principal: MachinePrincipal) -> bool:
    scope = declaration.scopes.file_read
    return scope is not None and principal.has_scope(scope)


def _item(
    db: Session,
    declaration: ResourceDeclaration,
    principal: MachinePrincipal,
    row: Any,
) -> ChangeItem:
    record_id = str(getattr(row, declaration.id_column))
    version = int(getattr(row, declaration.version_column))
    updated_at = _utc(getattr(row, declaration.updated_at_column))
    deleted_at = (
        getattr(row, declaration.deleted_at_column)
        if declaration.deleted_at_column
        else None
    )
    if deleted_at is not None:
        return ChangeItem(
            id=record_id,
            version=version,
            updated_at=updated_at,
            record=None,
            tombstone=Tombstone(
                id=record_id,
                version=version,
                deleted_at=_utc(deleted_at),
                updated_at=updated_at,
            ),
        )
    record = _shape(declaration, principal, row)
    if declaration.files is not None and _file_scope(declaration, principal):
        record = dict(record)
        record["files"] = [
            {"id": f.id, "name": f.name, "size": f.size, "sha256": f.sha256}
            for f in declaration.files(db, principal, row)
        ]
    return ChangeItem(
        id=record_id,
        version=version,
        updated_at=updated_at,
        record=record,
        tombstone=None,
    )


def _coerce_id(declaration: ResourceDeclaration, text: str) -> Any:
    python_type = declaration.column(declaration.id_column).type.python_type
    try:
        return python_type(text)
    except (ValueError, TypeError):
        raise InvalidCursorError("cursor is not valid for this resource") from None


def _rows_for(
    db: Session, declaration: ResourceDeclaration, principal: MachinePrincipal
) -> Any:
    if declaration.rows_for is None:
        return sa.true()
    return declaration.rows_for(db, principal)


def _tenant_filter(
    declaration: ResourceDeclaration, principal: MachinePrincipal
) -> Any:
    if declaration.tenant_id_column is None:
        return sa.true()
    return declaration.column(declaration.tenant_id_column) == principal.tenant_id


# --- changes feed -------------------------------------------------------------


def changes_page(
    db: Session,
    declaration: ResourceDeclaration,
    *,
    principal: MachinePrincipal,
    after: str | None = None,
    since: datetime | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    now: datetime | None = None,
) -> ChangesPage:
    """One page of changes strictly after ``after``, settled rows only.

    ``after=None`` starts from the beginning. ``since`` starts at an instant
    instead (``updated_at >= since``) and is the RE-READ path (B4): a receiver
    whose period summary does not match re-reads the window from its start with
    ``since=window_from`` and de-duplicates on ``(id, version)``. ``after`` and
    ``since`` are mutually exclusive.
    """
    require_read(principal, declaration)
    check_session_tenant(db, principal)
    if after is not None and since is not None:
        raise BadRequestError("after and since are mutually exclusive")
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise BadRequestError(f"limit must be between 1 and {MAX_PAGE_SIZE}")

    updated = declaration.column(declaration.updated_at_column)
    ident = declaration.column(declaration.id_column)
    bound = settle_bound(db, declaration, now=now)

    stmt = sa.select(declaration.model).where(
        updated < bound.horizon,
        _tenant_filter(declaration, principal),
        _rows_for(db, declaration, principal),
    )
    if since is not None:
        stmt = stmt.where(updated >= _utc(since))
    if after is not None:
        position, raw_id = decode_cursor(declaration.name, after)
        record_id = _coerce_id(declaration, raw_id)
        stmt = stmt.where(
            sa.or_(updated > position, sa.and_(updated == position, ident > record_id))
        )
    rows = list(
        db.execute(stmt.order_by(updated, ident).limit(limit + 1)).scalars().all()
    )
    has_more = len(rows) > limit
    items = tuple(_item(db, declaration, principal, row) for row in rows[:limit])
    next_cursor = (
        encode_cursor(declaration.name, items[-1].updated_at, items[-1].id)
        if items
        else after
    )
    return ChangesPage(
        items=items,
        next_cursor=next_cursor,
        has_more=has_more,
        horizon=bound.horizon,
        fence=bound.fence,
    )


# --- completeness summary -----------------------------------------------------


def read_sent_file(
    db: Session,
    declaration: ResourceDeclaration,
    *,
    principal: MachinePrincipal,
    record_id: str,
    file_id: str,
) -> tuple[bytes, str]:
    """``(bytes, sha256)`` of one file a record names now.

    The record is found as the list finds it: the company of the key and
    ``rows_for``. "Gone" (410) is said of a record or file that isn't there, so
    that it is never confused with a list that isn't offered (404).
    """
    require_read(principal, declaration)
    check_session_tenant(db, principal)
    if declaration.files is None or declaration.file_bytes is None:
        raise ResourceGoneError("there is no such file")
    if not _file_scope(declaration, principal):
        raise ForbiddenError(
            f"machine credential {principal.label!r} does not carry scope "
            f"{declaration.scopes.file_read!r}"
        )
    try:
        ident = _coerce_id(declaration, record_id)
    except InvalidCursorError:
        raise ResourceGoneError("there is no such file") from None
    query = sa.select(declaration.model).where(
        declaration.column(declaration.id_column) == ident,
        _tenant_filter(declaration, principal),
        _rows_for(db, declaration, principal),
    )
    if declaration.deleted_at_column:
        query = query.where(declaration.column(declaration.deleted_at_column).is_(None))
    row = db.execute(query).scalars().first()
    named = () if row is None else tuple(declaration.files(db, principal, row))
    found = next((f for f in named if f.id == file_id), None)
    if found is None:
        raise ResourceGoneError("there is no such file")
    if found.size > MAX_SENT_FILE_BYTES:
        raise FileTooLargeError("the file is too large to send")
    content = bytearray()
    for chunk in declaration.file_bytes(db, principal, row, file_id):
        content += chunk
        if len(content) > found.size:
            break
    checksum = hashlib.sha256(content).hexdigest()
    if len(content) != found.size or checksum != found.sha256:
        raise ResourceUnavailableError("the stored file does not match its record")
    return bytes(content), checksum


def digest_pairs(pairs: Iterable[tuple[object, int]]) -> tuple[int, str]:
    """``(count, digest)`` over ``(id, version)`` pairs, order independent."""
    lines = sorted(f"{record_id}:{int(version)}" for record_id, version in pairs)
    return len(lines), hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ResourceSummary:
    resource: str
    window_from: datetime
    #: The window end actually summarised: the requested end, or the horizon.
    window_to: datetime
    count: int
    #: sha256 over the sorted ``id:version`` lines in the window.
    digest: str
    #: False when the window was cut at the horizon; a receiver must not close
    #: the period on an unsettled summary.
    settled: bool
    #: The database clock when the summary was computed. A period closes only on
    #: a summary computed at close time, never a cached one.
    computed_at: datetime
    fence: str
    #: Ids this caller is not sent any more; not counted.
    left_out: tuple[str, ...] = ()

    @property
    def reread_since(self) -> datetime:
        """Pass to ``changes_page(since=...)`` to re-read this window on a mismatch."""
        return self.window_from

    def as_dict(self) -> dict[str, Any]:
        return {
            "resource": self.resource,
            "from": _iso(self.window_from),
            "to": _iso(self.window_to),
            "count": self.count,
            "digest": self.digest,
            "settled": self.settled,
            "computed_at": _iso(self.computed_at),
            "fence": self.fence,
            **({"left_out": list(self.left_out)} if self.left_out else {}),
        }


def verify_period(
    summary: ResourceSummary, local_pairs: Iterable[tuple[object, int]]
) -> bool:
    """True only if the summary is settled and matches the receiver's own pairs.

    The receiver builds ``local_pairs`` from what it holds for the same window at
    the moment it asks to close; on ``False`` it re-reads the window with
    ``changes_page(since=summary.reread_since)`` and checks again.
    """
    if not summary.settled:
        return False
    gone = frozenset(summary.left_out)
    count, digest = digest_pairs(
        (ident, version) for ident, version in local_pairs if str(ident) not in gone
    )
    return count == summary.count and hmac.compare_digest(digest, summary.digest)


def summarize(
    db: Session,
    declaration: ResourceDeclaration,
    *,
    principal: MachinePrincipal,
    window_from: datetime,
    window_to: datetime,
    now: datetime | None = None,
) -> ResourceSummary:
    """Count and digest ``(id, version)`` for ``[window_from, window_to)``.

    Tombstones are rows and are counted, so a void changes the digest. The window
    is bounded by ``declaration.max_summary_window`` (B12).
    """
    require_read(principal, declaration)
    check_session_tenant(db, principal)
    start, end = _utc(window_from), _utc(window_to)
    if end <= start:
        raise BadRequestError("window_to must be after window_from")
    if end - start > declaration.max_summary_window:
        raise BadRequestError(
            f"window exceeds the maximum of {declaration.max_summary_window}"
        )
    bound = settle_bound(db, declaration, now=now)
    effective_end = min(end, bound.horizon)

    updated = declaration.column(declaration.updated_at_column)
    ident = declaration.column(declaration.id_column)
    version = declaration.column(declaration.version_column)
    pairs = db.execute(
        sa.select(ident, version).where(
            updated >= start,
            updated < effective_end,
            _tenant_filter(declaration, principal),
            _rows_for(db, declaration, principal),
        )
    ).all()
    count, digest = digest_pairs((row[0], row[1]) for row in pairs)
    gone = None
    if declaration.left_out is not None:
        gone = declaration.left_out(db, principal)
    return ResourceSummary(
        resource=declaration.name,
        window_from=start,
        window_to=effective_end,
        count=count,
        digest=digest,
        settled=effective_end >= end,
        computed_at=bound.computed_at,
        fence=bound.fence,
        left_out=()
        if gone is None
        else tuple(sorted(str(found) for found in db.execute(gone).scalars())),
    )


# --- the addresses ------------------------------------------------------------

#: What a published answer says of itself, and how a reader sends its key. One
#: format between applications; the reader refuses an answer without the three.
KEY_HEADER: Final = "X-Api-Key"
SOURCE_HEADER: Final = "X-Dotmac-Application"
RESOURCE_HEADER: Final = "X-Dotmac-Resource"
FORMAT_HEADER: Final = "X-Dotmac-Feed-Format"
FIELDS_HEADER: Final = "X-Dotmac-Fields"
#: Changes when the publisher was restored; its reader then stops.
RESTORE_HEADER: Final = "X-Dotmac-Restore"
#: The SHA-256 of a file sent with a record.
CHECKSUM_HEADER: Final = "X-Dotmac-Sha256"
#: The largest file that leaves with a record.
MAX_SENT_FILE_BYTES: Final = 20 * 1024 * 1024
FEED_FORMAT: Final = "1"


def feed_path(resource: str) -> str:
    """Where a resource's list of changes is."""
    return f"/api/v1/{resource}/changes"


def file_path(resource: str, record_id: str, file_id: str) -> str:
    """Where one file of a record is."""
    return f"/api/v1/{resource}/{record_id}/files/{file_id}"


def open_fields(columns: Iterable[Any]) -> frozenset[str]:
    """The fields a definition opens for copying: marked for the API, not
    private, and asking no right of their own. A right is never given away by a
    setting."""
    from dotmac_kernel.datasets import Use

    return frozenset(
        c.name
        for c in columns
        if c.uses and c.uses & Use.API and not c.private and c.permission is None
    )


#: A stronger answer than ``app_keys.feed_state`` to "which restore mark, and is
#: publishing stopped", from a module that keeps the confirmed mark.
_FEED_MARK: list[Callable[[Session, MachinePrincipal], tuple[str, bool]]] = []


def bind_feed_mark(
    mark: Callable[[Session, MachinePrincipal], tuple[str, bool]],
) -> None:
    _FEED_MARK[:] = [mark]


def _require_whole(declaration: ResourceDeclaration, fields: object) -> None:
    """A sealed record goes out whole, to everybody: with a word left out its
    checksum is wrong for every reader (D-2477)."""
    if not isinstance(fields, frozenset):
        raise ValueError(
            f"{declaration.name}: a record with a checksum has one list of fields, "
            "the same for every caller"
        )
    if left_out := (declaration.sealed | {"checksum"}) - fields:
        raise ValueError(
            f"{declaration.name}: the checksum covers what the list does not "
            f"publish: {', '.join(sorted(left_out))}"
        )


def publish_router(
    declaration: ResourceDeclaration,
    *,
    fields: Callable[[Session, MachinePrincipal], frozenset[str] | None]
    | frozenset[str],
    mark: Callable[[Session, MachinePrincipal], tuple[str, bool]] | None = None,
) -> Any:
    """The list of changes, the summary and the health of one resource.

    ``mark`` gives the restore mark and whether publishing is stopped because a
    restore has not been confirmed; while it is, only health answers. Without
    one the bound mark is used (``bind_feed_mark``), and where none is bound
    ``app_keys.feed_state``, so no list goes out without a mark.

    ``fields`` says which fields this caller is offered now; ``None`` answers as
    if the resource did not exist. Nothing else of a record is sent. Fields that
    are the same for every caller are given as they are; a ``sealed`` record's
    must be, and hold all the checksum covers, or this raises ``ValueError``.
    """
    from fastapi import APIRouter, Depends, HTTPException
    from fastapi.responses import JSONResponse, Response

    from dotmac_kernel.deps import get_db
    from dotmac_kernel.source_applications import active_host_application

    if declaration.sealed:
        _require_whole(declaration, fields)
    router = APIRouter()
    admitted = declaration.read_dependency()

    def chosen_for(db: Session, principal: MachinePrincipal) -> frozenset[str] | None:
        return fields if isinstance(fields, frozenset) else fields(db, principal)

    def state(db: Session, principal: MachinePrincipal) -> tuple[str, bool]:
        from dotmac_kernel import app_keys  # it declares what imports this

        found = mark or next(iter(_FEED_MARK), None)
        return app_keys.feed_state(db) if found is None else found(db, principal)

    def offered(db: Session, principal: MachinePrincipal) -> frozenset[str]:
        found = chosen_for(db, principal)
        if found is None:
            raise HTTPException(404, "Not available")
        if state(db, principal)[1]:
            raise HTTPException(503, "Restored: not confirmed yet")
        return found

    def named(body: dict[str, Any], chosen: frozenset[str], restore: str) -> Any:
        return JSONResponse(
            body,
            headers={
                SOURCE_HEADER: active_host_application(),
                RESOURCE_HEADER: declaration.name,
                FORMAT_HEADER: FEED_FORMAT,
                FIELDS_HEADER: ",".join(sorted(chosen)),
                RESTORE_HEADER: restore,
                "Cache-Control": "no-store",
            },
        )

    def changes(
        after: str | None = None,
        since: datetime | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        db: Session = Depends(get_db),
        principal: MachinePrincipal = Depends(admitted),
    ) -> Any:
        chosen = offered(db, principal)
        page = changes_page(
            db,
            declaration,
            principal=principal,
            after=after,
            since=since,
            limit=limit,
        ).as_dict()
        if declaration.files is not None and _file_scope(declaration, principal):
            # said in the fields header too, so that a key given the scope later
            # takes records in again
            chosen = chosen | {"files"}
        for item in page["items"]:
            if "record" in item:
                item["record"] = {
                    k: v for k, v in item["record"].items() if k in chosen
                }
        return named(page, chosen, state(db, principal)[0])

    def summary(
        window_from: datetime,
        window_to: datetime,
        db: Session = Depends(get_db),
        principal: MachinePrincipal = Depends(admitted),
    ) -> Any:
        chosen = offered(db, principal)
        found = summarize(
            db,
            declaration,
            principal=principal,
            window_from=window_from,
            window_to=window_to,
        )
        return named(found.as_dict(), chosen, state(db, principal)[0])

    def health(
        db: Session = Depends(get_db),
        principal: MachinePrincipal = Depends(admitted),
    ) -> Any:
        if chosen_for(db, principal) is None:
            raise HTTPException(404, "Not available")
        restore, stopped = state(db, principal)
        return {
            "application": active_host_application(),
            "resource": declaration.name,
            "format": FEED_FORMAT,
            "restore": restore,
            "stopped": stopped,
        }

    # no file scope, no file address
    sender = (
        admitted
        if declaration.scopes.file_read is None
        else require_machine_scope(declaration.scopes.file_read)
    )

    def sent_file(
        record_id: str,
        file_id: str,
        db: Session = Depends(get_db),
        principal: MachinePrincipal = Depends(sender),
    ) -> Any:
        offered(db, principal)
        try:
            content, checksum = read_sent_file(
                db,
                declaration,
                principal=principal,
                record_id=record_id,
                file_id=file_id,
            )
        except ResourceGoneError as exc:
            raise HTTPException(410, str(exc)) from None
        except FileTooLargeError as exc:
            raise HTTPException(413, str(exc)) from None
        except ResourceUnavailableError:
            # named by the list and not to be had now: never "gone"
            raise HTTPException(503, "the file is not available now") from None
        headers = {
            SOURCE_HEADER: active_host_application(),
            RESOURCE_HEADER: declaration.name,
            FORMAT_HEADER: FEED_FORMAT,
            CHECKSUM_HEADER: checksum,
            "Cache-Control": "no-store",
            "Content-Disposition": "attachment",
            "X-Content-Type-Options": "nosniff",
        }
        return Response(content, media_type="application/octet-stream", headers=headers)

    # read at composing: each must be a declared right (``app_factory``)
    changes.__dict__["__dotmac_list_scopes__"] = tuple(
        s
        for s in (
            declaration.scopes.read,
            declaration.scopes.contact_read,
            declaration.scopes.file_read,
        )
        if s
    )
    changes.__dict__["__dotmac_list__"] = (
        declaration.name,
        _tells_apart(declaration),
    )
    if declaration.files is not None:
        router.add_api_route(
            file_path(declaration.name, "{record_id}", "{file_id}"),
            sent_file,
            methods=["GET"],
        )
    router.add_api_route(feed_path(declaration.name), changes, methods=["GET"])
    router.add_api_route(f"/api/v1/{declaration.name}/health", health, methods=["GET"])
    router.add_api_route(
        f"/api/v1/{declaration.name}/summary", summary, methods=["GET"]
    )
    return router


__all__ = [
    "bind_feed_mark",
    "CHECKSUM_HEADER",
    "MAX_SENT_FILE_BYTES",
    "FileTooLargeError",
    "ResourceGoneError",
    "SentFile",
    "file_path",
    "read_sent_file",
    "CURSOR_VERSION",
    "FEED_FORMAT",
    "FIELDS_HEADER",
    "FORMAT_HEADER",
    "KEY_HEADER",
    "RESOURCE_HEADER",
    "RESTORE_HEADER",
    "SOURCE_HEADER",
    "feed_path",
    "open_fields",
    "publish_router",
    "ChangeItem",
    "ChangesPage",
    "DEFAULT_MAX_SUMMARY_WINDOW",
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_SETTLE_HORIZON",
    "InvalidCursorError",
    "MAX_PAGE_SIZE",
    "MIN_SETTLE_HORIZON",
    "ResourceDeclaration",
    "ResourceScopes",
    "ResourceSummary",
    "ResourceUnavailableError",
    "SettleBound",
    "Tombstone",
    "UnseenSessionsPolicy",
    "changes_page",
    "check_session_tenant",
    "decode_cursor",
    "digest_pairs",
    "drop_stamping_trigger_ddl",
    "encode_cursor",
    "require_read",
    "require_read_committed",
    "settle_bound",
    "stamping_trigger_ddl",
    "stamping_trigger_installed",
    "summarize",
    "verify_period",
]

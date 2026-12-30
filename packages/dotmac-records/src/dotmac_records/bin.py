"""The shared recycle bin (ADR-0049, amendment of 2026-12-22).

PostgreSQL hides deleted rows (`dotmac_kernel.recycle_bin`); this is the only
code that opens that policy. Records keeps the list of what is in the bin and
decides when a delete may happen and when it becomes permanent. The module that
owns a record hides, restores and empties it through its `RecordHandler`, and
stays the only writer of its own tables. Every command works in the caller's
transaction and changes everything or nothing (the daily job saves each removal
by itself, `remove_due_saving_each`). Audit lines carry ids and
counts, never names.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from dotmac_kernel._in_use import still_used
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    Ask,
    ExtensionPoint,
    Partner,
    active_contributions,
)
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.person_now import person_now
from dotmac_kernel.point_calls import wrapped
from dotmac_kernel.record_versions import require_same, stamp
from dotmac_kernel.recycle_bin import (
    HIDDEN_REASON,
    DeletePreview,
    RecordHandler,
    RecordTypeSpec,
    RemovalBlocked,
    RestoreConflict,
    check_record_types,
    deleted_visible,
    load,
    lock_live,
    marked_rows,
    pointing_at,
    remove_record,
    require_hiding,
)
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import String, Uuid, any_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_records.comments import forget_comments
from dotmac_records.contracts import RecordsError
from dotmac_records.models import BinEntry, BinSetting, BinTypeSetting, Record
from dotmac_records.own_fields import forget_fields
from dotmac_records.service import FINAL_STATES, _active_hold_count

logger = logging.getLogger(__name__)

RECORD_TYPE_POINT: Final = "records.record_type"
#: A module that keeps a reference to records of a type and needs them to stay.
REFERENCE_POINT: Final = "records.record_reference"
DELETE_ACTION: Final = "records.bin.delete"
RESTORE_ACTION: Final = "records.bin.restore"
REMOVE_ACTION: Final = "records.bin.remove"
SETTINGS_ACTION: Final = "records.bin.settings_changed"
AUDIT_ACTIONS: Final = (
    DELETE_ACTION,
    RESTORE_ACTION,
    REMOVE_ACTION,
    SETTINGS_ACTION,
)
MAX_DAYS: Final = 3650
DEFAULT_REMOVAL_LIMIT: Final = 100
MAX_REMOVAL_LIMIT: Final = 10_000


#: What the bin's page shows of what a handler gives: how much went, "On hold".
_SHOWN: Final = "asker:records.bin_entry"
#: `_handler` keeps these words around the object an entry names by path.
#: `parts` is also asked while the page is read: said once, as the stricter.
#: `find` and `export` are asked by nobody.
RECORD_TYPES: Final = ExtensionPoint(
    RECORD_TYPE_POINT,
    RecordTypeSpec,
    on_install=check_record_types,
    asks=(
        Ask("preview", when="save", shown=_SHOWN),
        Ask("delete", when="save", writes=True, shown="nothing"),
        Ask(
            "restore",
            when="save",
            writes=True,
            refusals=(RestoreConflict,),
            shown="nothing",
        ),
        Ask("parts", when="save", shown=_SHOWN),
        Ask(
            "remove",
            when="save",
            writes=True,
            refusals=(RemovalBlocked,),
            shown="nothing",
        ),
    ),
)


class BinError(RecordsError):
    """A recycle bin command was refused."""


class BinUnknownType(BinError):
    pass


class BinSwitchedOff(BinError):
    pass


class BinRefused(BinError):
    """The owning module says this record may not be deleted."""


class BinAlreadyThere(BinError):
    pass


class BinNotFound(BinError):
    pass


class BinHeld(BinError):
    """A records hold covers the item, so it may not be removed yet."""


@dataclass(frozen=True, slots=True)
class TypeSetting:
    spec: RecordTypeSpec
    can_delete: bool
    days: int


@dataclass(frozen=True, slots=True)
class Deletion:
    entry_id: uuid.UUID
    #: True when the type keeps nothing in the bin and the record is gone.
    removed: bool


@dataclass(frozen=True, slots=True)
class RemovalRun:
    removed: int = 0
    held: int = 0
    failed: int = 0
    unavailable: int = 0


def record_types() -> dict[str, RecordTypeSpec]:
    """The record types of the enabled modules."""
    return {
        entry.code: entry
        for entry in active_contributions(RECORD_TYPE_POINT)
        if isinstance(entry, RecordTypeSpec)
    }


def _spec(code: str) -> RecordTypeSpec:
    spec = record_types().get(code)
    if spec is None:
        raise BinUnknownType(f"no enabled module keeps {code!r} in the bin")
    return spec


def _handler(spec: RecordTypeSpec) -> RecordHandler:
    named = Partner(spec.code, load(spec.handler))
    handler: RecordHandler = wrapped(RECORD_TYPES, named).target
    return handler


def _models(spec: RecordTypeSpec) -> list[type[Any]]:
    return [load(path) for path in spec.models]


def _require_storage(db: Session, specs: Iterable[RecordTypeSpec]) -> None:
    """No bin command runs where the database would not hide what it deletes."""
    specs = list(specs)
    require_hiding(
        db,
        [model for spec in specs for model in _models(spec)],
        [
            (_models(spec)[0], load(child.model), child.column)
            for spec in specs
            for child in spec.children
        ],
    )


def removal_limit(db: Session, *, tenant_id: uuid.UUID) -> int:
    """How many entries one daily run removes at most."""
    value = db.scalar(
        select(BinSetting.removal_limit).where(BinSetting.tenant_id == tenant_id)
    )
    return DEFAULT_REMOVAL_LIMIT if value is None else value


def limit_stamp(limit: int) -> str:
    """What the daily limit's form drew."""
    return stamp({"removal_limit": limit})


def setting_stamp(can_delete: bool, days: int) -> str:
    """What one kind's form drew."""
    return stamp({"can_delete": can_delete, "days": days})


def set_removal_limit(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    actor_id: uuid.UUID,
    seen: str | None = None,
) -> None:
    """``seen``: the stamp of the form it was typed in; an older one is refused."""
    if type(limit) is not int or not 1 <= limit <= MAX_REMOVAL_LIMIT:
        raise BinError(f"records removed per run is 1 to {MAX_REMOVAL_LIMIT}")
    with conflict_savepoint(db):
        row = db.scalar(
            select(BinSetting)
            .where(BinSetting.tenant_id == tenant_id)
            .with_for_update()
        )
        if seen is not None:
            held = DEFAULT_REMOVAL_LIMIT if row is None else row.removal_limit
            require_same(limit_stamp(held), seen)
        if row is None:
            db.add(BinSetting(tenant_id=tenant_id, removal_limit=limit))
        else:
            row.removal_limit = limit
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_party_id=actor_id,
            actor_type="user",
            actor_id=str(actor_id),
            action=SETTINGS_ACTION,
            entity_type="records.bin",
            details={"removal_limit": limit},
        )
        db.flush()


def type_setting(db: Session, *, tenant_id: uuid.UUID, code: str) -> TypeSetting:
    spec = _spec(code)
    row = db.scalar(
        select(BinTypeSetting).where(
            BinTypeSetting.tenant_id == tenant_id,
            BinTypeSetting.record_type == code,
        )
    )
    if row is None:
        return TypeSetting(spec, True, spec.default_days)
    return TypeSetting(spec, row.can_delete, row.days)


def set_type_setting(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    code: str,
    can_delete: bool,
    days: int,
    actor_id: uuid.UUID,
    seen: str | None = None,
) -> None:
    """Applies to later deletes; entries already in the bin keep their date.
    ``seen``: the stamp of the form it was typed in; an older one is refused."""
    spec = _spec(code)
    if type(days) is not int or not 0 <= days <= MAX_DAYS:
        raise BinError(f"days in the bin is 0 to {MAX_DAYS}")
    with conflict_savepoint(db):
        row = db.scalar(
            select(BinTypeSetting)
            .where(
                BinTypeSetting.tenant_id == tenant_id,
                BinTypeSetting.record_type == code,
            )
            .with_for_update()
        )
        if seen is not None:
            held = (
                (True, spec.default_days) if row is None else (row.can_delete, row.days)
            )
            require_same(setting_stamp(*held), seen)
        if row is None:
            db.add(
                BinTypeSetting(
                    tenant_id=tenant_id,
                    record_type=code,
                    can_delete=can_delete,
                    days=days,
                )
            )
        else:
            row.can_delete, row.days = can_delete, days
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_party_id=actor_id,
            actor_type="user",
            actor_id=str(actor_id),
            action=SETTINGS_ACTION,
            entity_type=code,
            details={"can_delete": can_delete, "days": days},
        )
        db.flush()


def preview_delete(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    code: str,
    record_id: uuid.UUID,
    actor_id: uuid.UUID | None = None,
) -> DeletePreview:
    setting = type_setting(db, tenant_id=tenant_id, code=code)
    if not setting.can_delete:
        return DeletePreview(refused="Deleting is switched off for this type.")
    preview = _handler(setting.spec).preview(db, TenantScope(tenant_id), record_id)
    return _asked(db, tenant_id, setting.spec, record_id, preview, actor_id)


def _asked(
    db: Session,
    tenant_id: uuid.UUID,
    spec: RecordTypeSpec,
    record_id: uuid.UUID,
    preview: DeletePreview,
    actor_id: uuid.UUID | None,
) -> DeletePreview:
    """The handler's preview, refused and naming them where others still point
    at the record."""
    if preview.refused is not None:
        return preview
    viewer = None
    if actor_id is not None:
        person = person_now(db, tenant_id, actor_id, STAFF)
        rights = frozenset() if person is None else frozenset(person.permissions)
        every = person is not None and person.all_permissions
        viewer = Viewer(actor_id, lambda c: every or c in rights, STAFF, db=db)
    used = pointing_at(db, tenant_id, spec, record_id, viewer)
    if not used:
        return preview
    named = tuple(line for line in used if line != HIDDEN_REASON)
    return DeletePreview(
        goes=preview.goes,
        stays=(*preview.stays, *named),
        refused=still_used([f"{line.label} ({line.count})" for line in named]),
    )


#: Who an entry names when no person deleted it.
NOBODY = uuid.UUID(int=0)


def delete_record(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    code: str,
    record_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    now: datetime,
) -> Deletion:
    """Move one record, with what goes alongside it, to the bin. The caller
    has checked the right of its own press.

    ``actor_id=None``: removed by a rule of the module that owns the record,
    not by a person. The audit says the system did it."""
    setting = type_setting(db, tenant_id=tenant_id, code=code)
    if not setting.can_delete:
        raise BinSwitchedOff(f"deleting is switched off for {code}")
    _require_storage(db, [setting.spec])
    scope = TenantScope(tenant_id)
    handler = _handler(setting.spec)
    entry_id = uuid.uuid4()
    try:
        with conflict_savepoint(db):
            # Locked first: a child being added finishes before it is marked.
            if not lock_live(db, scope, _models(setting.spec)[0], record_id):
                raise BinNotFound("that record does not exist or is in the bin")
            preview = _asked(
                db,
                tenant_id,
                setting.spec,
                record_id,
                handler.preview(db, scope, record_id),
                actor_id,
            )
            if preview.refused is not None:
                raise BinRefused(preview.refused)
            entry = _open_entry(
                db,
                BinEntry(
                    id=entry_id,
                    tenant_id=tenant_id,
                    record_type=code,
                    record_id=record_id,
                    item_count=1 + sum(line.count for line in preview.goes),
                    deleted_by=NOBODY if actor_id is None else actor_id,
                    deleted_at=now,
                    remove_after=now + timedelta(days=setting.days),
                ),
                setting.days,
            )
            with deleted_visible(db):
                handler.delete(db, scope, record_id, entry_id, now)
            _audit(db, entry, DELETE_ACTION, actor_id)
    except IntegrityError as error:
        raise BinAlreadyThere("this record is already in the bin") from error
    removed = False
    if setting.days == 0 and not _entry_held(db, entry, setting.spec):
        remove_now(
            db, tenant_id=tenant_id, entry_id=entry_id, actor_id=actor_id or NOBODY
        )
        removed = True
    return Deletion(entry_id, removed)


def _in_database(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _open_entry(db: Session, entry: BinEntry, days: int) -> BinEntry:
    """Write the entry. On PostgreSQL only the database's function can, and it
    stamps the dates itself."""
    if not _in_database(db):
        db.add(entry)
        db.flush()
        return entry
    db.execute(
        select(
            func.mod_records.open_bin_entry(
                entry.tenant_id,
                entry.id,
                entry.record_type,
                entry.record_id,
                entry.item_count,
                entry.deleted_by,
                days,
                entry.deleted_at,
            )
        )
    )
    found = _locked(db, entry.tenant_id, entry.id)
    assert found is not None
    return found


def _locked(
    db: Session, tenant_id: uuid.UUID, entry_id: uuid.UUID, *, skip: bool = False
) -> BinEntry | None:
    """The entry under a row lock, so a restore and a removal cannot both win."""
    return db.scalar(
        select(BinEntry)
        .where(BinEntry.tenant_id == tenant_id, BinEntry.id == entry_id)
        .with_for_update(skip_locked=skip)
        .execution_options(populate_existing=True)
    )


def restore_entry(
    db: Session, *, tenant_id: uuid.UUID, entry_id: uuid.UUID, actor_id: uuid.UUID
) -> None:
    """Bring back everything one delete took. Raises
    `dotmac_kernel.recycle_bin.RestoreConflict` and changes nothing when a
    value has been taken since."""
    with conflict_savepoint(db):
        entry = _locked(db, tenant_id, entry_id)
        if entry is None:
            raise BinNotFound("that item is no longer in the bin")
        spec = _spec(entry.record_type)
        _require_storage(db, [spec])
        with deleted_visible(db):
            _handler(spec).restore(db, TenantScope(tenant_id), entry_id)
        _audit(db, entry, RESTORE_ACTION, actor_id)
        db.delete(entry)
        db.flush()


def _covered(db: Session, entry: BinEntry, spec: RecordTypeSpec) -> set[uuid.UUID]:
    """The id of every part of an entry: the record, the rows one delete
    marked, the rows of its child tables and what the module keeps elsewhere."""
    scope = TenantScope(entry.tenant_id)
    head, *others = _models(spec)
    ids = {entry.record_id}
    with deleted_visible(db):
        for model in others:
            ids.update(
                db.scalars(
                    select(model.id).where(
                        model.tenant_id == scope.tenant_id,
                        model.bin_entry_id == entry.id,
                    )
                )
            )
        for child in spec.children:
            model = load(child.model)
            ids.update(
                db.scalars(
                    select(model.id).where(
                        model.tenant_id == scope.tenant_id,
                        getattr(model, child.column) == entry.record_id,
                    )
                )
            )
        ids.update(_handler(spec).parts(db, scope, entry.record_id))
    return ids


def held(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    ids: Iterable[uuid.UUID],
    lock: bool = True,
) -> bool:
    """Whether records must keep any of these ids.

    A declared record names an id when its source id contains it, so
    ``<id>``, ``contact:<id>`` and longer forms all count: this can hold back
    too much, never too little. Such a record keeps it while a hold covers
    it. A declared record whose file (``file_id``) is one of the ids keeps it
    until that record reaches a final state, held or not: removal deletes the
    bytes. ``lock`` makes a hold being placed on one of those records wait; a
    page that only shows the state passes False."""
    found_ids = set(ids)
    patterns = [f"%{form}%" for found in found_ids for form in (str(found), found.hex)]
    if not patterns:
        return False
    # LIKE ANY, not one regular expression: PostgreSQL refuses a very large one.
    statement = select(Record).where(
        Record.tenant_id == tenant_id,
        or_(
            func.lower(Record.source_id).like(any_(literal(patterns, ARRAY(String)))),
            Record.file_id == any_(literal(list(found_ids), ARRAY(Uuid))),
        ),
    )
    declared = db.scalars(statement.with_for_update() if lock else statement)
    return any(
        (record.file_id in found_ids and record.state not in FINAL_STATES)
        or _active_hold_count(db, tenant_id, record)
        for record in declared
    )


def _entry_held(
    db: Session, entry: BinEntry, spec: RecordTypeSpec, *, lock: bool = True
) -> bool:
    # a hold on people can't be told apart from what an entry is about
    return removal_held(db, entry.tenant_id) or held(
        db, tenant_id=entry.tenant_id, ids=_covered(db, entry, spec), lock=lock
    )


def held_entries(db: Session, entries: Iterable[BinEntry]) -> set[uuid.UUID]:
    """The entries a hold keeps, for a page that shows them. Locks nothing."""
    types = record_types()
    result: set[uuid.UUID] = set()
    # Read before `deleted_visible` expires loaded rows.
    for entry in list(entries):
        spec = types.get(entry.record_type)
        if spec is not None and _entry_held(db, entry, spec, lock=False):
            result.add(entry.id)
    return result


@dataclass(frozen=True, slots=True)
class RecordReference:
    """What a module declares when a record it points to must not be removed
    yet. A module that declares none shows the reference as removed."""

    #: This declaration's own name, e.g. ``work_orders.ticket``.
    code: str
    record_type: str
    #: ``package.module:callable(db, scope, record_ids) -> str | None``; the
    #: text says why the record stays.
    blocks: str


def _refuse_if_needed(
    db: Session, scope: TenantScope, spec: RecordTypeSpec, ids: Any
) -> None:
    for declared in active_contributions(REFERENCE_POINT):
        if (
            not isinstance(declared, RecordReference)
            or declared.record_type != spec.code
        ):
            continue
        reason = load(declared.blocks)(db, scope, ids)
        if reason:
            raise RemovalBlocked(reason)


def _remove(db: Session, entry: BinEntry, actor_id: uuid.UUID | None) -> None:
    spec = _spec(entry.record_type)
    _require_storage(db, [spec])
    scope = TenantScope(entry.tenant_id)
    in_database = _in_database(db)
    try:
        with deleted_visible(db):
            handler = _handler(spec)
            _refuse_if_needed(db, scope, spec, _covered(db, entry, spec))
            # what people wrote beside the records that go, in the same save
            gone = [entry.record_id]
            for model in _models(spec):
                found = marked_rows(scope, model, entry.id).with_only_columns(model.id)
                gone += list(db.scalars(found).all())
            forget_comments(db, entry.tenant_id, gone)
            forget_fields(db, entry.tenant_id, gone)
            handler.remove(db, scope, entry.id)
            if in_database:
                # The database deletes the record and its rows and writes the
                # audit line.
                remove_record(db, scope, _models(spec)[0], entry.record_id)
            for model in _models(spec):
                left = db.scalars(
                    marked_rows(scope, model, entry.id).with_only_columns(model.id)
                ).all()
                if left and in_database:
                    raise RuntimeError(f"{spec.code} does not declare what goes")
                for record_id in left:
                    remove_record(db, scope, model, record_id)
    except RemovalBlocked as refusal:
        raise BinHeld(str(refusal)) from refusal
    if not in_database:
        _audit(db, entry, REMOVE_ACTION, actor_id)
    db.delete(entry)
    db.flush()


def remove_now(
    db: Session, *, tenant_id: uuid.UUID, entry_id: uuid.UUID, actor_id: uuid.UUID
) -> None:
    """Remove for good. The caller has checked ``records.bin.remove_now``."""
    with conflict_savepoint(db):
        entry = _locked(db, tenant_id, entry_id)
        if entry is None:
            raise BinNotFound("that item is no longer in the bin")
        if _entry_held(db, entry, _spec(entry.record_type)):
            raise BinHeld("a hold covers this item")
        if _in_database(db):
            db.execute(
                select(func.mod_records.mark_remove_now(tenant_id, entry_id, actor_id))
            )
        _remove(db, entry, actor_id)


def _due(db: Session, tenant_id: uuid.UUID, now: datetime) -> list[uuid.UUID]:
    due = db.scalars(
        select(BinEntry.id)
        .where(BinEntry.tenant_id == tenant_id, BinEntry.remove_after <= now)
        .order_by(BinEntry.remove_after, BinEntry.id)
    ).all()
    if due:
        _require_storage(db, record_types().values())
    return list(due)


def _remove_one(db: Session, tenant_id: uuid.UUID, entry_id: uuid.UUID) -> str | None:
    """Remove one due entry, asking the holds right before it goes. Returns the
    name of the `RemovalRun` count it belongs to; ``None``: someone else has it."""
    types = record_types()
    try:
        with conflict_savepoint(db):
            entry = _locked(db, tenant_id, entry_id, skip=True)
            if entry is None:
                return None
            if entry.record_type not in types:
                return "unavailable"
            if _entry_held(db, entry, types[entry.record_type]):
                return "held"
            _remove(db, entry, None)
    except BinHeld:  # the handler refused; it stays, like a held one
        return "held"
    except Exception as error:  # one bad entry must not stop the run
        # The type name only: a message could quote a record's contents.
        logger.error(
            "bin removal failed entry=%s error=%s", entry_id, type(error).__name__
        )
        return "failed"
    return "removed"


def remove_due(
    db: Session, *, tenant_id: uuid.UUID, now: datetime, limit: int | None = None
) -> RemovalRun:
    """Remove the entries whose date has passed, oldest first, up to `limit`
    removals (else the tenant's setting). One that is held or fails stays in
    the bin, does not count towards the limit and does not stop the others.
    All in the caller's one save: a job uses `remove_due_saving_each`."""
    if limit is None:
        limit = removal_limit(db, tenant_id=tenant_id)
    counts: Counter[str] = Counter()
    for entry_id in _due(db, tenant_id, now):
        if counts["removed"] >= limit:
            break
        if found := _remove_one(db, tenant_id, entry_id):
            counts[found] += 1
    return RemovalRun(**counts)


def remove_due_saving_each(
    transaction: Callable[[], AbstractContextManager[Session]],
    *,
    tenant_id: uuid.UUID,
    now: datetime,
) -> RemovalRun:
    """`remove_due` with a save of its own for each entry, so that a legal hold
    pressed during the run is in before the next entry (it waits for one entry,
    not for the run). What was saved stays when the run stops halfway; the next
    run finds only what is left."""
    with transaction() as db:
        limit = removal_limit(db, tenant_id=tenant_id)
        due = _due(db, tenant_id, now)
    counts: Counter[str] = Counter()
    for entry_id in due:
        if counts["removed"] >= limit:
            break
        with transaction() as db:
            found = _remove_one(db, tenant_id, entry_id)
        if found:  # counted once its save is in
            counts[found] += 1
    return RemovalRun(**counts)


def list_entries(
    db: Session, *, tenant_id: uuid.UUID, offset: int, limit: int
) -> tuple[list[BinEntry], int]:
    where = BinEntry.tenant_id == tenant_id
    total = db.scalar(select(func.count()).select_from(BinEntry).where(where)) or 0
    rows = db.scalars(
        select(BinEntry)
        .where(where)
        .order_by(BinEntry.deleted_at.desc(), BinEntry.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return list(rows), total


def get_entry(
    db: Session, *, tenant_id: uuid.UUID, entry_id: uuid.UUID
) -> BinEntry | None:
    return db.scalar(
        select(BinEntry).where(BinEntry.tenant_id == tenant_id, BinEntry.id == entry_id)
    )


def _audit(
    db: Session,
    entry: BinEntry,
    action: str,
    actor_id: uuid.UUID | None,
) -> None:
    about: dict[str, Any] = {
        "tenant_id": entry.tenant_id,
        "action": action,
        "entity_type": entry.record_type,
        "entity_id": str(entry.record_id),
        "details": {"count": entry.item_count},
    }
    if actor_id is None:
        write_audit_event(db, actor_type="system", **about)
    else:
        write_audit_event(
            db,
            actor_party_id=actor_id,
            actor_type="user",
            actor_id=str(actor_id),
            **about,
        )

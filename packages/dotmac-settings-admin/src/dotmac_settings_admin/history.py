"""The change history: the audit as one list, one entry, one record's history.

A module of its own (``audit_history``) that an application composes with or
without settings administration. It needs the kernel and the shared components
only: the signed-in person and their rights come from the kernel (its own
sign-in, or the app's ``PersonSource``), the frame is the app's shell, and no
identity table is read.

An application with older entries of its own registers them once, read-only::

    from dotmac_settings_admin.history import register_history_source

    register_history_source("ERP", sa.table("audit_trail", ..., schema="erp"))

A line is shown only to who may read its record (``dotmac_kernel.history_rights``).

The selectable has the columns in :data:`SOURCE_COLUMNS`; ``record_type`` is the
changed table as ``schema.table`` and ``old_values``/``new_values`` are objects
by column name. What a page shows is decided by the column declarations
(:mod:`dotmac_kernel.audit_columns`) at the time of showing, so rows stored
before a declaration are redacted too. A column of a table nothing declares is
withheld. Nothing here writes.

A module names what its entries say in its manifest's ``words``:
``audit.<action>``, ``audit.<record type>`` and ``audit.<record type>.<field>``.
The page shows the word, as an administrator may have renamed it, and the code
where there is none. The filters take either.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from types import MappingProxyType
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_columns import withheld
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.datasets import SourceColumn, Viewer
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.doctype_resource import all_resources
from dotmac_kernel.history_rights import (
    HIDDEN,
    TRAIL_RIGHT,
    HistoryReader,
    ask_together,
    bind_record_trail,
    declared_as,
    history_changes,
    history_readable,
    history_shown,
    references,
)
from dotmac_kernel.list_export import (
    ExportForbidden,
    ExportRefused,
    export_csv_sections,
)
from dotmac_kernel.lists import STAFF, ListContext, rights_of
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    PartyRoleGrantHistory,
    PortalAccess,
    Role,
    Tenant,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    STAFF_ROLE,
    PermissionSpec,
    UndeclaredPermissionError,
)
from dotmac_kernel.records import Entry
from dotmac_kernel.settings_pages import SettingsExempt
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.tabular import CsvSection
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
    surface_path,
)
from dotmac_kernel.wording import AUDIT_WORD, audit_words, load_words
from dotmac_ui.filters import ControlKind, FilterControl, FilterFormDefinition
from dotmac_ui.lists import ListDefinition, ListFieldDefinition, ListQuery, PageMeta
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from dotmac_settings_admin.web import template_dir

__all__ = [
    "EXPORT",
    "READ",
    "READ_GONE",
    "SOURCE_COLUMNS",
    "HistorySourceError",
    "changes_text",
    "clear_history_sources",
    "history_reader",
    "module",
    "register_history_source",
]

READ = "audit_history.read"
#: Taking the history away as a file is a right of its own.
EXPORT = "audit_history.export"
#: Removed records and types nothing defines: a right of its own.
READ_GONE = "audit_history.read_gone"
_ANY_ID = re.compile(
    r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}", re.I
)
SOURCE_COLUMNS = (
    "id",
    "tenant_id",
    "occurred_at",
    "actor",
    "action",
    "record_type",
    "record_id",
    "old_values",
    "new_values",
)
#: The mark of this application's own audit, in links and in the filter.
_OWN = "audit"
_TEXT_MAX = 500
_MASKED = "•••"
_NS = "audit_history/admin/audit_history/"

_sources: dict[str, Any] = {}


class HistorySourceError(ValueError):
    """An older-entries source that cannot be shown."""


def register_history_source(name: str, selectable: Any) -> None:
    """Show ``selectable``'s rows with the audit, marked ``name``."""
    if not name or name == _OWN or "/" in name or len(name) > 40:
        raise HistorySourceError(f"not a usable source name: {name!r}")
    missing = [c for c in SOURCE_COLUMNS if c not in selectable.c]
    if missing:
        raise HistorySourceError(f"source {name!r} lacks the columns {missing}")
    if _sources.setdefault(name, selectable) is not selectable:
        raise HistorySourceError(f"source {name!r} is already registered")


def clear_history_sources() -> None:
    """For tests."""
    _sources.clear()


# ── What is shown ───────────────────────────────────────────────────────────

#: Code to word, for what a module has named; a code without a word is itself.
Labels = Mapping[str, str]


def labels_of(registry: Any, db: Session, tenant_id: UUID) -> dict[str, str]:
    """Every declared word for an entry, by its code, as the tenant calls it."""
    found: dict[str, str] = {}
    if registry is None:
        return found
    for owner in sorted(registry.modules()):
        ids = [i for i in registry.word_ids(owner) if i.startswith(AUDIT_WORD)]
        if ids:
            renamed = load_words(db, registry, tenant_id, owner)
            for message_id in ids:
                code = message_id.removeprefix(AUDIT_WORD)
                found[code] = registry.word(message_id, renamed)
    return found


def _label(labels: Labels, *codes: str) -> str:
    return labels.get(".".join(codes).lower(), codes[-1])


def _codes(labels: Labels, typed: str) -> list[str]:
    """What a person typed in a filter: the code, or the codes with that word."""
    wanted = typed.strip().lower()
    return [typed, *(code for code, word in labels.items() if word.lower() == wanted)]


def _value(value: Any) -> str:
    return "-" if value is None or value == "" else str(value)


#: What a file does with a field: write it, say only that it changed, or leave
#: it out.
Field = Callable[[str], str]
SHOWN, HIDDEN_VALUE, LEFT_OUT = "shown", "hidden", "left_out"


def _field(
    record_type: str,
    change: Mapping[str, Any],
    labels: Labels,
    *,
    unknown: bool,
    declared: str,
    masked: str,
    hide: bool = False,
) -> str:
    name = str(change["field"])
    label = _label(labels, record_type, name)
    if (
        hide
        or change.get("private")
        or withheld(declared, name, unknown=unknown)
        or isinstance(change.get("old"), dict | list)
        or isinstance(change.get("new"), dict | list)
    ):
        return f"{label}: {masked}"
    after = "…" if change.get("computed") else _value(change.get("new"))
    shown = f"{_value(change.get('old'))} → {after}" if "old" in change else after
    return f"{label}: {shown}"


def changes_text(
    record_type: str,
    details: object,
    labels: Labels = MappingProxyType({}),
    *,
    unknown: bool = False,
    declared: str = "",
    masked: str = _MASKED,
    field: Field | None = None,
) -> str:
    """``name: old → new`` per field; a withheld value is ``masked``. Only the
    field entries (or a one-line bulk record) are shown, never the rest of a
    hand-written ``details`` document. ``field`` says which fields this reader
    gets at all."""
    if not isinstance(details, Mapping):
        return ""
    if isinstance(details.get("count"), int) and "condition" in details:
        columns = ", ".join(
            _label(labels, record_type, str(c))
            for c in details.get("columns") or ()
            if field is None or field(str(c)) != LEFT_OUT
        )
        return f"{details['count']} x {columns} ({details['condition']})"
    changes = details.get("changes")
    if not isinstance(changes, list):
        return ""
    said = []
    for change in changes:
        if not isinstance(change, Mapping) or "field" not in change:
            continue
        how = SHOWN if field is None else field(str(change["field"]))
        if how != LEFT_OUT:
            said.append(
                _field(
                    record_type,
                    change,
                    labels,
                    unknown=unknown,
                    declared=declared or record_type,
                    masked=masked,
                    hide=how == HIDDEN_VALUE,
                )
            )
    return "; ".join(said)


def _short(text: str) -> str:
    return text if len(text) <= _TEXT_MAX else text[: _TEXT_MAX - 1] + "…"


def _from_values(old: object, new: object) -> dict[str, Any]:
    """A source's two objects as field entries."""
    before = old if isinstance(old, Mapping) else {}
    after = new if isinstance(new, Mapping) else {}
    changes = []
    for name in sorted({*before, *after}, key=str):
        if name in before and name in after and before[name] == after[name]:
            continue
        change: dict[str, Any] = {"field": name, "new": after.get(name)}
        if name in before:
            change["old"] = before[name]
        changes.append(change)
    return {"changes": changes}


@dataclass(frozen=True)
class _Entry:
    source: str
    id: str
    when: datetime | None
    who: str
    action: str
    record_type: str
    record_id: str
    changes: str
    #: The actor's id as the line keeps it: two people of one name differ here.
    kept: str


# ── Reading ─────────────────────────────────────────────────────────────────


def _typed(value: Any, kind: Any) -> Any:
    return sa.type_coerce(value, kind)


def history_reader(db: Session, tenant: Tenant, person: Any) -> HistoryReader:
    """Who is reading, for this page and for a file of the history."""

    def holds(code: str) -> bool:
        try:
            return authorize_party(db, tenant=tenant, party=person, code=code)
        except UndeclaredPermissionError:
            return False

    return HistoryReader(
        db,
        tenant.id,
        Viewer(person.id, holds, STAFF, db=db),
        sees_gone=holds(READ_GONE),
        roles_kept=not isinstance(person, SignedInPerson),
    )


def _readable(reader: HistoryReader, keys: Any, conditions: list[Any]) -> Any:
    """The condition that lets a line through, over the types that occur."""
    types = reader.db.scalars(
        sa.select(keys.c.record_type).where(*conditions).distinct()
    ).all()
    return history_readable(reader, keys.c.record_type, keys.c.record_id, types)


def _keys(tenant_id: UUID) -> Any:
    """Every entry's filterable columns, from all sources, as one table."""
    own = sa.select(
        sa.literal(_OWN).label("source"),
        sa.cast(AuditEvent.id, sa.String).label("id"),
        sa.func.coalesce(AuditEvent.occurred_at, AuditEvent.created_at).label("at"),
        sa.func.coalesce(
            AuditEvent.actor_label, AuditEvent.actor_id, AuditEvent.actor_type
        ).label("who"),
        AuditEvent.action.label("action"),
        AuditEvent.entity_type.label("record_type"),
        AuditEvent.entity_id.label("record_id"),
    ).where(AuditEvent.tenant_id == tenant_id)
    older = [
        sa.select(
            sa.literal(name).label("source"),
            sa.cast(source.c.id, sa.String),
            _typed(source.c.occurred_at, sa.DateTime(timezone=True)),
            sa.cast(source.c.actor, sa.String),
            sa.cast(source.c.action, sa.String),
            sa.cast(source.c.record_type, sa.String),
            sa.cast(source.c.record_id, sa.String),
        ).where(source.c.tenant_id == sa.literal(tenant_id, sa.Uuid()))
        for name, source in sorted(_sources.items())
    ]
    return sa.union_all(own, *older).subquery("entries")


def _day(raw: str | None) -> datetime | None:
    try:
        return datetime.combine(datetime.fromisoformat(raw or "").date(), time())
    except ValueError:
        return None


# ── Who ─────────────────────────────────────────────────────────────────────
# A line keeps an actor's id. The person's name is looked up when it is read, so
# old lines say it too, and somebody who left still has theirs. Only the name is
# read. An application with its own people has no identity tables to ask.


def _uuid_of(value: object) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _who(event: Any, names: Mapping[UUID, str]) -> str | None:
    """What to show instead of the kept id; None to leave the line as it is."""
    if event.actor_label:
        return None
    if event.actor_type == "api_key":
        return f"API key {event.actor_id}"
    if event.actor_type != "user":
        return None
    return names.get(event.actor_party_id or _uuid_of(event.actor_id))


def _names(reader: HistoryReader, events: list[Any]) -> dict[UUID, str]:
    wanted = {
        event.actor_party_id or _uuid_of(event.actor_id)
        for event in events
        if event.actor_type == "user" and not event.actor_label
    } - {None}
    if not reader.roles_kept or not wanted:
        return {}
    found = dict(
        reader.db.execute(
            sa.select(Party.id, Party.display_name).where(
                Party.tenant_id == reader.tenant_id, Party.id.in_(wanted)
            )
        ).all()
    )
    kinds = _kinds(reader, list(found))
    return {
        one: f"{name}, {kinds[one]}" if one in kinds else name
        for one, name in found.items()
    }


def _kinds(reader: HistoryReader, ids: list[UUID]) -> dict[UUID, str]:
    """What stands beside the name of who isn't staff: the portals they have,
    else "not staff". Somebody who left was staff and keeps the bare name."""
    if not ids:
        return {}
    db, tenant_id = reader.db, reader.tenant_id
    holds = (
        sa.select(PartyRoleGrant.party_id)
        .join(
            Role,
            (Role.tenant_id == PartyRoleGrant.tenant_id)
            & (Role.id == PartyRoleGrant.role_id),
        )
        .where(
            PartyRoleGrant.tenant_id == tenant_id,
            PartyRoleGrant.party_id.in_(ids),
            Role.slug == STAFF_ROLE,
        )
    )
    held = sa.select(PartyRoleGrantHistory.party_id).where(
        PartyRoleGrantHistory.tenant_id == tenant_id,
        PartyRoleGrantHistory.party_id.in_(ids),
        PartyRoleGrantHistory.role_slug == STAFF_ROLE,
    )
    staff = set(db.scalars(sa.union(holds, held)))
    portals: dict[UUID, set[str]] = {}
    for one, audience in db.execute(
        sa.select(PortalAccess.party_id, PortalAccess.audience).where(
            PortalAccess.tenant_id == tenant_id, PortalAccess.party_id.in_(ids)
        )
    ):
        portals.setdefault(one, set()).add(audience)
    return {
        one: ", ".join(sorted(portals.get(one, ()))) or "not staff"
        for one in ids
        if one not in staff
    }


def _person_named(reader: HistoryReader, who: Any, named: Any) -> Any:
    """Lines whose kept id is a person meeting ``named``: asked of the database,
    never sent to it as a list of ids."""
    if not reader.roles_kept:
        return sa.false()
    # without hyphens: how a database writes an id as text differs
    bare = sa.func.replace(sa.cast(Party.id, sa.String), "-", "")
    return sa.func.replace(who, "-", "").in_(
        sa.select(bare).where(Party.tenant_id == reader.tenant_id, named)
    )


def _conditions(
    keys: Any, query: ListQuery, labels: Labels, reader: HistoryReader
) -> list[Any]:
    found: list[Any] = []
    for name in ("source", "record_id"):
        if value := query.filter_value(name):
            found.append(keys.c[name] == value)
    if value := query.filter_value("who"):
        # the shown name, or the id a line keeps
        named = sa.func.lower(Party.display_name) == value.lower()
        found.append(
            sa.or_(keys.c.who == value, _person_named(reader, keys.c.who, named))
        )
    for name in ("record_type", "action"):
        if value := query.filter_value(name):
            found.append(keys.c[name].in_(_codes(labels, value)))
    if start := _day(query.filter_value("from")):
        found.append(keys.c.at >= start)
    if end := _day(query.filter_value("to")):
        found.append(keys.c.at < end + timedelta(days=1))
    if query.search:
        found.append(
            sa.or_(
                keys.c.record_id == query.search,
                keys.c.who.ilike(f"%{query.search}%"),
                _person_named(
                    reader, keys.c.who, Party.display_name.ilike(f"%{query.search}%")
                ),
            )
        )
    return found


#: A file's field limits, by record type; None where a type says none.
Fields = Callable[[str], Field | None]


def _text(
    reader: HistoryReader,
    record_type: str,
    details: object,
    labels: Labels,
    referred: list[tuple[str, str]],
    *,
    unknown: bool = False,
    fields: Fields,
    masked: str = _MASKED,
) -> str:
    """``changes_text`` of what this person may be told."""
    declared, nothing_says = declared_as(record_type)
    if isinstance(details, Mapping):
        if isinstance(details.get("changes"), list):
            changes, shown = history_changes(reader, record_type, details["changes"])
            referred += shown
            details = {**details, "changes": changes}
        if "condition" in details and not reader.everything:
            # a bulk line's condition may name records nothing here can check
            condition = _ANY_ID.sub("•••", str(details["condition"]))
            details = {**details, "condition": condition}
    field = fields(declared)
    return changes_text(
        record_type,
        details,
        labels,
        unknown=unknown or nothing_says,
        declared=declared,
        # a kind's own lines say "changed", on every road
        masked=masked if field is None else "changed",
        field=field,
    )


def _load(
    reader: HistoryReader,
    found: list[Any],
    labels: Labels,
    fields: Fields | None = None,
    masked: str = _MASKED,
) -> list[_Entry]:
    """The full entries for rows of :func:`_keys`, in their order."""
    db, tenant_id = reader.db, reader.tenant_id
    fields = fields or _file_fields(reader)
    referred = [(str(row.record_type), str(row.record_id or "")) for row in found]
    wanted: dict[str, list[str]] = {}
    for row in found:
        wanted.setdefault(row.source, []).append(row.id)
    # read first, so that the page's references are asked about once per kind
    read: list[tuple[tuple[str, str], str, Any, dict[str, Any]]] = []
    shown: dict[str, str] = {}  # own line -> who, where not the kept id
    kept: dict[str, str] = {}  # own line -> the actor's id as kept
    for source, ids in wanted.items():
        if source == _OWN:
            events = db.execute(
                sa.select(
                    AuditEvent.id,
                    AuditEvent.entity_type,
                    AuditEvent.entity_id,
                    AuditEvent.details,
                    AuditEvent.actor_type,
                    AuditEvent.actor_id,
                    AuditEvent.actor_label,
                    AuditEvent.actor_party_id,
                ).where(
                    AuditEvent.tenant_id == tenant_id,
                    AuditEvent.id.in_([UUID(raw) for raw in ids]),
                )
            ).all()
            names = _names(reader, list(events))
            for event in events:
                kept[str(event.id).replace("-", "")] = event.actor_id or ""
                if who := _who(event, names):
                    shown[str(event.id).replace("-", "")] = who
                read.append(
                    (
                        (source, str(event.id).replace("-", "")),
                        event.entity_type,
                        event.details,
                        {},
                    )
                )
            continue
        table = _sources[source]
        key = sa.cast(table.c.id, sa.String)
        for row in db.execute(
            sa.select(
                key.label("id"),
                table.c.record_type.label("record_type"),
                _typed(table.c.old_values, sa.JSON).label("old"),
                _typed(table.c.new_values, sa.JSON).label("new"),
            ).where(table.c.tenant_id == sa.literal(tenant_id, sa.Uuid()), key.in_(ids))
        ):
            read.append(
                (
                    (source, row.id),
                    str(row.record_type),
                    _from_values(row.old, row.new),
                    {"unknown": True},
                )
            )
    ask_together(
        reader,
        [
            pair
            for _, record_type, details, _ in read
            if isinstance(details, Mapping) and isinstance(details.get("changes"), list)
            for pair in references(record_type, details["changes"])
        ],
    )
    bodies = {
        key: _text(
            reader,
            record_type,
            details,
            labels,
            referred,
            fields=fields,
            masked=masked,
            **more,
        )
        for key, record_type, details, more in read
    }
    history_shown(reader, referred)
    return [
        _Entry(
            source=row.source,
            id=row.id,
            when=row.at,
            who=(row.source == _OWN and shown.get(row.id.replace("-", "")))
            or row.who
            or "",
            action=_label(labels, row.action),
            record_type=_label(labels, row.record_type),
            record_id=row.record_id or "",
            kept=kept.get(row.id.replace("-", ""), "")
            if row.source == _OWN
            else row.who or "",
            changes=bodies.get(
                (row.source, row.id.replace("-", "") if row.source == _OWN else row.id),
                "",
            ),
        )
        for row in found
    ]


def _record_trail(
    ctx: Any, types: list[str], record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """One record's lines for its own page, under the History page's rules."""
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    # staff's page only: nobody reads it as a customer, a contractor or a reseller
    # an application with its own sign-in brings a SignedInPerson
    signed = isinstance(ctx.actor, Party | SignedInPerson)
    if tenant is None or ctx.audience != STAFF or not signed:
        return []
    reader = history_reader(ctx.db, tenant, ctx.actor)
    keys = _keys(ctx.tenant_id)
    conditions = [
        keys.c.record_type.in_(types),
        keys.c.record_id == str(record_id),
    ]
    conditions.append(_readable(reader, keys, conditions))
    found = ctx.db.execute(
        sa.select(keys)
        .where(*conditions)
        .order_by(keys.c.at.desc(), keys.c.source, keys.c.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return [
        Entry(
            id=f"{line.source}:{line.id}",
            when=line.when,
            who=line.who,
            text=f"{line.action}: {line.changes}" if line.changes else line.action,
        )
        for line in _load(
            reader,
            found,
            MappingProxyType({}),
            _file_fields(reader, closed=True),
        )
    ]


bind_record_trail(_record_trail)


def read_page(
    db: Session,
    tenant_id: UUID,
    query: ListQuery,
    labels: Labels = MappingProxyType({}),
    *,
    reader: HistoryReader,
) -> tuple[list[_Entry], int]:
    keys = _keys(tenant_id)
    conditions = _conditions(keys, query, labels, reader)
    conditions = [*conditions, _readable(reader, keys, conditions)]
    total = int(
        db.scalar(sa.select(sa.func.count()).select_from(keys).where(*conditions)) or 0
    )
    order = keys.c.at.desc() if query.sort_dir == "desc" else keys.c.at.asc()
    found = db.execute(
        sa.select(keys)
        .where(*conditions)
        .order_by(order, keys.c.source, keys.c.id)
        .limit(query.per_page)
        .offset(query.offset)
    ).all()
    return _load(reader, list(found), labels), total


def read_record(
    db: Session,
    tenant_id: UUID,
    source: str,
    entry_id: str,
    labels: Labels = MappingProxyType({}),
    *,
    limit: int = 100,
    reader: HistoryReader,
) -> tuple[_Entry, list[_Entry]] | None:
    """One entry and the newest entries of the same record, from every source."""
    keys = _keys(tenant_id)
    asked = [
        keys.c.source == source,
        sa.func.replace(keys.c.id, "-", "") == entry_id.replace("-", ""),
    ]
    readable = _readable(reader, keys, asked)
    one = db.execute(sa.select(keys).where(*asked, readable)).first()
    if one is None:
        return None
    rows = [one]
    if one.record_id:
        rows += db.execute(
            sa.select(keys)
            .where(
                keys.c.record_type == one.record_type,
                keys.c.record_id == one.record_id,
                readable,
            )
            .order_by(keys.c.at.desc(), keys.c.source, keys.c.id)
            .limit(limit)
        ).all()
    entries = _load(reader, rows, labels)
    return entries[0], entries[1:]


# ── The file ────────────────────────────────────────────────────────────────

_BATCH = 500
_FILE_COLUMNS = (
    ("at", "When"),
    ("who", "Who"),
    ("who_id", "Kept id"),
    ("action", "Action"),
    ("record_type", "Record"),
    ("record_id", "Record number"),
    ("changes", "Changes"),
    ("source", "Source"),
)
#: Filters the audit line of a download keeps with their value; a typed name or
#: number is kept by the filter's name only.
_RECORDED = ("record_type", "action", "source", "from", "to")


def _holds(db: Session, tenant: Tenant, person: Any, code: str) -> bool:
    try:
        return authorize_party(db, tenant=tenant, party=person, code=code)
    except UndeclaredPermissionError:
        return False


def _file_fields(reader: HistoryReader, *, closed: bool = False) -> Fields:
    """What a file, a page, an entry and a record's section do with each field:
    a private one, or one the record's page and list don't have, is only said to
    have changed; one this person may not open is left out. A type nothing
    serves is shown as recorded, or with ``closed`` (a record's own section)
    only said to have changed."""
    resources = {r.model.__table__.fullname: r for r in all_resources()}
    held: dict[str, bool] = {}

    def holds(code: str) -> bool:
        if code not in held:
            held[code] = reader.viewer.holds(code)
        return held[code]

    def fields(record_type: str) -> Field | None:
        item = resources.get(record_type)
        if item is None:
            return (lambda name: HIDDEN_VALUE) if closed else None
        columns = {c.name: c for c in item.data.columns}

        def how(name: str) -> str:
            column = columns.get(name)
            if column is None or column.private:
                return HIDDEN_VALUE
            if column.permission and not all(
                holds(code) for code in rights_of(column.permission)
            ):
                return LEFT_OUT
            return SHOWN

        return how

    return fields


def _file_rows(
    reader: HistoryReader, query: ListQuery, labels: Labels, fields: Fields
) -> Iterator[list[object]]:
    """Every entry the page shows for these filters, in its order, read in
    batches: the gate counts them and stops past its limit."""
    keys = _keys(reader.tenant_id)
    conditions = _conditions(keys, query, labels, reader)
    conditions = [*conditions, _readable(reader, keys, conditions)]
    order = keys.c.at.desc() if query.sort_dir == "desc" else keys.c.at.asc()
    statement = (
        sa.select(keys).where(*conditions).order_by(order, keys.c.source, keys.c.id)
    )
    at = 0
    while True:
        found = reader.db.execute(statement.limit(_BATCH).offset(at)).all()
        if not found:
            return
        at += len(found)
        for entry in _load(reader, list(found), labels, fields, "changed"):
            yield [
                str(entry.when or ""),
                entry.who,
                entry.kept,
                entry.action,
                entry.record_type,
                entry.record_id,
                entry.changes,
                "" if entry.source == _OWN else entry.source,
            ]


def history_file(
    db: Session,
    tenant: Tenant,
    person: Any,
    query: ListQuery,
    labels: Labels = MappingProxyType({}),
) -> Any:
    """The history as CSV through the shared export gate: its right, its row
    limit, and a line in the history for the download or the refusal. Commit
    either."""
    ctx = ListContext(
        db=db,
        tenant_id=tenant.id,
        actor=person,
        actor_id=str(person.id),
        now=datetime.now(UTC),
        permissions=frozenset(
            c for c in (READ, EXPORT) if _holds(db, tenant, person, c)
        ),
        audience=STAFF,
    )
    filters = {
        name: value if name in _RECORDED else ""
        for name, _ in _FILTERS
        if (value := query.filter_value(name))
    }
    reader = history_reader(db, tenant, person)
    section = CsvSection(
        tuple(SourceColumn(name, label=label) for name, label in _FILE_COLUMNS),
        _file_rows(reader, query, labels, _file_fields(reader)),
    )
    return export_csv_sections(
        ctx,
        [section],
        code=_LIST.key,
        read=READ,
        permission=EXPORT,
        filename="change-history.csv",
        filters=filters,
        bom=True,
    )


# ── The pages ───────────────────────────────────────────────────────────────

_FILTERS = (
    ("record_type", "Record"),
    ("record_id", "Record number"),
    ("who", "Who"),
    ("action", "Action"),
    ("source", "Source"),
    ("from", "From"),
    ("to", "To"),
)
_LIST = ListDefinition(
    key="audit_history",
    fields=(
        ListFieldDefinition("at", "When", sortable=True),
        ListFieldDefinition("q", "Search", searchable=True),
        *(ListFieldDefinition(k, label, filterable=True) for k, label in _FILTERS),
    ),
    default_sort="at",
    noun="entry",
    noun_plural="entries",
)
_PRIMARY = {"record_type", "who", "from"}
_FORM = FilterFormDefinition(
    key="audit_history",
    list=_LIST,
    controls=(
        FilterControl("search", "Search", ControlKind.SEARCH),
        *(
            FilterControl(k, label, ControlKind.TEXT, primary=k in _PRIMARY)
            for k, label in _FILTERS
            if k not in ("from", "to")
        ),
        FilterControl(
            "from", "Date", ControlKind.DATE_RANGE, end_key="to", primary=True
        ),
    ),
)
_COLUMNS = (
    {"key": "at", "label": "When", "sortable": True},
    {"key": "who", "label": "Who"},
    {"key": "action", "label": "Action"},
    {"key": "record_type", "label": "Record", "priority": 2},
    {"key": "record_id", "label": "Record number", "priority": 2},
    {"key": "changes", "label": "Changes", "priority": 3},
)

router = APIRouter(prefix="/history", tags=["web"])
_reader = require_web_permission(READ)


def _labels(request: Request, db: Session, tenant: Tenant) -> dict[str, str]:
    registry = getattr(request.app.state, "wording_registry", None)
    return labels_of(registry, db, tenant.id)


@router.get("", name="history_list", response_class=HTMLResponse)
def history_list(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    person: Any = Depends(_reader),
) -> HTMLResponse:
    try:
        query = _LIST.query_from_params(request.query_params.multi_items())
    except ValueError:
        query = _LIST.query_from_params([])
    rows, total = read_page(
        db,
        tenant.id,
        query,
        _labels(request, db, tenant),
        reader=history_reader(db, tenant, person),
    )
    base = surface_path(request, "history_list")
    return render(
        request,
        _NS + "index.html",
        {
            "columns": _COLUMNS,
            "rows": rows,
            "shorten": _short,
            "query": query,
            "meta": PageMeta.from_query(query, total),
            "filters": _FORM.bind(base_url=base, query=query),
            "sources": bool(_sources),
            "own": _OWN,
            "download": (
                f"{surface_path(request, 'history_export')}?{request.url.query}"
                if _holds(db, tenant, person, EXPORT)
                else ""
            ),
        },
    )


@router.get("/export", name="history_export", response_model=None)
def history_export(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    person: Any = Depends(_reader),
) -> Response:
    try:
        query = _LIST.query_from_params(request.query_params.multi_items())
    except ValueError:
        # never a wider file than asked for
        raise HTTPException(400, "These filters are not understood.") from None
    try:
        result = history_file(db, tenant, person, query, _labels(request, db, tenant))
    except ExportRefused as refused:
        # answered, not raised: the refusal's line has to be committed
        return Response(
            str(refused),
            status_code=403 if isinstance(refused, ExportForbidden) else 400,
            media_type="text/plain",
        )
    return Response(result.body, headers=dict(result.headers))


@router.get("/{source}/{entry_id}", name="history_entry", response_class=HTMLResponse)
def history_entry(
    request: Request,
    source: str,
    entry_id: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    person: Any = Depends(_reader),
) -> HTMLResponse:
    labels = _labels(request, db, tenant)
    reader = history_reader(db, tenant, person)
    found = read_record(db, tenant.id, source, entry_id, labels, reader=reader)
    if found is None:
        raise HTTPException(404)
    entry, history = found
    return render(
        request,
        _NS + "entry.html",
        {"entry": entry, "history": history, "own": _OWN},
    )


#: The kernel has no manifest of its own to name its entries in.
_KERNEL_WORDS = audit_words(
    {
        "record.created": "Created",
        "record.changed": "Changed",
        "record.deleted": "Deleted",
        "record.migrated": "Migrated",
        "identity.history_imported": "History imported",
        "credential.password.assigned": "Password assigned",
        "communication.dispatch.requeued": "Sent again",
        "communication.dispatch.outcome_unknown": "Delivery unknown",
        "app_key.secrets_written": "Secrets written on the server",
        "app_key.lost_reset": "Lost app key reset",
        "app_key.restore_confirmed": "Restore confirmed",
        "app_key.restore_settled": "Restore settled, still paused",
        "party": "Person",
    }
)

module = ModuleManifest(
    code="audit_history",
    version="0.1.0a1",
    settings_exempt=(SettingsExempt("wording", "audit_history.words", "words_page"),),
    permissions=[
        PermissionSpec(
            code=READ,
            description="Open the history: what was changed, by whom and when.",
            opens=(TRAIL_RIGHT,),
        ),
        PermissionSpec(
            TRAIL_RIGHT,
            "Read the history on a record's own page.",
            level="see",
        ),
        PermissionSpec(EXPORT, "Download the history as a file.", ("admin",)),
        PermissionSpec(
            code=READ_GONE,
            description="History of removed records and of parts of the system.",
            sensitive=True,
        ),
    ],
    # it hides lines: asked also while the giver is off
    extension_points=(
        ExtensionPoint(
            HIDDEN,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("target", when="page"),),
        ),
    ),
    web_surfaces=(
        WebSurfaceContribution(
            code="history",
            facet="staff_admin",
            routers=(router,),
            navigation=(
                WebNavItem(
                    code="audit_history",
                    region="primary",
                    label=None,
                    route_name="history_list",
                    order=90,
                    required_any_permissions=(READ,),
                ),
            ),
            pages=(
                WebPage(
                    "history_list",
                    LocalizedText("audit_history.page.list", "Change history"),
                ),
                WebPage(
                    "history_entry",
                    LocalizedText("audit_history.page.entry", "History entry"),
                ),
            ),
            templates=TemplatePackage(namespace="audit_history", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    words=(
        LocalizedText("audit_history.page.list", "Change history"),
        LocalizedText("audit_history.page.entry", "History entry"),
        *_KERNEL_WORDS,
    ),
)

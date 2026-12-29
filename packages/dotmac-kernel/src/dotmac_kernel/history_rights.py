"""Who is shown a line of history: who may read that kind of record **and** that
record. One place, so a list, its count, its search, one entry, a record's
history and a file say the same.

- A defined kind (by its table, its code or a word said with
  :func:`history_word`): the records every data object listing it gives this
  person, their own-rows and parent rules included.
- A record that is gone (no live row has the id): the kind's right and
  ``sees_gone``. A record that is there and not seen is never gone. A removed
  part follows its parent, which its removal line names; one that names none
  is shown to a super administrator only.
- A kind nothing lists: the kind's right and ``sees_gone``.
- A type nothing defines: ``sees_gone``.
- A module that isn't loaded gives nothing.
- What a module hides from a person (:data:`HIDDEN`) stays hidden.
- A super administrator is shown every line, hidden ones too.

Secrets are not rights: a private column and a value of a type nothing declares
stay "changed" for everybody, and a row kept without a name
(:func:`history_unnamed`) has no line for anybody.

"Gone" holds because row security limits reads by company and by the recycle bin
only. A later policy that looks at the person must also answer "there".

A reference inside a line follows the same rule (:func:`history_changes`), and
what only ``sees_all`` shows is written down (:func:`history_shown`)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from dotmac_kernel.datasets import Viewer

#: A word a module writes history under, to the codes of the kinds it means.
_WORDS: dict[str, tuple[str, ...]] = {}
#: A module gives ``Partner(its code, fn(db, tenant_id, person_id) ->
#: {record type: {record ids}})``: entries of those records that this person
#: never reads, a super administrator apart.
HIDDEN = "audit_history.hidden"


#: word -> the ids of the rows that may be shown, by organisation. Every other
#: row of those words, a removed one too, is without a name.
_UNNAMED: dict[str, Callable[[UUID], sa.Select[Any]]] = {}


def history_unnamed(
    table: sa.Table,
    *,
    named: Callable[[UUID], sa.Select[Any]],
    also: tuple[str, ...] = (),
) -> None:
    """A module says once that rows of ``table`` can be written without a name.
    Such a row has no line of history for anybody, a super administrator
    included: a line says when, and that says who. ``named`` picks the other
    rows; ``also``: other words their history is written under. Said as the
    module is imported, so it holds while the module is switched off."""
    for name in (table.fullname, table.name, *also):
        _UNNAMED[name] = named


_UUID = re.compile(
    r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I
)


def history_word(word: str, *kinds: str) -> None:
    """A module says once which of its kinds a history word is about."""
    if _WORDS.setdefault(word, kinds) != kinds:
        raise ValueError(f"the history word {word!r} is already said")


@dataclass
class HistoryReader:
    """Who is reading, on which session."""

    db: Session
    tenant_id: UUID
    viewer: Viewer
    #: Removed records, and types nothing defines.
    sees_gone: bool
    #: False where the app signs people in itself: no role table is read.
    roles_kept: bool = True
    #: A super administrator: every line.
    everything: bool = field(init=False, default=False)
    #: type -> ids this person never reads.
    hidden: Mapping[str, set[str]] = field(init=False)
    #: (type, id) -> may they read it, as far as already asked on this page.
    answers: dict[tuple[str, str], bool] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        person = self.viewer.person_id
        self.everything = self.roles_kept and _is_super(self.db, self.tenant_id, person)
        self.hidden = (
            {} if self.everything else _hidden(self.db, self.tenant_id, person)
        )


def _is_super(db: Session, tenant_id: UUID, person_id: UUID) -> bool:
    from dotmac_kernel.role_rights import is_super_administrator

    return is_super_administrator(db, tenant_id, person_id)


def _hidden(db: Session, tenant_id: UUID, person_id: UUID) -> dict[str, set[str]]:
    from dotmac_kernel.contributions import ContributionError, active_contributions

    try:
        givers = active_contributions(HIDDEN)
    except ContributionError:
        return {}
    found: dict[str, set[str]] = {}
    for giver in givers:
        said = giver.target(db, tenant_id, person_id)  # type: ignore[attr-defined]
        for record_type, ids in said.items():
            found.setdefault(record_type, set()).update(ids)
    return found


def declared_as(record_type: str) -> tuple[str, bool]:
    """The table whose declarations say what of a line is private, and whether
    nothing says: then no value is shown. A type nothing declares, or of a
    module that isn't loaded, is of the second sort."""
    from dotmac_kernel.audit_columns import declared_table

    found = _found(record_type)
    if any(_off(table.schema) for _, table in found):
        return record_type, True
    name = record_type.removeprefix("public.")
    if declared_table(name):
        return name, False
    if len(found) == 1 and declared_table(found[0][1].fullname):
        return found[0][1].fullname, False
    return record_type, True


def _found(record_type: str) -> list[tuple[Any, sa.Table]]:
    """The kinds a type is; empty where nothing defines it."""
    from dotmac_kernel.doctype import kind_named, kinds_by_table

    by_table = kinds_by_table().get(record_type)
    if by_table is not None:
        record = by_table[1]
        return [(by_table[0], record.__table__)]  # type: ignore[list-item]
    codes = _WORDS.get(record_type, (record_type,))
    return [found for code in codes if (found := kind_named(code)) is not None]


def _off(schema: str | None) -> bool:
    """A module's table whose module isn't running. The host's always are."""
    from dotmac_kernel.contributions import ContributionError, loaded_modules

    if schema is None or not schema.startswith("mod_"):
        return False
    try:
        return schema not in loaded_modules().schemas
    except ContributionError:
        return True


def _plain(value: Any) -> Any:
    """An id in one form: text, lower case, without dashes."""
    return sa.func.lower(sa.func.replace(value, "-", ""))


def _ids(query: sa.Select[Any]) -> sa.Select[Any]:
    found = query.subquery()
    return sa.select(_plain(sa.cast(found.c.id, sa.String)))


def _live(reader: HistoryReader, table: sa.Table) -> sa.Select[Any]:
    """The rows that are there. One in the recycle bin (``deleted_at``) isn't."""
    query = sa.select(table.c.id).where(table.c.tenant_id == reader.tenant_id)
    if "deleted_at" in table.c:
        query = query.where(table.c.deleted_at.is_(None))
    return query


def _seen(reader: HistoryReader, code: str) -> list[sa.Select[Any]]:
    """``dataset_query._ids_seen``; empty: they see none."""
    from dotmac_kernel.cache import TenantScope
    from dotmac_kernel.dataset_query import QueryRefused, _ids_seen

    try:
        return _ids_seen(code, TenantScope(reader.tenant_id), reader.viewer) or []
    except QueryRefused:
        return []


def _removed_part(reader: HistoryReader, table: sa.Table) -> sa.Select[Any] | None:
    """The ids of removed rows of a part whose parents, as the removal line
    names them, this person reads."""
    from sqlalchemy.orm import aliased

    from dotmac_kernel.audit import AuditEvent
    from dotmac_kernel.audit_record import DELETED_ACTION
    from dotmac_kernel.doctype import seen_through

    line = aliased(AuditEvent)
    wanted: list[Any] = []
    named: list[Any] = []
    for column, parent in seen_through(table):
        said = line.details[("parents", column, "id")].as_string()
        wanted.append(sa.or_(said.is_(None), _condition(reader, parent, said)))
        named.append(said.is_not(None))
    if not named:
        return None
    return sa.select(_plain(line.entity_id)).where(
        line.tenant_id == reader.tenant_id,
        line.entity_type == table.fullname,
        line.action == DELETED_ACTION,
        sa.or_(*named),
        *wanted,
    )


def _condition(reader: HistoryReader, record_type: str, record_id: Any) -> Any:
    from dotmac_kernel.dataset_query import _listing
    from dotmac_kernel.doctype import kind_named, seen_through

    found = _found(record_type)
    if not found:
        schema = record_type.partition(".")[0] if "." in record_type else None
        return sa.true() if reader.sees_gone and not _off(schema) else sa.false()
    if any(_off(table.schema) for _, table in found):
        return sa.false()
    rid = _plain(record_id)
    # a removed record marked never to go outward: its own rule can't be asked
    # any more, so only a super administrator reads it (who reads every line)
    marked = any(kind.never_out for kind, _ in found)
    holds = [reader.viewer.holds(kind.read) for kind, _ in found]
    shown: list[Any] = []
    lives = [_ids(_live(reader, table)) for _, table in found]
    part = False
    for (kind, table), held, live in zip(found, holds, lives, strict=True):
        through = seen_through(table)
        part = part or bool(through)
        if not held:
            continue
        if _listing(kind.code) is not None:
            if seen := _seen(reader, kind.code):
                shown.append(sa.and_(rid.in_(live), *(rid.in_(_ids(q)) for q in seen)))
        elif through:
            # a part nothing lists: who sees every record it belongs to
            mine = _live(reader, table)
            for column, parent in through:
                target = kind_named(parent)
                seen = _seen(reader, parent) if target is not None else []
                if not seen:
                    mine = mine.where(sa.false())
                for query in seen:
                    mine = mine.where(table.c[column].in_(query))
            shown.append(rid.in_(_ids(mine)))
        elif reader.sees_gone and not kind.never_out:
            shown.append(sa.true())
    if reader.sees_gone and not marked:
        gone = sa.and_(*(rid.not_in(live) for live in lives))
        if all(holds) and not part:
            shown.append(sa.or_(record_id.is_(None), gone))
        elif part:
            for (_, table), held in zip(found, holds, strict=True):
                removed = _removed_part(reader, table) if held else None
                if removed is not None:
                    shown.append(sa.and_(gone, rid.in_(removed)))
    return sa.or_(sa.false(), *shown)


def _aliases(record_type: str) -> set[str]:
    """Every name the same records are written under."""
    tables = {table for _, table in _found(record_type)}
    names = {record_type, *(table.fullname for table in tables)}
    for name in (*_WORDS, *(kind.code for kind, _ in _found(record_type))):
        if tables & {table for _, table in _found(name)}:
            names.add(name)
    return names


def history_readable(
    reader: HistoryReader, record_type: Any, record_id: Any, types: Iterable[str]
) -> Any:
    """The condition over a query's (type, id) columns. ``types`` are the ones
    that occur in it; a line of any other type is not shown. It goes inside the
    query, so pages and counts tell nothing either."""
    types = sorted({t for t in types if t})
    silent = [
        ~sa.and_(
            record_type == name,
            sa.or_(
                record_id.is_(None),
                _plain(record_id).not_in(_ids(_UNNAMED[name](reader.tenant_id))),
            ),
        )
        for name in types
        if name in _UNNAMED
    ]
    if reader.everything:
        return sa.and_(sa.true(), *silent)
    shown = sa.or_(
        sa.false(),
        *(
            sa.and_(record_type == name, _condition(reader, name, record_id))
            for name in types
        ),
    )
    never = [
        ~sa.and_(
            record_type.in_(sorted(_aliases(name))),
            _plain(record_id).in_(sorted(i.replace("-", "").lower() for i in ids)),
        )
        for name, ids in reader.hidden.items()
        if ids
    ]
    return sa.and_(shown, *never, *silent)


def may_read(reader: HistoryReader, record_type: str, record_id: str) -> bool:
    """The same rule for one record."""
    if (known := reader.answers.get((record_type, record_id))) is not None:
        return known
    ids = sa.literal(record_id, sa.String)
    condition = history_readable(
        reader, sa.literal(record_type, sa.String), ids, (record_type,)
    )
    return (
        reader.db.execute(sa.select(sa.literal(1)).where(condition)).first() is not None
    )


#: The most ids one question names.
_AT_ONCE = 500


def ask_together(reader: HistoryReader, pairs: Iterable[tuple[str, str]]) -> None:
    """Ask the rule once for each record type, for all of a page's references;
    `may_read` then answers from what was found."""
    if reader.everything:
        return
    wanted: dict[str, set[str]] = {}
    for record_type, record_id in pairs:
        if (record_type, record_id) not in reader.answers:
            wanted.setdefault(record_type, set()).add(record_id)
    for record_type, ids in sorted(wanted.items()):
        ordered = sorted(ids)
        for start in range(0, len(ordered), _AT_ONCE):
            part = ordered[start : start + _AT_ONCE]
            asked = sa.union_all(
                *(sa.select(sa.literal(one, sa.String).label("id")) for one in part)
            ).subquery()
            condition = history_readable(
                reader,
                sa.literal(record_type, sa.String),
                asked.c.id,
                (record_type,),
            )
            found = set(reader.db.scalars(sa.select(asked.c.id).where(condition)))
            for one in part:
                reader.answers[record_type, one] = one in found


def references(record_type: str, changes: Sequence[Any]) -> list[tuple[str, str]]:
    """The (type, id) pairs the field entries of one line point at."""
    found = []
    for change in changes:
        if isinstance(change, Mapping) and "field" in change:
            name = str(change["field"])
            for side in ("old", "new"):
                value = change.get(side)
                if isinstance(value, str) and _UUID.match(value):
                    found.append((_target(record_type, name) or "?", value))
    return found


def _target(record_type: str, column: str) -> str:
    """The type a column of ``record_type`` points at; "" where nothing says."""
    from dotmac_kernel.doctype import field_of, outside_links_of

    for _, table in _found(record_type):
        if column not in table.c:
            continue
        if outside := outside_links_of(table).get(column):
            return outside.kind
        said = field_of(table.c[column])
        if said is not None and said.link:
            return said.link
        for key in table.c[column].foreign_keys:
            return str(key.target_fullname).rpartition(".")[0]
    return ""


def history_changes(
    reader: HistoryReader, record_type: str, changes: Sequence[Any]
) -> tuple[list[Any], list[tuple[str, str]]]:
    """The field entries with each reference this person can't read said as
    changed, and the references they are shown, for :func:`history_shown`."""
    kept: list[Any] = []
    shown: list[tuple[str, str]] = []
    for change in changes:
        if isinstance(change, Mapping) and "field" in change:
            name = str(change["field"])
            for side in ("old", "new"):
                value = change.get(side)
                if not isinstance(value, str) or not _UUID.match(value):
                    continue
                target = _target(record_type, name)
                if may_read(reader, target or "?", value):
                    shown.append((target, value))
                else:
                    change = {"field": name, "private": True}
                    break
        kept.append(change)
    return kept, shown


def history_shown(reader: HistoryReader, rows: Iterable[tuple[str, str]]) -> None:
    """Write down what of these only ``sees_all`` shows, or refuse the read."""
    from dotmac_kernel.cache import TenantScope
    from dotmac_kernel.dataset_query import record_shown

    wanted: dict[str, set[UUID]] = {}
    for record_type, record_id in rows:
        if record_id and _UUID.match(record_id):
            for kind, _ in _found(record_type):
                wanted.setdefault(kind.code, set()).add(UUID(record_id))
    for code, ids in sorted(wanted.items()):
        record_shown(
            reader.db,
            TenantScope(reader.tenant_id),
            reader.viewer,
            code,
            sorted(ids),
        )


__all__ = [
    "HIDDEN",
    "TRAIL_RIGHT",
    "HistoryReader",
    "ask_together",
    "bind_record_trail",
    "declared_as",
    "history_changes",
    "history_readable",
    "history_shown",
    "history_unnamed",
    "history_word",
    "may_read",
    "record_trail",
    "references",
]


#: The right of a record's own history, on its staff page. It opens neither the
#: History page nor its file; who holds that page's right holds this one too.
TRAIL_RIGHT = "audit_history.read_record"
#: ``loader(ctx, types, record_id, *, limit, offset)``, newest first.
_TRAIL: list[Callable[..., Sequence[Any]]] = []


def bind_record_trail(loader: Callable[..., Sequence[Any]]) -> None:
    """The module that reads the history gives a record's page its lines."""
    _TRAIL[:] = [loader]


def types_of(code: str) -> list[str]:
    """Every type a line of this kind of record is written under: its table, its
    code and the words said with :func:`history_word`."""
    from dotmac_kernel.doctype import kinds_by_table

    said = {code}
    said.update(word for word, kinds in _WORDS.items() if code in kinds)
    said.update(
        name for name, (kind, _) in kinds_by_table().items() if kind.code == code
    )
    return sorted(t for t in said if any(kind.code == code for kind, _ in _found(t)))


def record_trail(
    code: str, ctx: Any, record_id: str, *, limit: int, offset: int
) -> Sequence[Any]:
    """One record's history, as the person may read it: found by its kind and
    its id, never by the id alone."""
    if not _TRAIL:
        return ()
    return _TRAIL[0](ctx, types_of(code), record_id, limit=limit, offset=offset)

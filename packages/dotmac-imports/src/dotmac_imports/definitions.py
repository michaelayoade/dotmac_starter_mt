"""Import kinds made from record definitions (``dotmac_kernel.doctype``).

A module that serves a record from its definition (``doctype_resource.resource``)
gets its import without saying anything more, unless the definition switches it
off. Rows are saved by ``import_rows``: the same action as the form, so the same
value rules and words. It takes the kind's import right and its change right.
The check is that very call, undone. Matching columns, the trial, all or nothing
and finding a linked record by its number or name are the engine's.

A kind a module declares itself under the same code wins.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import record_type
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    installed_datasets,
)
from dotmac_kernel.datasets import Dataset, Use
from dotmac_kernel.doctype import field_of
from dotmac_kernel.doctype_resource import (
    FileTaken,
    Resource,
    api_context,
    import_rows,
    send,
)
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.list_action import (
    ActionForbidden,
    ActionNotFound,
    NothingChanged,
)
from dotmac_kernel.lists import (
    ActionRefused,
    FieldErrors,
    ListContext,
    RecordChanged,
    rights_of,
)
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.needs import file_fields
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_own_fields import OwnField, own_fields
from dotmac_kernel.relationships import declared_kinds
from sqlalchemy.orm import Session

from dotmac_imports import recognition
from dotmac_imports.contracts import (
    FORBIDDEN_STATUSES,
    FieldDeclarationError,
    FieldSet,
    FieldSpec,
    ImportIssue,
    RowRejected,
    RowSkipped,
    normalize_column,
)
from dotmac_imports.documents import DocumentForm, LineForm
from dotmac_imports.kinds import (
    KINDS_POINT,
    ImportKind,
    ImportRecord,
    KindContext,
    Twins,
)
from dotmac_imports.take_back import Judged, TakeBack

logger = logging.getLogger(__name__)

_FIELD: Final = re.compile(r"[a-z][a-z0-9_]*")


def derived_kinds(refused: dict[str, str] | None = None) -> tuple[ImportKind, ...]:
    """One kind for each installed record served from its definition. A record's
    numbered lines are loaded with it, in the same file. A record that cannot
    have one is left out, logged and written in ``refused``; the others stay."""
    try:
        datasets = installed_datasets()
    except ContributionError:
        return ()
    found = []
    for data in datasets:
        resource = getattr(data.reader, "resource", None)
        if resource is None or resource.code != data.code:
            continue
        said = resource.model.__kind__
        if said.numbered or not said.import_right:
            continue
        # No create form: the system or its owner's commands make these, and
        # never a file.
        if not _made_by_hand(resource):
            continue
        if why := closed_to_files(resource):
            if refused is not None:
                refused[data.code] = why
            continue
        try:
            found.append(kind_of_resource(resource, data))
        except Exception as fault:
            # Fail closed: a definition a file cannot honour has no import, and
            # never takes the other imports with it.
            logger.warning("No import for %s", data.code, exc_info=True)
            if refused is not None:
                refused[data.code] = f"{type(fault).__name__}: {fault}"
    return tuple(found)


def _made_by_hand(resource: Resource) -> bool:
    return any(a.code == "create" for a in resource.kind.declared.spec.actions)


#: A step that moves money or stock, or posts to the books.
_MOVES: Final = frozenset({"book", "post", "pay", "reverse"})
_MOVES_WHY: Final = "It moves money or stock, or posts to the books: not from a file."
_DOCUMENT_WHY: Final = "A document its owner has not opened to files."


def closed_to_files(resource: Resource) -> str:
    """Why a file may not make this record; "" where it may. A step such as
    "approve" alone closes nothing: an import only makes the record, and takes
    no step on it."""
    said = resource.model.__kind__
    if said.never_from_file:
        return said.never_from_file
    if said.from_file:
        return ""
    parts = [resource, *_loaded_lines(resource)]
    if any(a.code in _MOVES for p in parts for a in p.kind.declared.spec.actions):
        return _MOVES_WHY
    return _DOCUMENT_WHY if len(parts) > 1 else ""


def not_by_file() -> list[tuple[str, tuple[str, str], str]]:
    """The records closed to files: their name, the rights an import of them
    would ask, and why."""
    try:
        datasets = installed_datasets()
    except ContributionError:
        return []
    found = []
    for data in datasets:
        resource = getattr(data.reader, "resource", None)
        if resource is None or resource.code != data.code:
            continue
        said = resource.model.__kind__
        if said.numbered or not said.import_right or not _made_by_hand(resource):
            continue
        if why := closed_to_files(resource):
            found.append((said.plural, (said.import_right, said.change), why))
    return sorted(found)


def _loaded_lines(resource: Resource) -> list[Resource]:
    """The lines a file of this record would carry."""
    return [
        line
        for line in resource.lines
        if line.model.__kind__.import_right and _made_by_hand(line)
    ]


#: An own field's kind, as the engine reads a cell; a choice comes as its name.
_OWN_TYPES: Final = {
    "text": "text",
    "number": "decimal",
    "date": "date",
    "yes_no": "boolean",
    "choice": "text",
}


def for_tenant(db: Session, tenant_id: UUID, kind: ImportKind) -> ImportKind:
    """``kind`` with the organisation's own fields, where it was made from a
    record definition. A kind a module declares writes what it says."""
    declared = active_contributions(KINDS_POINT)
    if any(isinstance(k, ImportKind) and k.code == kind.code for k in declared):
        return kind
    data = next((d for d in installed_datasets() if d.code == kind.code), None)
    resource = getattr(getattr(data, "reader", None), "resource", None)
    if data is None or resource is None:
        return kind
    mine = own_fields(SimpleNamespace(db=db, tenant_id=tenant_id), resource)
    return kind if not mine else kind_of_resource(resource, data, mine)


def _fields(resource: Resource, data: Dataset) -> tuple[FieldSpec, ...]:
    """The fields of the create form that are fields of the data."""
    table: Any = resource.model.__table__
    columns = {column.name: column for column in data.columns}
    out = []
    from_a_file = file_fields(resource.model.__kind__)  # type: ignore[attr-defined]
    for asked in resource.kind.declared.spec.action("create").fields:
        if asked.from_file is False:
            continue
        column = columns.get(asked.name)
        if column is None:
            out.append(_asked(asked))
            continue
        only: dict[str, Any] = {"required": asked.required or asked.name in from_a_file}
        currency = data.currencies.get(column.name)
        if currency is not None:
            only["currency_field"] = currency
        stored = table.c[column.name].type
        if isinstance(stored, sa.Numeric) and currency is None:
            only["decimals"] = stored.scale
        marked = replace(column, uses=(column.uses or Use(0)) | Use.LOAD)
        # A derived kind draws no list, so a field points at no list column.
        out.append(replace(FieldSpec.of(marked, **only), column_key=None))
    # what only a file says; the record's `whole_file` takes it out
    out.extend(_asked(asked) for asked in resource.file_asks)
    return tuple(out)


_ASKED_TYPES: Final = {
    "text": "text",
    "textarea": "text",
    "email": "text",
    "checkbox": "boolean",
    "date": "date",
    "number": "decimal",
}


def _asked(asked: Any) -> FieldSpec:
    """A question of the create form that is no column: a file fills it the
    same way. What can't be read from a cell is refused."""
    only: dict[str, Any] = {
        "required": asked.required,
        "label": asked.label.default,
        "label_id": asked.label.message_id,
    }
    if asked.kind == "select" and not callable(asked.options):
        only["value_type"] = "choice"
        only["choices"] = tuple(value for value, _ in asked.options)
        only["choice_words"] = tuple((v, w.default) for v, w in asked.options)
    elif asked.kind == "select" and asked.from_file:
        only["value_type"] = "text"
    elif asked.kind in _ASKED_TYPES:
        only["value_type"] = asked.value_type or _ASKED_TYPES[asked.kind]
        only["decimals"] = asked.decimals
    else:
        raise FieldDeclarationError(f"{asked.name!r} can't be filled from a file")
    return FieldSpec(asked.name, **only)


def chosen(said: str, offered: Sequence[tuple[str, Any]]) -> str | None:
    """The value of the one choice a cell names, by value or by name; None for
    no choice or more than one."""
    if any(value == said for value, _ in offered):
        return said
    wanted = said.strip().casefold()
    found = [
        value
        for value, word in offered
        if str(getattr(word, "default", word)).strip().casefold() == wanted
    ]
    return found[0] if len(found) == 1 else None


#: Where nothing says how exact an amount is; the owner's command decides.
_DECIMALS: Final = 6


def _readable_specs(specs: list[FieldSpec], money: bool) -> list[FieldSpec]:
    """A document's fields as one file can hold them: an amount whose currency
    is no column of the file is read as a plain figure, and two lines' columns
    with one name are told apart."""
    names = {spec.name for spec in specs}
    labels = Counter(spec.label.casefold() for spec in specs if "__" in spec.name)
    out = []
    for spec in specs:
        if spec.currency_field and spec.currency_field not in names:
            spec = replace(spec, currency_field=None, decimals=_DECIMALS)
        if (
            money
            and spec.value_type == "decimal"
            and spec.decimals is None
            and not spec.currency_field
        ):
            spec = replace(spec, decimals=_DECIMALS)
        if "__" in spec.name and labels[spec.label.casefold()] > 1:
            spec = replace(spec, label=f"{spec.label} ({spec.name.split('__')[1]})")
        out.append(spec)
    return out


def _safe_code(word: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", word.lower())[:60] or "refused"


def _not_a_state(spec: FieldSpec) -> FieldSpec:
    """A money import says of every choice whether it is the record's state. A
    form field is not, unless its name or values say a file may never set it."""
    if (
        spec.value_type not in ("choice", "boolean")
        or spec.state is not None
        or spec.holds_state
        or {normalize_column(v) for v in spec.choices} & FORBIDDEN_STATUSES
    ):
        return spec
    return replace(spec, state=False)


@dataclass(frozen=True)
class _Part:
    """The record, or one of its kinds of line, as the file holds it."""

    resource: Resource
    prefix: str
    #: File field name to the field of this part.
    names: dict[str, str]
    flags: frozenset[str]

    def given(self, row: Mapping[str, str]) -> dict[str, str]:
        out = {}
        for column, name in self.names.items():
            value = row.get(column, "")
            # An empty cell leaves the field to what the form opens with.
            if value == "":
                continue
            if name in self.flags:
                value = "1" if value == "true" else ""
            out[name] = value
        return out


def _change(
    context: KindContext,
    head: _Part,
    record_id: UUID,
    record: ImportRecord,
    keys: tuple[str, ...],
) -> None:
    """The record already there, changed by its own "Change" in the columns this
    row fills. A refusal is the engine's, at its row."""
    db = context.db
    tenant = db.get(Tenant, context.tenant_id)
    party = db.get(Party, context.actor_id)
    if tenant is None or party is None:
        raise RowRejected("not_available", "Not available")
    ctx = api_context(db, tenant, party, head.resource)
    spec = head.resource.kind.declared.spec
    offered = {f.name for f in spec.action("change").fields}
    given = {n: v for n, v in head.given(record.first).items() if n not in keys}
    row = record.row_numbers[0]
    if fixed := sorted(set(given) - offered):
        raise RowRejected(
            "never_changed",
            "This column is never changed after the record is made: leave it empty",
            field=fixed[0] if _FIELD.fullmatch(fixed[0]) else None,
            row=row,
        )
    step = db.begin_nested()
    try:
        version = spec.version.read(ctx, str(record_id)) if spec.version else None
        send(
            ctx,
            head.resource,
            "change",
            str(record_id),
            given,
            version,
            key=f"import:{context.run_id}:{row}:change",
        )
    except NothingChanged:
        step.rollback()
        raise RowSkipped(
            "nothing_to_change", "Already there and says the same: nothing to change"
        ) from None
    except (
        FieldErrors,
        ActionForbidden,
        ActionNotFound,
        ActionRefused,
        RecordChanged,
        DomainError,
    ):
        step.rollback()
        raise RowRejected(
            "change_refused", "This record can't be changed so", row=row
        ) from None
    step.commit()


def _whole(
    ctx: ListContext,
    resource: Resource,
    first: Mapping[str, str],
    held: Sequence[tuple[_Part, list[dict[str, str]], list[int]]],
    row: int,
) -> FileTaken | None:
    """What the owner says of the record and its lines together, before any of
    it is saved: a refusal names the line's row, else the record's first; or
    what the document is made as."""
    if resource.whole_file is None:
        return None
    lines = [
        (part, given, number)
        for part, rows, numbers in held
        for given, number in zip(rows, numbers, strict=True)
    ]
    said = resource.whole_file(
        ctx, first, [(part.resource.model.__kind__.code, v) for part, v, _ in lines]
    )
    if said is None:
        return None
    if isinstance(said, FileTaken):
        if len(said.lines) != len(lines):
            raise RowRejected("not_available", "Not available", row=row)
        return said
    field = said.field
    if said.line is not None:
        part, _, row = lines[said.line]
        field = f"{part.prefix}{field}" if field else ""
    raise RowRejected(
        _safe_code(said.code),
        said.message[:200],
        field=field if _FIELD.fullmatch(field) else None,
        row=row,
    )


def _check_written(model: Any, written: Mapping[str, str]) -> None:
    """What ``whole_file`` writes on the record is set past every command, so it
    is a text of the kind that no form asks, and nothing else: a state, an amount
    or a misspelt name stops the load."""
    for name in written:
        column = model.__table__.columns.get(name)
        said = None if column is None else field_of(column)
        if (
            column is None
            or said is None
            or not isinstance(column.type, sa.String)
            or isinstance(column.type, sa.Enum)
            or (said.uses and said.uses & (Use.CREATE | Use.CHANGE))
        ):
            raise ValueError(f"{model.__name__}: a file may not write {name!r}")


def _save(
    context: KindContext,
    head: _Part,
    lines: tuple[_Part, ...],
    record: ImportRecord,
) -> list[str]:
    """``import_rows`` for the record and then its lines, all or nothing; a
    refusal is raised as the engine's, at its row."""
    db = context.db
    tenant = db.get(Tenant, context.tenant_id)
    party = db.get(Party, context.actor_id)
    if tenant is None or party is None:
        raise RowRejected("not_available", "Not available")
    ctx = api_context(db, tenant, party, head.resource)
    first = head.given(record.first)
    for row, number in zip(record.rows, record.row_numbers, strict=True):
        if any(first.get(n) != v for n, v in head.given(row).items()):
            raise RowRejected(
                "header_differs",
                "The rows of one record say different things about it",
                row=number,
            )
    key = f"import:{context.run_id}:{record.row_numbers[0]}"
    for asked in head.resource.kind.declared.spec.action("create").fields:
        if not (asked.from_file and callable(asked.options) and asked.name in first):
            continue
        value = chosen(first[asked.name], asked.options(ctx))
        if value is None:
            raise RowRejected(
                "not_a_choice",
                "That is not one of the choices",
                field=asked.name,
                row=record.row_numbers[0],
            )
        first[asked.name] = value

    def load(
        part: _Part, rows: list[dict[str, str]], numbers: list[int], once: str
    ) -> list[str]:
        made, refused = import_rows(ctx, part.resource, rows, key=once)
        if not refused:
            return made
        said = refused[0]
        field = f"{part.prefix}{said.field}" if said.field else ""
        raise RowRejected(
            _safe_code(said.word),
            said.text[:200],
            field=field if _FIELD.fullmatch(field) else None,
            row=numbers[said.row - 1],
        )

    held = []
    for part in lines:
        rows, numbers = [], []
        for row, number in zip(record.rows, record.row_numbers, strict=True):
            if given := part.given(row):
                rows.append(given)
                numbers.append(number)
        held.append((part, rows, numbers))
    written: Mapping[str, str] = {}
    if taken := _whole(ctx, head.resource, first, held, record.row_numbers[0]):
        first, written = dict(taken.record), taken.written
        _check_written(head.resource.model, written)
        said = iter(taken.lines)
        made_as = []
        for part, _, numbers in held:
            kept = [(given, n) for n in numbers if (given := next(said)) is not None]
            made_as.append(
                (part, [dict(given) for given, _ in kept], [n for _, n in kept])
            )
        held = made_as

    step = db.begin_nested()
    try:
        made = load(head, [first], [record.row_numbers[0]], key)
        for part, rows, numbers in held:
            owner = part.resource.model.__kind__.parent
            if rows:
                rows = [{**given, owner: made[0]} for given in rows]
                load(part, rows, numbers, f"{key}:{part.prefix}")
        if written:
            saved: Any = db.get(head.resource.model, UUID(made[0]))
            for name, value in written.items():
                setattr(saved, name, value)
            db.flush()
    except BaseException:
        step.rollback()
        raise
    step.commit()
    return made


# ── taking a line back ──────────────────────────────────────────────────────


def _referring(model: Any) -> list[tuple[sa.Table, sa.Column[Any]]]:
    """Every column that can point at a record of ``model``: the database's
    keys, and the links and references the definitions say."""
    table: Any = model.__table__
    code = model.__kind__.code
    found: dict[tuple[str, str], tuple[sa.Table, sa.Column[Any]]] = {}
    for other in table.metadata.tables.values():
        for key in other.foreign_key_constraints:
            if key.referred_table is not table:
                continue
            for element in key.elements:
                if element.column.name == "id":
                    column = element.parent
                    found[(other.fullname, column.name)] = (other, column)
    for _, other in declared_kinds().values():
        for column in other.columns:
            said = field_of(column)
            if said is None:
                continue
            target = said.link or said.of.rsplit(".", 1)[-1]
            if not target and said.outside is not None:
                target = said.outside.kind
            if target == code:
                found[(other.fullname, column.name)] = (other, column)
    return list(found.values())


def _own_lines(resource: Resource) -> tuple[tuple[sa.Table, str], ...]:
    """``(table, its link to the record)`` of each of the record's kinds of line."""
    return tuple(
        (line.model.__table__, line.model.__kind__.parent)  # type: ignore[attr-defined]
        for line in resource.lines
    )


def _used(
    db: Session,
    tenant_id: UUID,
    model: Any,
    record_ids: Sequence[UUID],
    since: datetime,
    mine: frozenset[UUID],
    lines: tuple[tuple[sa.Table, str], ...] = (),
    ended: frozenset[UUID] = frozenset(),
) -> dict[UUID, list[str]]:
    """Per record, the tables holding something that points at it and is not the
    import's own. Its own lines, told by their link to it, are part of it. Any
    other row of that save carries exactly its time; every other row counts,
    however old: it may have been pointed here since. ``ended``: records of the
    same kind this run took back already, which hold nothing any more."""
    used: dict[UUID, set[str]] = {}
    own = {(table.fullname, link) for table, link in lines}
    connection = db.connection()
    for table, column in _referring(model):
        if (table.fullname, column.name) in own:
            continue
        if not sa.inspect(connection).has_table(table.name, schema=table.schema):
            continue
        where = [column.in_(record_ids)]
        if "tenant_id" in table.c:
            where.append(table.c.tenant_id == tenant_id)
        if "created_at" in table.c:
            made = table.c.created_at
            where.append(sa.or_(made.is_(None), made != since))
        if table is model.__table__:
            where.append(table.c.id.not_in(mine | ended))
        for found in db.scalars(sa.select(column).where(*where).distinct()):
            used.setdefault(UUID(str(found)), set()).add(table.name.replace("_", " "))
    return {record_id: sorted(names) for record_id, names in used.items()}


def _used_in(
    db: Session,
    tenant_id: UUID,
    model: Any,
    record_id: UUID,
    since: datetime,
    mine: frozenset[UUID],
    lines: tuple[tuple[sa.Table, str], ...] = (),
) -> list[str]:
    """`_used` of one record."""
    found = _used(db, tenant_id, model, (record_id,), since, mine, lines)
    return found.get(record_id, [])


def _history(tenant_id: UUID, ids: Sequence[UUID], since: datetime) -> list[Any]:
    """Lines of the history about these records, written after the save that
    made them. Read by when a line was written (the database's clock, one time
    for a whole save), not by when it says the thing happened."""
    return [
        AuditEvent.tenant_id == tenant_id,
        AuditEvent.entity_id.in_([str(one) for one in ids]),
        AuditEvent.created_at > since,
    ]


def _changed_since(
    db: Session, tenant_id: UUID, record_id: UUID, since: datetime
) -> bool:
    """Any line in the history about this record since the save that made it."""
    found = db.scalar(
        sa.select(AuditEvent.id)
        .where(*_history(tenant_id, (record_id,), since))
        .limit(1)
    )
    return found is not None


def _changed(
    db: Session,
    tenant_id: UUID,
    record_ids: Sequence[UUID],
    since: datetime,
    lines: tuple[tuple[sa.Table, str], ...],
) -> frozenset[UUID]:
    """Which of these records were changed since: themselves or a line of
    theirs, one added afterwards included."""
    if not record_ids:
        return frozenset()
    of = {one: one for one in record_ids}
    for table, link in lines:
        query = sa.select(table.c.id, table.c[link]).where(
            table.c[link].in_(record_ids), table.c.tenant_id == tenant_id
        )
        for line_id, record_id in db.execute(query):
            of[line_id] = record_id
    found = db.scalars(
        sa.select(AuditEvent.entity_id)
        .where(*_history(tenant_id, tuple(of), since))
        .distinct()
    )
    return frozenset(of[UUID(str(one))] for one in found)


def _used_by_lines(
    db: Session,
    tenant_id: UUID,
    record_ids: Sequence[UUID],
    since: datetime,
    lines: Sequence[Any],
) -> dict[UUID, list[str]]:
    """What points at one of a record's lines: a receipt's line at an order's."""
    used: dict[UUID, set[str]] = {}
    for line in lines:
        table, link = line.model.__table__, line.model.__kind__.parent
        of = dict(
            db.execute(
                sa.select(table.c.id, table.c[link]).where(
                    table.c[link].in_(record_ids), table.c.tenant_id == tenant_id
                )
            ).all()
        )
        if not of:
            continue
        found = _used(db, tenant_id, line.model, list(of), since, frozenset(of))
        for line_id, names in found.items():
            used.setdefault(of[line_id], set()).update(names)
    return {record_id: sorted(names) for record_id, names in used.items()}


def _files(db: Session, tenant_id: UUID, code: str, record_id: UUID) -> bool:
    """Whether the files module says the record has a file."""
    road = record_files_road()
    if road is None or road.count is None:
        return False
    return bool(road.count(db, tenant_id, code, record_id))


def why_not(
    *,
    seen: bool,
    ended: bool,
    changed: bool,
    used: Sequence[str],
    how: str,
    stands: str = "",
) -> str:
    """Why one made record stays; empty when it is taken back."""
    if not seen:
        return "It is gone, or you may not see it."
    if ended:
        return f"Already {how.lower()}."
    if stands:
        return stands
    if used:
        return f"Already used ({', '.join(used)})."
    if changed:
        return "It was changed since the import."
    return ""


def _take_back(resource: Resource, money: bool) -> TakeBack | None:
    said = resource.taken_back
    # money only where its owner says what an untouched draft is
    if said is None or (money and said.draft is None):
        return None
    model: Any = resource.model

    def _asker(context: KindContext) -> Any:
        tenant = context.db.get(Tenant, context.tenant_id)
        party = context.db.get(Party, context.actor_id)
        if tenant is None or party is None:
            raise RowRejected("not_available", "Not available")
        return api_context(context.db, tenant, party, resource)

    own_lines = _own_lines(resource)

    def judge(
        context: KindContext, result: Mapping[str, object], since: datetime
    ) -> list[Judged]:
        ids = [UUID(str(one)) for one in result.get("ids", ())]  # type: ignore[attr-defined]
        if not ids:
            return []
        db, tenant_id = context.db, context.tenant_id
        ctx = _asker(context)
        seen: Any = (
            resource.reader.records(ctx, [str(one) for one in ids])
            if ctx.can(model.__kind__.read)
            else {}
        )
        rows = {
            row.id: row for row in db.scalars(sa.select(model).where(model.id.in_(ids)))
        }
        visible = [i for i in ids if i in rows and seen.get(str(i)) is not None]
        used: dict[UUID, list[str]] = {}
        changed: frozenset[UUID] = frozenset()
        if visible:
            mine = frozenset(ids)
            ended = frozenset(
                row.id
                for row in db.scalars(
                    sa.select(model).where(model.id.in_(context.gone))
                )
                if said.done(row)
            )
            used = _used(db, tenant_id, model, visible, since, mine, own_lines, ended)
            below = _used_by_lines(db, tenant_id, visible, since, resource.lines)
            for record_id, names in below.items():
                used[record_id] = sorted({*used.get(record_id, ()), *names})
            if said.draft:
                for record_id in visible:
                    if _files(db, tenant_id, resource.code, record_id):
                        used.setdefault(record_id, []).append("files")
            changed = _changed(db, tenant_id, visible, since, own_lines)
        spec = resource.kind.declared.spec
        needed = rights_of(spec.action(said.step).permission) if said.step else ()
        may = all(ctx.can(right) for right in needed)
        out = []
        for record_id in ids:
            shown = seen.get(str(record_id))
            there = record_id in visible
            name = str(shown.get(model.__kind__.title) or "") if shown else ""
            stands = ""
            if there and not may:
                stands = "You may not do this to it."
            elif there and said.draft and not said.draft(rows[record_id]):
                stands = "It is no longer a draft."
            elif there and said.stands:
                stands = said.stands(ctx, record_id)
            version = ""
            if there and said.draft and spec.version:
                version = str(spec.version.read(ctx, str(record_id)) or "")
            why = why_not(
                seen=there,
                ended=there and said.done(rows[record_id]),
                stands=stands,
                changed=record_id in changed,
                used=used.get(record_id, ()),
                how=said.how,
            )
            out.append(Judged(record_id, name or str(record_id), why, version))
        return out

    def back(context: KindContext, one: Judged, key: str, reason: str) -> None:
        said.back(_asker(context), resource, one.record_id, key, reason)

    def hold(context: KindContext, record_ids: Sequence[UUID]) -> None:
        context.db.execute(
            sa.select(model.id)
            .where(model.id.in_(record_ids), model.tenant_id == context.tenant_id)
            .order_by(model.id)
            .with_for_update()
        )

    return TakeBack(
        said.how,
        said.instead,
        judge,
        back,
        record_type(model.__table__),
        drafts_only=said.draft is not None,
        hold=hold if said.draft else None,
    )


def kind_of_resource(
    resource: Resource, data: Dataset, mine: Sequence[OwnField] = ()
) -> ImportKind:
    """The import of one record served from its definition, with its lines."""
    model: Any = resource.model
    said = model.__kind__
    # Lines whose loading is switched off are left out of the file, and so are
    # lines nobody adds by hand (a year's periods are made with their year).
    loaded = [line for line in resource.lines if line.model.__kind__.import_right]
    line_kinds = _loaded_lines(resource)
    own = _fields(resource, data) + tuple(
        FieldSpec(
            item.name,
            required=item.required,
            label=item.label,
            value_type=_OWN_TYPES[item.kind],
            private=item.private,
        )
        for item in mine
    )
    money = (
        said.file_money
        or bool(data.currencies)
        or any(line.data.currencies for line in loaded)
    )
    one = recognition.one_column(said, model.__table__, own)
    # What a file must always give and tells two records apart groups its rows.
    needs = file_fields(said)
    key = recognition.key_of(said, model.__table__, frozenset(s.name for s in own))
    keyed = tuple(f for f, _ in key) if all(f in needs for f, _ in key) else ()
    if line_kinds:
        # Later rows of a record leave its own fields empty.
        own = tuple(
            spec
            if spec.value_type == "text" or spec.name in needs
            else replace(spec, required=False)
            for spec in own
        )
    specs = list(own)
    head = _Part(
        resource,
        "",
        {spec.name: spec.name for spec in own},
        frozenset(
            s.name
            for s in own
            if s.value_type == "boolean" and not s.name.startswith("own_")
        ),
    )
    lines = []
    forms: list[LineForm] = []
    rights: list[str] = [said.change]
    for line in line_kinds:
        of = line.model.__kind__
        prefix = f"{of.code}__"
        names, flags = {}, set()
        for spec in _fields(line, line.data):
            if spec.name == of.parent:
                continue
            column = prefix + spec.name
            names[column] = spec.name
            if spec.value_type == "boolean":
                flags.add(spec.name)
            currency = spec.currency_field
            specs.append(
                replace(
                    spec,
                    name=column,
                    label=f"{of.name}: {spec.label or spec.name}",
                    label_id="",
                    aliases=frozenset(),
                    required=False,
                    currency_field=prefix + currency if currency else None,
                )
            )
        lines.append(_Part(line, prefix, names, frozenset(flags)))
        headings = {
            column.name: getattr(column.label, "default", column.label)
            for column in line.data.columns
        }
        forms.append(LineForm(of.name, headings[of.parent], headings.get(of.line, "")))
        rights += [of.import_right, of.change]
    specs = _readable_specs(specs, money)
    if money:
        specs = [_not_a_state(spec) for spec in specs]
    # An optional box that says something was approved or paid, or is named like
    # a state with nothing saying what a new record may start with: the file has
    # no column for it, and the form's own start stands.
    specs = [s for s in specs if s.required or s.state is not None or not s.holds_state]
    record_key: tuple[str, ...] = ()
    if lines:
        # What makes rows one record: its own number, else one the file gives.
        if keyed:
            record_key = keyed
        elif one is None:
            specs.append(FieldSpec("document", required=True, label="Document"))
            record_key = ("document",)
        else:
            record_key = (one,)
    parts = tuple(lines)
    by = recognition.Recognition.of(resource, data, specs, line_kinds, money)

    def check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
        found = by.record(context, record)
        if found is not None and found.why:
            raise RowSkipped("which_record", f"{found.why} The row waits.")
        if found is not None and not (by.changes and by.named(context, record)):
            raise RowSkipped("record_already_exists", by.there(record, found))
        if found is None and not by.complete(record):
            if context.choices.get(recognition.EVERY_NEW) != "yes":
                return (recognition.SAY_EVERY_NEW,)
            alike = by.alike(context, record)
            if alike is not None and not by.named(context, record):
                raise RowSkipped("looks_the_same", by.waits(record, alike))
        step = context.db.begin_nested()
        try:
            if found is not None and found.id is not None:
                _change(context, head, found.id, record, by.fields)
            else:
                _save(context, head, parts, record)
        except RowRejected as rejected:
            return (rejected.issue,)
        finally:
            if step.is_active:
                step.rollback()
        return ()

    def write(context: KindContext, record: ImportRecord) -> dict[str, object]:
        found = by.record(context, record)
        if found is None:
            return {"ids": _save(context, head, parts, record)}
        if found.id is None or not (by.changes and by.named(context, record)):
            raise RowRejected("changed_since_check", "Look at the file again")
        _change(context, head, found.id, record, by.fields)
        # not among "ids": an undo never ends a record that was there before
        return {"changed": [str(found.id)]}

    def exists(context: KindContext, record: ImportRecord) -> bool:
        return False  # `check` says it, with the record's name

    return ImportKind(
        code=resource.code,
        name=said.plural,
        permission=said.import_right,
        also=tuple(dict.fromkeys(rights)),
        fields=FieldSet(tuple(specs)),
        record_key=record_key,
        check=check,
        write=write,
        identity=by.identity,
        exists=exists,
        recognised_by=by.said,
        notes=tuple(word.default for word in resource.file_notes),
        makes=(resource.code, *(part.resource.code for part in parts)),
        twins=Twins(by.twin, by.asks_twin),
        choices=by.choices,
        money=money,
        take_back=_take_back(resource, money),
        good_rows_permitted=not money,
        documents=(
            DocumentForm(tuple(forms), needs_document=one is None and not keyed)
            if forms
            else None
        ),
    )

"""How a row of a file is known to be a record already there.

1. The table has exactly one unique rule of its own, beside the company and the
   id, and the file holds its columns: that rule.
2. Else the record's definition says which fields (``same_record``).
3. Else nothing says it: the person says "every row is new", and a row that
   looks like a record there waits until the person names it.

A row found there is left out unless the person names it; then only the columns
the file fills are changed. Nothing is guessed and nothing changed unasked.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from dotmac_kernel.datasets import Dataset
from dotmac_kernel.display import company_zone, moment_of
from dotmac_kernel.doctype_resource import Resource, api_context
from dotmac_kernel.models import Party, Tenant

from dotmac_imports.contracts import FieldSpec
from dotmac_imports.kinds import FileChoice, ImportIssue, ImportRecord, KindContext

#: A record so ended does not stand in the way of another.
_GONE: Final = ("cancelled", "reversed", "void")

EVERY_NEW: Final = "every_row_new"
NAMED: Final = "rows_named"
SAY_EVERY_NEW: Final = ImportIssue(
    "say_every_row_new",
    "Nothing says whether this row is already there: choose 'Every row is new'",
)


@dataclass(frozen=True, slots=True)
class Found:
    id: UUID | None
    #: Its title, or that the person may not see it.
    name: str
    #: Why the program can't tell which record the row is; the row then waits.
    why: str = ""


def own_rules(table: Any) -> list[tuple[tuple[str, ...], bool]]:
    """The unique rules beside the company and the id: their columns, and
    whether each holds for every row."""
    rules: dict[tuple[str, ...], bool] = {}
    for held in table.constraints:
        if isinstance(held, sa.UniqueConstraint):
            rules[tuple(c.name for c in held.columns)] = True
    for index in table.indexes:
        if index.unique:
            names = tuple(getattr(e, "name", None) or "" for e in index.expressions)
            part = index.dialect_options["postgresql"].get("where") is not None
            rules[names] = not part and "" not in names
    out: dict[tuple[str, ...], bool] = {}
    for columns, whole in rules.items():
        kept = tuple(c for c in columns if c != "tenant_id")
        if kept and "id" not in kept:
            out[kept] = whole
    return list(out.items())


def key_of(
    said: Any, table: Any, fields: frozenset[str]
) -> tuple[tuple[str, str], ...]:
    """``(field of the file, column)`` of what says two records are the same;
    empty where nothing does."""
    if said.same_record:
        # a trailing "#": only letters and digits tell the two apart
        pairs = (word.removesuffix("#").partition(":") for word in said.same_record)
        key = tuple((field, column or field) for field, _, column in pairs)
    else:
        rules = own_rules(table)
        if len(rules) != 1 or not rules[0][1]:
            return ()
        key = tuple((column, column) for column in rules[0][0])
        if said.a_party and all(column.endswith("name") for _, column in key):
            return ()
    return key if all(field in fields for field, _ in key) else ()


def one_column(said: Any, table: Any, own: Sequence[FieldSpec]) -> str | None:
    """The one field of a record with lines that makes its rows one record: its
    rule's, where every row must fill it. Else the file says "Document"."""
    key = key_of(said, table, frozenset(s.name for s in own))
    if len(key) != 1 or not any(s.name == key[0][0] and s.required for s in own):
        return None
    return key[0][0]


@dataclass(frozen=True, slots=True)
class Recognition:
    resource: Resource
    data: Dataset
    #: ``(field, column)`` of the rule; empty in the third case.
    key: tuple[tuple[str, str], ...]
    #: What a row is compared by to say it looks like a record there.
    look: tuple[str, ...]
    #: Fields compared by their letters and digits only.
    loose: frozenset[str]
    #: A field of the rule may be left empty: such a row is asked about.
    optional: bool
    #: A record found may be changed: it has a "Change" and no lines.
    changes: bool
    said: str

    @classmethod
    def of(
        cls,
        resource: Resource,
        data: Dataset,
        specs: Sequence[FieldSpec],
        lines: Sequence[Resource],
        money: bool = False,
    ) -> Recognition:
        table: Any = resource.model.__table__
        kind = resource.model.__kind__
        fields = {s.name: s for s in specs if "__" not in s.name}
        key = key_of(kind, table, frozenset(fields))
        held = [n for n in fields if n in table.c]
        title = kind.title if kind.title in held else ""
        look = (title,) if title else tuple(n for n in held if fields[n].required)
        headings = {
            c.name: str(getattr(c.label, "default", c.label)) for c in data.columns
        }
        said = ", ".join(
            headings.get(column) or fields[field].label or field
            for field, column in key
        )
        return cls(
            resource,
            data,
            key,
            look or tuple(held),
            frozenset(
                word.removesuffix("#").partition(":")[0]
                for word in kind.same_record
                if word.endswith("#")
            ),
            any(not fields[field].required for field, _ in key),
            not lines
            and not money
            # a change that opens with what is there keeps the columns not filled
            and any(
                a.code == "change" and a.initial is not None
                for a in resource.kind.declared.spec.actions
            ),
            said,
        )

    @property
    def fields(self) -> tuple[str, ...]:
        return tuple(field for field, _ in self.key)

    @property
    def choices(self) -> tuple[FileChoice, ...]:
        out = []
        asks = self.optional or not self.key
        if asks:
            out.append(
                FileChoice(
                    EVERY_NEW,
                    "Every row is new",
                    "choice",
                    required=False,
                    options=lambda db, tenant: [("yes", "Yes")],
                )
            )
        if self.changes or asks:
            added = "to add although one looks the same"
            if self.changes:
                what = "already there to change"
                if asks:
                    what += f", or {added}"
            else:
                what = added
            label = f"Rows {what} (row numbers, or all)"
            out.append(FileChoice(NAMED, label, required=False))
        return tuple(out)

    def complete(self, record: ImportRecord) -> bool:
        return bool(self.key) and all(
            record.first.get(field, "").strip() for field, _ in self.key
        )

    def identity(self, record: ImportRecord) -> str:
        if not self.complete(record):
            return f"row:{record.row_numbers[0]}"
        return "\x1f".join(
            _squashed(record.first[f])
            if f in self.loose
            else record.first[f].strip().lower()
            for f, _ in self.key
        )

    def named(self, context: KindContext, record: ImportRecord) -> bool:
        """The person named this row, to change what is there or to add it."""
        said = context.choices.get(NAMED, "").strip().lower()
        words = said.replace(",", " ").split()
        return said == "all" or str(record.row_numbers[0]) in words

    def twin(self, record: ImportRecord) -> str | None:
        """All a row says, where no rule tells it from an equal one."""
        if self.complete(record):
            return None
        return "\x1e".join(
            "\x1f".join(f"{n}={v.strip().lower()}" for n, v in sorted(row.items()))
            for row in record.rows
        )

    def asks_twin(
        self, context: KindContext, record: ImportRecord, first: int
    ) -> ImportIssue | None:
        if self.named(context, record):
            return None
        return ImportIssue(
            "same_as_earlier_row",
            f"The same as row {first}. It waits: to add it too, name row "
            f"{record.row_numbers[0]} and check again.",
        )

    def there(self, record: ImportRecord, found: Found) -> str:
        said = f"Already there: {found.name}."
        if self.changes:
            said += f" To change it, name row {record.row_numbers[0]} and check again."
        return said

    def waits(self, record: ImportRecord, found: Found) -> str:
        said = found.why or f"Looks the same as {found.name}."
        return (
            f"{said} It waits: to add it, name row {record.row_numbers[0]} "
            "and check again."
        )

    def record(self, context: KindContext, record: ImportRecord) -> Found | None:
        """The record the rule says this row is."""
        if not self.complete(record):
            return None
        return self._search(context, record, self.key, before=False)

    def alike(self, context: KindContext, record: ImportRecord) -> Found | None:
        """A record there before this import that looks like the row."""
        filled = tuple(
            (name, name) for name in self.look if record.first.get(name, "").strip()
        )
        if not filled:
            return None
        return self._search(context, record, filled, before=True)

    def _search(
        self,
        context: KindContext,
        record: ImportRecord,
        by: tuple[tuple[str, str], ...],
        *,
        before: bool,
    ) -> Found | None:
        model: Any = self.resource.model
        table: Any = model.__table__
        where = [table.c.tenant_id == context.tenant_id]
        loose = [(f, c) for f, c in by if f in self.loose]
        zone = None
        for field, column in by:
            if field in self.loose:
                continue
            held = table.c[column]
            if isinstance(held.type, sa.DateTime):
                zone = zone or company_zone(context.db, context.tenant_id)
            said = _equals(held, record.first.get(field, ""), zone)
            if said is None:
                # never "not there": nobody can say
                return Found(None, "", f"{column} can't be compared.")
            where.append(said)
        if "status" in table.c:
            status = sa.func.lower(sa.cast(table.c.status, sa.String))
            where.append(status.not_in(_GONE))
        if before and "created_at" in table.c:
            # not the rows this same save wrote
            where.append(table.c.created_at < sa.func.current_timestamp())
        columns = [table.c[column] for _, column in by]
        query = sa.select(table.c.id, *columns).where(*where)
        if not loose:
            # the database may keep apart what differs in capitals or spaces
            query = query.limit(20)
        found = [
            row
            for row in context.db.execute(query)
            if all(
                _squashed(str(row[n] or "")) == _squashed(record.first[field])
                for n, (field, _) in enumerate(by, start=1)
                if field in self.loose
            )
        ]
        if len(found) > 1 and not before:
            exact = [
                row
                for row in found
                if all(
                    str(row[n]) == record.first[field]
                    for n, (field, _) in enumerate(by, start=1)
                )
            ]
            if len(exact) != 1:
                names = " and ".join(self._name(context, row[0]) for row in found[:2])
                return Found(None, "", f"Two records match: {names}.")
            found = exact
        if not found:
            return None
        return Found(found[0][0], self._name(context, found[0][0]))

    def _name(self, context: KindContext, record_id: UUID) -> str:
        """Its title, where this person may see the record."""
        tenant = context.db.get(Tenant, context.tenant_id)
        party = context.db.get(Party, context.actor_id)
        kind = self.resource.model.__kind__
        if tenant is not None and party is not None:
            ctx = api_context(context.db, tenant, party, self.resource)
            if ctx.can(kind.read):
                seen = self.resource.reader.records(ctx, [str(record_id)])
                shown = seen.get(str(record_id))
                if shown and shown.get(kind.title):
                    return str(shown[kind.title])
        return "a record already there"


def _squashed(said: str) -> str:
    """As booking a supplier's bill compares numbers: signs and spaces don't count."""
    kept = "".join(c for c in said.upper() if c.isalnum())
    return kept or said.strip().upper()


def _equals(held: Any, said: str, zone: ZoneInfo | None = None) -> Any:
    """The column holding what the cell says; None when it can't be read."""
    value = said.strip()
    if not value:
        return None
    try:
        if isinstance(held.type, sa.Uuid):
            return held == UUID(value)
        if isinstance(held.type, sa.Boolean):
            return held.is_(value.lower() == "true")
        if isinstance(held.type, sa.DateTime):
            return held == moment_of(value, zone) if zone else None
        if isinstance(held.type, sa.Date):
            return held == date.fromisoformat(value)
        if isinstance(held.type, sa.Integer | sa.Numeric) and not isinstance(
            held.type, sa.Enum
        ):
            return held == Decimal(value)
    except (ValueError, InvalidOperation):
        return None
    return sa.func.lower(sa.func.trim(sa.cast(held, sa.String))) == value.lower()


__all__ = [
    "EVERY_NEW",
    "NAMED",
    "SAY_EVERY_NEW",
    "Found",
    "Recognition",
    "key_of",
    "one_column",
    "own_rules",
]

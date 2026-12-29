"""One reader for a data object, from one declared query.

A list declares its model, which expression gives which field, what each filter
means and the order; ``query_dataset`` returns an ordinary ``Dataset`` whose
reader does the rest. The reader only reads, and invents no field and no filter.

* **Organisation:** always the scope's, on top of row-level security.
* **Who sees what:** declared, one of two ways. Either a permission whose holder
  sees every record, with ``own``: the condition for everyone else. Or
  ``every_reader_sees_all``. A missing condition refuses.
* **Records:** joins are outer joins onto a unique key, so none drops or repeats
  a record.
* **One query:** ``filtered_query`` applies organisation, ``own``, filters, ids
  and period. The count and the pages are built on it.
* **Pages** go forward on the declared order, the key last. Empty values come
  last in both directions. The cursor holds the values of the order and the last
  record's key, so it may stand in a page link: the key must say nothing (a
  random id, never a name or a number that means something). Of a private field
  of the order it holds no value, only a keyed fingerprint, and the value is
  read again; the list starts again when it changed. A cursor is signed, and it
  is refused when changed, old, too large or put to another question.
* **One moment:** a condition that depends on today uses the question's
  ``moment``; the cursor carries it to the following pages.
* **No written SQL:** ``text``, ``literal_column``, ``sqlalchemy.column`` and
  ``table``, columns of subqueries and whole rows are refused, since nothing
  could see which fields they read. Of SQL functions only those listed as giving
  one value per row are taken.

Totals, records with lines, layouts and writing are not here.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import time as clock
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from enum import Enum
from typing import Any, Final
from urllib.parse import urlencode
from uuid import UUID

from sqlalchemy import (
    Alias,
    ColumnElement,
    Select,
    Table,
    TableClause,
    UniqueConstraint,
    and_,
    bindparam,
    cast,
    false,
    func,
    inspect,
    literal,
    or_,
    select,
    type_coerce,
    types,
)
from sqlalchemy import (
    cast as sql_cast,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    BooleanClauseList,
    ClauseElement,
    ColumnClause,
    Extract,
    Grouping,
    TableValuedColumn,
    TextClause,
    UnaryExpression,
)
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.sql.schema import Column
from sqlalchemy.sql.selectable import (
    CTE,
    Exists,
    ScalarSelect,
    SelectBase,
    Subquery,
)
from sqlalchemy.sql.util import ClauseAdapter

from dotmac_kernel import contributions, private_reads
from dotmac_kernel.audit_columns import holds_secret, looks_secret
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.datasets import (
    NONE_VALUE,
    ON_ROAD,
    OWN,
    STAFF,
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    LinesOf,
    RelatedColumns,
    ShownTo,
    SourceColumn,
    SourceFilter,
    Use,
    Viewer,
    accounts_of,
    dated_accounts,
    id_set_refusal,
    installed_record,
    integer_of,
    number_of,
    refuse_reserved_names,
)
from dotmac_kernel.doctype import field_of, kind_named, kind_of, seen_through
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.query import escape_like
from dotmac_kernel.record_secrets import Secret
from dotmac_kernel.web_surfaces import CUSTOMER, LocalizedText

logger = logging.getLogger(__name__)

#: A condition, or one that needs today's date in the app's zone.
Condition = ColumnElement[bool] | Callable[[date], ColumnElement[bool]]

_ORDER: Final = "_order_"
_KEY: Final = "_key"
_STALE: Final = "the cursor no longer holds: start the list again"
#: In a cursor, the mark of a value it does not carry, before its fingerprint.
_HIDDEN: Final = "k"
_CURSOR_SECONDS: Final = 3600
#: The longest cursor read or given.
_CURSOR_MOST: Final = 65_536
#: The SQL functions that give one value for each row. A declaration may use no
#: other; see ``allow_row_function``.
_ROW_FUNCTIONS: Final = frozenset(
    "lower upper coalesce char_length concat date date_trunc date_part "
    "round floor ceil ceiling trunc replace current_date timezone".split()
)
_added: set[str] = set()
#: Names that are never a plain row function: SQL constructs, functions that
#: give several rows, aggregates and window functions.
_NOT_ROW_FUNCTIONS: Final = frozenset(
    # constructs
    "any all some exists array row "
    # several rows or a record
    "unnest generate_series generate_subscripts json_array_elements "
    "json_array_elements_text jsonb_array_elements jsonb_array_elements_text "
    "json_each json_each_text jsonb_each jsonb_each_text json_object_keys "
    "jsonb_object_keys json_path_query jsonb_path_query jsonb_path_query_tz "
    "json_to_record json_to_recordset jsonb_to_record jsonb_to_recordset "
    "json_populate_record json_populate_recordset jsonb_populate_record "
    "jsonb_populate_recordset json_table xmltable regexp_matches "
    "regexp_split_to_table string_to_table ts_stat ts_debug ts_parse "
    "ts_token_type aclexplode pg_options_to_table pg_listening_channels "
    "pg_ls_dir crosstab connectby dblink "
    # aggregates
    "count sum min max avg array_agg string_agg json_agg jsonb_agg json_object_agg "
    "jsonb_object_agg xmlagg bool_and bool_or every bit_and bit_or bit_xor "
    "stddev stddev_pop stddev_samp variance var_pop var_samp corr covar_pop "
    "covar_samp regr_avgx regr_avgy regr_count regr_intercept regr_r2 "
    "regr_slope regr_sxx regr_sxy regr_syy percentile_cont percentile_disc "
    "mode any_value range_agg range_intersect_agg grouping "
    # window functions
    "row_number rank dense_rank percent_rank cume_dist ntile lag lead "
    "first_value last_value nth_value".split()
)
#: An operator of symbols only, such as ``@>``; anything else is written SQL.
_SYMBOLS: Final = re.compile(r"[-+*/<>=~!@#%^&|?]+")


def allow_row_function(name: str) -> None:
    """Lets declarations use the SQL function ``name``. An app calls this in one
    place, before its declarations, and tests there that the function gives
    exactly one value for each row.

    Known limit: the check goes by name. An app's own database function that
    returns several rows is not detected here; that one-row test is the only
    guard."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        raise ValueError("a function is named in lowercase, without a schema")
    if name in _NOT_ROW_FUNCTIONS:
        raise ValueError(
            f"{name!r} can give several rows or is not a plain row function"
        )
    _added.add(name)


_TODAY: Final = "dotmac_company_today"
_ZONE: Final = "dotmac_company_zone"


def company_today() -> ColumnElement[date]:
    """The company's day, for a condition built with no session. Whoever runs
    the statement fills it (`for_company`); unfilled, the statement does not
    run, so no other day is ever taken for it."""
    return bindparam(_TODAY, type_=types.Date())


def company_zone_name() -> ColumnElement[str]:
    """The company's time zone by name, for reading a stored moment as its day
    or month. Filled like `company_today`."""
    return bindparam(_ZONE, type_=types.String())


def for_company(
    statement: Any, db: Session, tenant_id: UUID, moment: datetime | None = None
) -> Any:
    """``statement`` with the company's day and zone filled in, as of ``moment``
    (now). One that holds neither comes back as it is, and nothing is read."""
    wanted = {
        node.key
        for node in visitors.iterate(statement)
        if isinstance(node, BindParameter)
    } & {_TODAY, _ZONE}
    if not wanted:
        return statement
    from dotmac_kernel.display import company_zone

    zone = company_zone(db, tenant_id)
    values = {
        _TODAY: (moment or datetime.now(UTC)).astimezone(zone).date(),
        _ZONE: str(zone),
    }
    return statement.params({name: values[name] for name in wanted})


#: ``(db, tenant_id, now) -> condition`` on the kind's own table.
Held = Callable[[Session, UUID, datetime], ColumnElement[bool]]
_HELD_BACK: dict[tuple[str, str, str], Held] = {}


def given_only_while(kind: str, audience: str, field: str, condition: Held) -> None:
    """An outsider of ``audience`` reads ``field`` of ``kind`` only for the
    records ``condition`` holds for; for the others it is empty. Staff are
    unaffected."""
    _HELD_BACK[(kind, audience, field)] = condition


def still_given(
    db: Session,
    tenant_id: UUID,
    model: Any,
    audience: str,
    field: str,
    record_id: UUID,
) -> bool:
    """Whether what `given_only_while` holds back is open for this record."""
    condition = _HELD_BACK.get((model.__kind__.code, audience, field))
    if condition is None:
        return True
    found = db.scalar(
        select(model.id).where(
            model.tenant_id == tenant_id,
            model.id == record_id,
            condition(db, tenant_id, datetime.now(UTC)),
        )
    )
    return found is not None


class QueryRefused(ValueError):
    """The reader will not answer this question."""


class ReaderNotConfigured(QueryRefused):
    """A setting the reader needs is missing. The words name the setting, never
    its value, so an export may pass them on."""


#: A private field takes part in a search from this many characters.
SHORTEST_PRIVATE: Final = 4


class _ThisOrganisation:
    """The mark of data whose table has no organisation column, in an app that
    serves one organisation. It is a comparison, never "no condition"."""

    def __repr__(self) -> str:
        return "THIS_ORGANISATION"


THIS_ORGANISATION: Final = _ThisOrganisation()
#: A column that says whose a row is: a table that has one declares it.
_ORGANISATION_COLUMNS: Final = frozenset(
    {"tenant_id", "organization_id", "organisation_id"}
)
_served: UUID | None = None


def install_this_organisation(organisation_id: UUID) -> None:
    """An app that serves one organisation says which, once, as it is composed.
    Data declared ``THIS_ORGANISATION`` answers that organisation and no other,
    and nothing until this is called. Another id is refused."""
    global _served
    if not isinstance(organisation_id, UUID):
        raise ValueError("this organisation is named by its id")
    if _served not in (None, organisation_id):
        raise ValueError("an app serves one organisation, already installed")
    _served = organisation_id


def _in_organisation(
    organisation: Any,
    asking: UUID | None,
    viewer: Viewer,
    table: Any = None,
    *,
    shown: bool = False,
) -> ColumnElement[bool]:
    """THE condition of who sees what; every read goes through it. Anyone but
    staff is answered only where the caller has established that the data is shown
    to them (``shown``), decided here before ``sees_all`` or "everyone sees all"
    is looked at. Only in the asking organisation. ``organisation`` is the declared
    column (of ``table`` when that is an alias of its table) or
    ``THIS_ORGANISATION``."""
    if viewer.audience != STAFF and not shown:
        raise QueryRefused("this data is for staff only")
    if asking is None:
        raise QueryRefused("no organisation is asking")
    if organisation is THIS_ORGANISATION:
        if _served is None or asking != _served:
            raise QueryRefused("this data is of one organisation, and not that one")
        return bindparam(None, _served, types.Uuid(), unique=True) == bindparam(
            None, asking, types.Uuid(), unique=True
        )
    column = organisation
    if table is not None:
        column = table.c[_plain_of(organisation).name]
    return column == asking


def _check_organisation(code: str, organisation: Any, table: Any) -> None:
    """The organisation is a column of ``table``, or ``THIS_ORGANISATION`` for a
    table that has no column saying whose a row is."""
    if organisation is THIS_ORGANISATION:
        if own := sorted(_ORGANISATION_COLUMNS & set(table.c.keys())):
            raise ValueError(
                f"{code}: {table} has its organisation column {own}: declare that"
            )
        return
    column = _plain_of(organisation)
    if not (isinstance(column, Column) and column.table is table):
        raise ValueError(f"{code}: the organisation is a column of {table}")


@dataclass(frozen=True, slots=True)
class QueryField:
    column: SourceColumn
    #: A column or SQL expression of the model or a declared join. A computed
    #: figure is a correlated subquery, run only when the field is asked for.
    expression: Any


@dataclass(frozen=True, slots=True)
class QueryPresence(QueryField):
    """Whether a secret is set; made by :func:`presence` only. The one thing a
    list may say of a secret."""


def presence(
    name: str,
    column: Any,
    label: str,
    choices: tuple[tuple[str, Any], ...],
    *,
    label_id: str = "",
) -> QueryPresence:
    """``column IS NOT NULL`` of a `Secret` column, shown on the list and
    nowhere else: not filtered, sorted, searched, filed or served."""
    if not isinstance(column.type, Secret):
        raise ValueError(f"{name}: presence is said of a Secret column")
    said = SourceColumn(
        name,
        type=ColumnType.BOOLEAN,
        label=label,
        choices=choices,
        label_id=label_id,
        uses=Use.LIST,
        private=False,
    )
    return QueryPresence(said, column.is_not(None))


@dataclass(frozen=True, slots=True)
class QueryCount:
    """A number of related records; see ``counted``."""

    column: SourceColumn
    #: The related column that holds a record's key (a foreign key).
    via: Any
    organisation: Any
    where: ColumnElement[bool] | None = None


Answers = Callable[["Session", "TenantScope", Sequence[Any], Viewer], Mapping[Any, Any]]


@dataclass(frozen=True, slots=True)
class QueryComputed:
    """A column the module answers for a page of records; see ``computed``."""

    column: SourceColumn
    read: Answers
    order: Any = None


@dataclass(frozen=True, slots=True)
class Step:
    """One declared relationship; see ``through``."""

    here: Any
    there: Any
    organisation: Any
    permission: str
    where: ColumnElement[bool] | None = None


@dataclass(frozen=True, slots=True)
class RelatedFilter:
    """A filter through declared relationships; see ``related``."""

    name: str
    steps: tuple[Step, ...]
    end: Any
    permission: str | None = None
    record: str | None = None


@dataclass(frozen=True, slots=True)
class ColumnProtection:
    """A column's protection, declared without offering the column as a field."""

    expression: Any
    private: bool
    permission: str | None = None


@dataclass(frozen=True, slots=True)
class QueryJoin:
    target: Any
    on: ColumnElement[bool]


@dataclass(frozen=True, slots=True)
class OrderBy:
    field: str
    descending: bool = False


@dataclass(frozen=True, slots=True)
class QueryFilter:
    name: str
    #: ``search``, ``equals``, ``one_of``, ``among`` or ``asker``.
    kind: str
    fields: tuple[str, ...] = ()
    conditions: tuple[tuple[str, Condition], ...] = ()
    #: ``among`` only: ``ids(scope, value)`` selects the keys of the records.
    ids: Callable[..., Any] | None = None
    permission: str | None = None
    #: ``among`` only: the keys depend on who asks, ``ids(scope, value, person)``.
    of_viewer: bool = False
    #: ``asker`` only: the rows that are the asking person's.
    theirs: Callable[[Viewer], ColumnElement[bool]] | None = None
    #: ``asker`` only: ``theirs`` looks something up through ``viewer.db``.
    reads: bool = False
    #: The values an ``among`` takes, where they are a fixed list.
    choices: tuple[str, ...] = ()


#: The declared type of a column, by the Python type it holds.
_DECLARED: Final[Mapping[type, ColumnType]] = {
    bool: ColumnType.BOOLEAN,
    int: ColumnType.INTEGER,
    Decimal: ColumnType.DECIMAL,
    date: ColumnType.DATE,
    datetime: ColumnType.DATETIME,
}


def _read_from_column(
    expression: Any,
) -> tuple[ColumnType | None, tuple[tuple[str, LocalizedText], ...]]:
    if _plain_column(expression) is None:
        return None, ()
    column: Any = _clause(expression)
    kind: Any = column.type
    if isinstance(kind, types.Enum):
        held = [m.value for m in kind.enum_class] if kind.enum_class else kind.enums
        where = f"{column.table.name}.{column.name}"
        return ColumnType.CHOICE, tuple(
            (
                str(value),
                LocalizedText(
                    f"{where}.{re.sub('[^a-z0-9_]', '_', str(value).lower())}",
                    str(value).replace("_", " ").capitalize(),
                ),
            )
            for value in held
        )
    try:
        return _DECLARED.get(kind.python_type), ()
    except NotImplementedError:
        return None, ()


def _several_lines(expression: Any) -> bool:
    """A stored text a form draws as several lines (``record_kind``)."""
    column: Any = getattr(expression, "expression", expression)
    kind: Any = getattr(column, "type", None)
    if not isinstance(kind, types.String) or isinstance(kind, types.Enum):
        return False
    return isinstance(kind, types.Text) or (kind.length or 0) > 255


def field(
    name: str,
    expression: Any,
    label: str = "",
    type: ColumnType | None = None,
    **options: Any,
) -> QueryField:
    """A field and where it comes from; ``options`` are ``SourceColumn``'s. A
    field marked for a form reads its type, heading and choices from the column
    when they are not said."""
    uses = options.get("uses")
    if uses is not None and uses & (Use.CREATE | Use.CHANGE):
        label = label or name.replace("_", " ").capitalize()
        if _plain_column(expression) is not None:
            column: Any = _clause(expression)
            options.setdefault("label_id", f"{column.table.name}.{column.name}")
        if type is None and options.get("record") is None:
            type, choices = _read_from_column(expression)
            if choices:
                options.setdefault("choices", choices)
    type = type or ColumnType.TEXT
    if type is ColumnType.TEXT and _several_lines(expression):
        options["free_text"] = True
    said = SourceColumn(name, type=type, label=label, **options)
    return QueryField(said, expression)


def counted(
    name: str,
    label: str,
    *,
    via: Any,
    organisation: Any,
    permission: str,
    where: ColumnElement[bool] | None = None,
    label_id: str = "",
    uses: Use | None = None,
) -> QueryCount:
    """How many related records point at each record through the foreign key
    ``via``, only those ``where`` holds, within the organisation. ``permission``
    is the related data's own right: without it the column is left out. It counts
    every such record, so declare it only where a holder of that right may see
    them all. It is shown and filed, never sorted or filtered on."""
    if not permission:
        raise ValueError(f"{name}: a count names the related data's right")
    column = SourceColumn(
        name,
        type=ColumnType.INTEGER,
        label=label,
        permission=permission,
        label_id=label_id,
        private=False,
        uses=uses,
    )
    return QueryCount(column, via, organisation, where)


def computed(
    name: str,
    label: str,
    read: Answers,
    *,
    type: ColumnType = ColumnType.TEXT,
    permission: str | None = None,
    label_id: str = "",
    uses: Use | None = None,
    choices: tuple[tuple[str, Any], ...] = (),
    order: Any = None,
) -> QueryComputed:
    """A read-only column the module answers itself: ``read(db, scope, ids, viewer)``
    gets the keys of a whole page at once and returns ``{id: value}`` (a record
    it leaves out has none). ``permission`` is its own right: without it the
    column is left out. It is sorted and filtered on only where ``order`` gives
    the SQL expression that stands for it; without one the column can't."""
    column = SourceColumn(
        name,
        type=type,
        label=label,
        permission=permission,
        label_id=label_id,
        private=False,
        uses=uses,
        choices=choices,
    )
    return QueryComputed(column, read, order)


def through(
    here: Any,
    there: Any,
    *,
    organisation: Any,
    permission: str,
    where: ColumnElement[bool] | None = None,
) -> Step:
    """One step of a relationship: the records of ``there``'s table whose
    ``there`` equals ``here`` of the table before (the data's own table for the
    first step). One of the two columns is a foreign key to the other.
    ``organisation`` is that table's, ``permission`` the right to read those
    records, ``where`` a fixed condition on them."""
    return Step(here, there, organisation, permission, where)


def related(
    name: str,
    *steps: Step,
    end: Any,
    permission: str | None = None,
    record: str | None = None,
) -> RelatedFilter:
    """Records by a reference reached through one or two relationships, "plans by
    site": ``end`` is a foreign key column of the last step's table, and the value
    is a set of its ids (``datasets.MOST_IDS`` at most), or ``none`` for the
    records that reach no value. A record matches once, however many related
    records reach the ids. ``permission`` is the right of ``end``; with the data's
    right and each step's right it is needed to filter. ``record`` is the code of
    the data object those ids name, where a list takes its choices.

    The related data's own-records rule is not applied: declare a filter only
    where the holder of those rights may see all of the related records."""
    return RelatedFilter(name, steps, end, permission, record)


def protect(
    expression: Any, *, private: bool, permission: str | None = None
) -> ColumnProtection:
    """Says how one column is protected when the list does not offer it. With
    ``private=False`` and no permission it is open. A computed field that reads a
    protected column declares the same permission and private mark itself."""
    if _plain_column(expression) is None:
        raise ValueError("a protection names one column as it is")
    return ColumnProtection(expression, private, permission)


def join(target: Any, on: ColumnElement[bool]) -> QueryJoin:
    return QueryJoin(target, on)


def asc(name: str) -> OrderBy:
    return OrderBy(name)


def desc(name: str) -> OrderBy:
    return OrderBy(name, descending=True)


def search(name: str, *fields: str) -> QueryFilter:
    """The words, taken literally, anywhere in one of the text ``fields``."""
    return QueryFilter(name, "search", fields)


#: The value of an id field's filter that means the person asking.
ME: Final = "me"


def equals(name: str, of: str | None = None) -> QueryFilter:
    """The field ``of`` (``name`` when not given) is the value."""
    return QueryFilter(name, "equals", (of or name,))


def among(
    name: str,
    ids: Callable[[Any, str], Any],
    *,
    permission: str | None = None,
    choices: tuple[str, ...] = (),
) -> QueryFilter:
    """The records whose keys ``ids(scope, value)`` selects, where another owner
    (a port) knows which they are. It only narrows what the rest allows. A value
    ``ids`` can't read raises ``ValueError``. With ``choices`` those are the
    values offered and kept in the audit line."""
    return QueryFilter(name, "among", ids=ids, permission=permission, choices=choices)


def among_mine(
    name: str,
    ids: Callable[[Any, str, Any], Any],
    *,
    permission: str | None = None,
) -> QueryFilter:
    """As `among`, for what is each person's own (unread): ``ids`` is given the
    asking person's id too, never one from the address."""
    return QueryFilter(name, "among", ids=ids, permission=permission, of_viewer=True)


def one_of(name: str, /, **values: Condition) -> QueryFilter:
    """A fixed list of values, each with its condition."""
    return QueryFilter(name, "one_of", conditions=tuple(values.items()))


def _asked_reading(item: QueryFilter, viewer: Viewer) -> ColumnElement[bool]:
    """``item.theirs`` with the asker's session, which refuses a write."""
    from types import SimpleNamespace

    from dotmac_kernel.action_preview import work_out

    theirs = item.theirs
    assert theirs is not None
    if viewer.db is None:
        raise QueryRefused(f"filter {item.name!r} can't be asked here")
    held: list[ColumnElement[bool]] = []

    def run(*_: Any) -> Any:
        held.append(theirs(viewer))

    work_out(SimpleNamespace(db=viewer.db), run, "", {})  # type: ignore[arg-type]
    return held[0]


def asked_by(
    name: str,
    theirs: Callable[[Viewer], ColumnElement[bool]],
    *,
    reads: bool = False,
) -> QueryFilter:
    """ "Mine": the rows ``theirs(viewer)`` says are the asking person's. One
    value, ``yes``. It only narrows. With ``reads`` it may look things up
    through ``viewer.db``, in a session that can't write."""
    return QueryFilter(name, "asker", theirs=theirs, reads=reads)


def _python_type(expression: Any) -> type | None:
    try:
        return expression.type.python_type
    except NotImplementedError:
        return None


def _days(expression: Any, value: str, zone: tzinfo) -> ColumnElement[bool]:
    """``2026-01-01..2026-01-31`` (either end may be left out) or one day; a
    moment is judged by the days of ``zone``."""
    low, ranged, high = value.partition("..")
    try:
        first = date.fromisoformat(low) if low else None
        last = date.fromisoformat(high if ranged else low) if high or low else None
    except ValueError:
        raise QueryRefused("a value is not of its field's type") from None
    if not ranged:
        first = last
    timed = _python_type(expression) is datetime
    found: list[ColumnElement[bool]] = []
    if first is not None:
        found.append(
            expression >= (datetime.combine(first, time.min, zone) if timed else first)
        )
    if last is not None and not timed:
        found.append(expression <= last)
    elif last is not None and last < date.max:
        after = last + timedelta(days=1)
        found.append(expression < datetime.combine(after, time.min, zone))
    if not found:
        raise QueryRefused("a value is not of its field's type")
    return and_(*found)


def _typed(expression: Any, value: str) -> object:
    """``value`` as the type of ``expression``; refused when it is not one."""
    kind = _python_type(expression)
    try:
        if "\x00" in value:
            raise ValueError
        if kind is str:
            return value
        if kind is bool:
            return {"true": True, "false": False}[value]
        if kind is int:
            return integer_of(value)
        if kind is float:
            return float(number_of(value))
        if kind is UUID:
            return UUID(value)
        if kind is Decimal:
            return number_of(value)
        if kind is date:
            return date.fromisoformat(value)
        if kind is datetime:
            return datetime.fromisoformat(value)
        if kind is not None and issubclass(kind, Enum):
            return kind(value)
    except (KeyError, ValueError, ArithmeticError):
        pass
    raise QueryRefused("a value is not of its field's type")


_TAGS: Final[Mapping[type, str]] = {
    bool: "b",
    int: "i",
    float: "f",
    str: "s",
    Decimal: "d",
    datetime: "t",
    date: "D",
    UUID: "u",
}


def _packed(value: object) -> list[str] | None:
    if value is None:
        return None
    tag = _TAGS.get(type(value))
    if tag is None:
        raise QueryRefused(f"cannot order by a {type(value).__name__}")
    if isinstance(value, date):
        return [tag, value.isoformat()]
    return [tag, str(value)]


def _unpacked(item: Any) -> object:
    if item is None:
        return None
    tag, text = item
    read: Mapping[str, Callable[[str], object]] = {
        "b": lambda word: {"True": True, "False": False}[word],
        "i": int,
        "f": float,
        "s": str,
        "d": Decimal,
        "t": datetime.fromisoformat,
        "D": date.fromisoformat,
        "u": UUID,
    }
    return read[tag](text)


def _encoded(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _secret_set() -> None:
    """Without a secret of the app's own, anyone could sign a cursor."""
    if settings.session_hash_secret.strip() in {"", "dev-insecure-change-me"}:
        raise ReaderNotConfigured(
            "set SESSION_HASH_SECRET: list cursors are signed with it"
        )


def _signature(body: str) -> str:
    """Signed with the app's session secret, under a label of its own."""
    return _keyed(b"dotmac.dataset.cursor.v1", body)


def _keyed(label: bytes, said: str) -> str:
    """An HMAC of ``said`` under the app's session secret, one key per use."""
    _secret_set()
    key = hmac.digest(settings.session_hash_secret.encode(), label, "sha256")
    return hmac.new(key, said.encode(), hashlib.sha256).hexdigest()


def _opened(cursor: str) -> Mapping[str, Any]:
    """What a cursor of ours says. The signature is checked before the content
    is read."""
    if len(cursor) > _CURSOR_MOST:
        raise QueryRefused(_STALE)
    body, _, signature = cursor.partition(".")
    try:
        if not hmac.compare_digest(signature.encode(), _signature(body).encode()):
            raise QueryRefused(_STALE)
        said = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if said["e"] < clock.time():
            raise QueryRefused(_STALE)
    except QueryRefused:
        raise
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise QueryRefused(_STALE) from exc
    return said


def _is_enum(expression: Any) -> bool:
    return isinstance(expression.type, types.Enum)


def _read_as(expression: Any) -> Any:
    """An enum is read as the database says it, so that a value this code does
    not know cannot break the list."""
    return type_coerce(expression, types.String) if _is_enum(expression) else expression


def _clause(expression: Any) -> Any:
    if hasattr(expression, "__clause_element__"):
        return expression.__clause_element__()
    return expression


#: What puts text of its own into a statement.
_ADDED_TEXT: Final = (
    "_prefixes",
    "_suffixes",
    "_hints",
    "_statement_hints",
    "_independent_ctes",
)


def _check_sql(
    code: str,
    what: str,
    expression: Any,
    *,
    subqueries: bool = True,
    through: bool = False,
) -> None:
    """Refuses a part of ``expression`` whose columns cannot be seen, and any
    function not known to give one value for each row; with ``subqueries`` off,
    any subquery too. ``through``: a column of a sub-question or a ``WITH`` is
    read through it, for the owner's own ``own`` and ``barred`` conditions; what
    stands inside is walked and judged as everything else."""
    for node in visitors.iterate(_clause(expression)):
        if not subqueries and isinstance(node, SelectBase | ScalarSelect | Exists):
            raise QueryRefused(f"{code}: a subquery in SQL of {what}")
        if any(getattr(node, name, None) for name in _ADDED_TEXT) or (
            # The name of a part to extract is written as it is.
            isinstance(node, Extract) and not node.field.isidentifier()
        ):
            raise QueryRefused(f"{code}: written SQL added to {what}")
        if isinstance(node, FunctionElement):
            name = str(getattr(node, "name", ""))
            if getattr(node, "packagenames", ()) or name not in (
                _ROW_FUNCTIONS | _added
            ):
                raise QueryRefused(
                    f"{code}: the SQL function {name!r} in {what} is not one that "
                    "gives one value per row"
                )
        operator = getattr(node, "operator", None)
        if isinstance(node, ColumnClause):
            table: Any = node.table
            if isinstance(table, Alias):
                table = table.element
            unseen = node.is_literal or not (
                isinstance(table, Table)
                or (through and isinstance(table, CTE | Subquery))
            )
        else:
            unseen = (
                isinstance(node, TextClause | TableValuedColumn)
                # A column named by a string only.
                or type(node).__name__ == "_textual_label_reference"
                or (isinstance(node, TableClause) and not isinstance(node, Table))
                or (
                    isinstance(operator, operators.custom_op)
                    and not _SYMBOLS.fullmatch(operator.opstring)
                )
            )
        if unseen:
            raise QueryRefused(
                f"{code}: written SQL, or a column or whole row of no declared "
                f"table, in {what}"
            )


def _columns(expression: Any) -> set[tuple[str, str]]:
    """The table columns an expression reads, an alias's as its table's."""
    if hasattr(expression, "__clause_element__"):
        expression = expression.__clause_element__()
    found: set[tuple[str, str]] = set()
    for node in visitors.iterate(expression):
        table = getattr(node, "table", None)
        if isinstance(table, Alias):
            table = table.element
        if isinstance(node, ColumnClause) and isinstance(table, Table):
            found.add((table.fullname, node.name))
    return found


def _plain_column(expression: Any) -> tuple[str, str] | None:
    """The column of a field that is one column as it is."""
    node = _clause(expression)
    table = getattr(node, "table", None)
    if isinstance(table, Alias):
        table = table.element
    if isinstance(node, ColumnClause) and isinstance(table, Table):
        return (table.fullname, node.name)
    return None


_Marks = tuple[str | None, bool]


def _protections(
    code: str,
    fields: Mapping[str, QueryField],
    hidden: Sequence[ColumnProtection],
) -> dict[tuple[str, str], _Marks]:
    """Each declared column's permission and private mark: from the field that is
    that column as it is, or from ``protect``. They are said one way only."""
    said = [
        (item.expression, (item.column.permission, bool(item.column.private)))
        for item in fields.values()
    ]
    said += [(one.expression, (one.permission, one.private)) for one in hidden]
    declared: dict[tuple[str, str], _Marks] = {}
    for expression, marks in said:
        column = _plain_column(expression)
        if column is None:
            continue
        if declared.setdefault(column, marks) != marks:
            raise ValueError(
                f"{code}: {column[0]}.{column[1]} is protected in two ways"
            )
    return declared


def _shadowed(
    joins: Sequence[QueryJoin], private: set[tuple[str, str]]
) -> set[tuple[str, str]]:
    """The other columns a join compares with a private one: each shows its value,
    so each is private too."""
    compared = [
        _columns(node)
        for item in joins
        for node in visitors.iterate(_clause(item.on))
        if isinstance(node, BinaryExpression)
    ]
    found = set(private)
    while more := set().union(*(c for c in compared if c & found)) - found:
        found |= more
    return found - private


def _check_computed(
    code: str,
    fields: Mapping[str, QueryField],
    declared: Mapping[tuple[str, str], _Marks],
    own_keys: set[tuple[str, str]],
    shadowed: set[tuple[str, str]],
) -> None:
    """A computed field reads a protected column only when it declares the same
    permission itself, and private if the column is; nothing is inherited. Marks
    on a field that reads none would protect no column. ``own_keys`` are the
    record's key and organisation, which need no declaration."""
    for name, item in fields.items():
        if (
            isinstance(item, QueryPresence)
            or _plain_column(item.expression) is not None
        ):
            continue
        permission, private = item.column.permission, item.column.private
        protected = False
        for column in sorted(_columns(item.expression)):
            where = f"{code}: field {name!r} reads {column[0]}.{column[1]}"
            if column not in declared and column not in own_keys:
                raise ValueError(f"{where}, which no field declares")
            theirs, hidden = declared.get(column, (None, column in shadowed))
            if theirs is None and not hidden:
                continue
            protected = True
            if permission != theirs or (hidden and not private):
                raise ValueError(
                    f"{where}, which is protected: the field declares the same "
                    "permission and private mark"
                )
        if (permission is not None or private) and not protected:
            raise ValueError(
                f"{code}: field {name!r} is marked but reads no protected column: "
                "protect the column"
            )


def _selectable(target: Any) -> Any:
    return target if isinstance(target, Table) else inspect(target).selectable


def _unique_sets(table: Table) -> list[set[str]]:
    sets = [{c.name for c in table.primary_key.columns}]
    sets += [
        {c.name for c in item.columns}
        for item in table.constraints
        if isinstance(item, UniqueConstraint)
    ]
    for index in table.indexes:
        partial = index.dialect_options["postgresql"]["where"] is not None
        plain = all(isinstance(item, Column) for item in index.expressions)
        if index.unique and plain and not partial:
            sets.append({c.name for c in index.columns})
    return [item for item in sets if item]


def _fixed_by(on: Any, target: Any) -> set[str]:
    """The target's columns that ``on`` pins to one value each."""
    if isinstance(on, Grouping):
        return _fixed_by(on.element, target)
    if isinstance(on, BooleanClauseList):
        if on.operator is not operators.and_:
            return set()
        return set().union(*(_fixed_by(item, target) for item in on.clauses))
    if not isinstance(on, BinaryExpression) or on.operator is not operators.eq:
        return set()

    def of_target(side: Any) -> bool:
        return isinstance(side, ColumnClause) and bool(side.table == target)

    def reads_target(side: Any) -> bool:
        return any(of_target(node) for node in visitors.iterate(side))

    found: set[str] = set()
    for mine, other in ((on.left, on.right), (on.right, on.left)):
        if of_target(mine) and not reads_target(other):
            found.add(mine.name)
    return found


def _check_join(code: str, item: QueryJoin) -> None:
    _check_sql(code, "a join", item.on)
    if any(
        isinstance(node, UnaryExpression)
        and node.operator in (operators.any_op, operators.all_op)
        for node in visitors.iterate(_clause(item.on))
    ):
        raise ValueError(f"{code}: a join may not use any_ or all_")
    target = _selectable(item.target)
    base = target.element if isinstance(target, Alias) else target
    if not isinstance(base, Table):
        raise ValueError(f"{code}: a join goes to a model or a table")
    fixed = _fixed_by(item.on, target)
    if not any(unique <= fixed for unique in _unique_sets(base)):
        raise ValueError(
            f"{code}: the join to {base.name} is not on a unique key, so it "
            "could repeat records"
        )


def _check_count(code: str, item: QueryCount, identity: Column[Any]) -> None:
    what = f"{code}: count {item.column.name!r}"
    via = getattr(item.via, "expression", item.via)
    if not (isinstance(via, Column) and isinstance(via.table, Table)):
        raise ValueError(f"{what}: via is a column of the related table")
    if not any(
        key.column.table is identity.table and key.column.name == identity.name
        for key in via.foreign_keys
    ):
        raise ValueError(f"{what}: {via} is no foreign key to this data's key")
    _check_organisation(what, item.organisation, via.table)
    if item.where is not None:
        _check_sql(code, f"count {item.column.name!r}", item.where, subqueries=False)
        if any(table != via.table.fullname for table, _ in _columns(item.where)):
            raise ValueError(f"{what}: the condition reads the related table only")


def _plain_of(expression: Any) -> Any:
    return getattr(expression, "expression", expression)


def _refers(column: Column[Any], to: Column[Any]) -> bool:
    return any(
        key.column.table is to.table and key.column.name == to.name
        for key in column.foreign_keys
    )


def _check_related(code: str, item: RelatedFilter, base: Table) -> None:
    what = f"{code}: relation {item.name!r}"
    if not 1 <= len(item.steps) <= 2:
        raise ValueError(f"{what}: one or two steps")
    before = base
    for step in item.steps:
        here, there = _plain_of(step.here), _plain_of(step.there)
        if not (isinstance(here, Column) and here.table is before):
            raise ValueError(f"{what}: a step starts at a column of {before}")
        if not (isinstance(there, Column) and isinstance(there.table, Table)):
            raise ValueError(f"{what}: a step ends at a column of a table")
        if not (_refers(here, there) or _refers(there, here)):
            raise ValueError(f"{what}: no foreign key joins {here} and {there}")
        _check_organisation(what, step.organisation, there.table)
        if not step.permission:
            raise ValueError(f"{what}: a step names the right to read its records")
        if step.where is not None:
            _check_sql(code, f"relation {item.name!r}", step.where, subqueries=False)
            if any(t != there.table.fullname for t, _ in _columns(step.where)):
                raise ValueError(f"{what}: a condition reads its step's table only")
        before = there.table
    end = _plain_of(item.end)
    if not (isinstance(end, Column) and end.table is before and end.foreign_keys):
        raise ValueError(f"{what}: it ends in a reference column of {before}")
    if _python_type(end) not in (UUID, int):
        raise ValueError(f"{what}: the reference is a record id (uuid or integer)")


def _id_kind(item: RelatedFilter) -> str:
    return "uuid" if _python_type(_plain_of(item.end)) is UUID else "integer"


def _related_condition(
    item: RelatedFilter,
    organisation_id: UUID,
    value: str,
    viewer: Viewer,
    among: Select[Any] | None = None,
) -> ColumnElement[bool]:
    """``EXISTS`` over the steps, the organisation on each; ``none`` asks for no
    such path to any value. Each step's table is an alias, so a relationship of a
    table with itself correlates rightly."""
    base = _plain_of(item.steps[0].here).table
    conditions: list[Any] = []
    previous: Any = base
    for step in item.steps:
        there = _plain_of(step.there)
        table = there.table.alias()
        here = previous.c[_plain_of(step.here).name]
        conditions.append(table.c[there.name] == here)
        conditions.append(
            _in_organisation(step.organisation, organisation_id, viewer, table)
        )
        if step.where is not None:
            conditions.append(ClauseAdapter(table).traverse(step.where))
        previous = table
    end = previous.c[_plain_of(item.end).name]
    if value == NONE_VALUE:
        conditions.append(end.is_not(None))
    else:
        ids = [_typed(end, part) for part in value.split(",")]
        conditions.append(end.in_(ids))
        if among is not None:
            conditions.append(end.in_(among))
    found = select(literal(1)).where(*conditions).correlate(base).exists()
    return ~found if value == NONE_VALUE else found


def _at_least_one(limit: int) -> None:
    if limit < 1:
        raise QueryRefused("a page holds at least one record")


def _record_id(key: Any, value: str) -> object:
    try:
        return _typed(key, value)
    except (QueryRefused, TypeError):
        raise QueryRefused("a chosen value is not a record id") from None


class _QueryReader:
    """The ``DatasetReader`` of a declared query."""

    def __init__(
        self,
        *,
        code: str,
        model: Any,
        organisation: Any,
        key: str,
        fields: Mapping[str, QueryField],
        filters: Mapping[str, QueryFilter],
        order: tuple[OrderBy, ...],
        joins: tuple[QueryJoin, ...],
        period: Any,
        sees_all: str | None,
        own: Callable[[Viewer], ColumnElement[bool] | None] | None,
        barred: Callable[[Viewer], ColumnElement[bool]] | None,
        known_only: Callable[[UUID, Viewer], ColumnElement[bool]] | None = None,
        kept: Mapping[str, set[tuple[str, str]]],
        known: set[tuple[str, str]],
        hidden: frozenset[str],
        counts: Mapping[str, QueryCount | QueryComputed],
        answered: Mapping[str, QueryComputed],
        relations: Mapping[str, tuple[RelatedFilter, tuple[str, ...]]],
        filter_reads: Mapping[str, tuple[str, ...]],
        offered: Any,
        elsewhere: Any = None,
        named_search: Any = None,
        shown_as: str = "",
        row_right: Any = None,
        named_by: tuple[str, ...],
        currencies: Mapping[str, str],
        owner: str | None,
        shown_to: tuple[ShownTo, ...],
        permission: str,
        seen: tuple[tuple[str, str], ...],
        declared_with: Mapping[str, Any],
        recorded: str = "",
    ) -> None:
        #: The audit action of a read only ``sees_all`` allowed; empty: none.
        self.recorded = recorded
        self.code = code
        #: ``(column, kind code)`` of the records a row is seen through.
        self.seen = seen
        #: What ``query_dataset`` was given, to declare it again with more.
        self.declared_with = declared_with
        #: Which records may be newly chosen; ``None``: every one.
        #: The column naming, row by row, the right that shows the row.
        self.row_right = row_right
        self.offered = offered
        #: What another module's box may choose; ``None``: as anywhere.
        self.elsewhere = elsewhere
        self.named_search = named_search
        self.shown_as = shown_as
        #: The fields that name a record, which ``titled`` searches.
        self.named_by = named_by
        self.currencies = currencies
        #: The field holding the owner's key, for data that is another's lines.
        self.owner = owner
        self.permission = permission
        self.shown_to = shown_to
        self.filter_reads = filter_reads
        self.marked = any(
            column.uses is not None
            for column in (
                *(item.column for item in fields.values()),
                *(count.column for count in counts.values()),
            )
        )
        #: The counts of related records; no part of the statement of rows.
        self.related_counts = counts
        #: Every computed column, also one that sorts by an expression.
        self.answered = answered
        #: The filters through relationships, each with every right it needs.
        self.relations = relations
        self.table = _selectable(model)
        self.organisation = organisation
        self.key = key
        self.fields = fields
        self.filters = filters
        self.order = order
        self.period = period
        self.sees_all = sees_all
        self.barred = barred
        self.known_only = known_only
        self.own = own
        tree = _selectable(model)
        #: The joined tables: a column of a private record may come with a row.
        self.joined = tuple(_selectable(item.target) for item in joins)
        for item in joins:
            tree = tree.outerjoin(_selectable(item.target), item.on)
        self.tree = tree
        #: The columns a permission keeps from a viewer: a filter may not read
        #: them either.
        self.kept = kept
        #: The columns a fixed condition may read.
        self.known = known
        #: The private fields of the order, never the key: their values stay
        #: out of the cursor.
        self.hidden = hidden

    def _one_table(self, statement: Select[Any]) -> Select[Any]:
        if len(statement.get_final_froms()) != 1:
            raise QueryRefused(f"{self.code}: a table is read that is not joined")
        return statement

    #: The reader refuses a field, filter or sort not marked for its road.
    enforces_uses = True
    #: It reads no row whose parents the viewer may not see.
    enforces_through = True
    #: Anyone but staff gets only what is shown to them, of their own records.
    enforces_audiences = True
    #: The ``doctype_resource.Resource`` this data was made for, if any.
    resource: Any = None

    def _column(self, name: str) -> SourceColumn:
        if count := self.related_counts.get(name):
            return count.column
        return self.fields[name].column

    def _on(self, name: str, road: Use | None) -> bool:
        """Whether the field may appear on the road asking. The key is the
        record's id and always read; whoever draws columns asks ``allows``."""
        if not self.marked or name == self.key:
            return True
        uses = self._column(name).uses
        return (
            road is not None
            and uses is not None
            and bool(uses & ON_ROAD.get(road, road))
        )

    def _on_road(self, name: str, road: Use | None) -> None:
        if not self._on(name, road):
            raise QueryRefused(f"{name!r} is not marked for this road")

    def _permitted(self, viewer: Viewer, name: str) -> None:
        item = self.related_counts.get(name) or self.fields[name]
        permission = item.column.permission
        if permission is not None and not viewer.holds(permission):
            raise QueryRefused(f"{name!r} needs a permission")

    def _moment(self, scope: TenantScope, query: DatasetQuery) -> datetime:
        if query.after is None:
            return query.moment
        said = self._said(scope, query)
        return datetime.fromisoformat(said["m"])

    def _said(self, scope: TenantScope, query: DatasetQuery) -> Mapping[str, Any]:
        said = _opened(query.after or "")
        if said.get("q") != self._binding(scope, query):
            raise QueryRefused(_STALE)
        return said

    def _conditions(
        self,
        scope: TenantScope,
        query: DatasetQuery,
        name: str,
        value: str,
        moment: datetime,
    ) -> ColumnElement[bool]:
        if "\x00" in value:
            raise QueryRefused(f"filter {name!r} needs a short text value")
        item = self.filters.get(name)
        if item is None:
            raise QueryRefused(f"not a filter of this data: {name!r}")
        if item.kind == "among":
            assert item.ids is not None
            if item.permission and not query.viewer.holds(item.permission):
                raise QueryRefused(f"filter {name!r} needs a permission")
            try:
                records = (
                    item.ids(scope, value, query.viewer.person_id)
                    if item.of_viewer
                    else item.ids(scope, value)
                )
            except ValueError:
                raise QueryRefused(
                    f"filter {name!r} is not one of its values"
                ) from None
            return self.fields[self.key].expression.in_(records)
        if item.kind == "asker":
            assert item.theirs is not None
            if value != "yes":
                raise QueryRefused(f"filter {name!r} is not one of its values")
            found = (
                _asked_reading(item, query.viewer)
                if item.reads
                else item.theirs(query.viewer)
            )
            _check_sql(self.code, "a condition", found)
            for permission, columns in self.kept.items():
                if _columns(found) & columns and not query.viewer.holds(permission):
                    raise QueryRefused(f"filter {name!r} needs a permission")
            return found
        searched = item.kind == "search"
        of_search = self._searched(query.viewer, item, value) if searched else ()
        for of in of_search if searched else item.fields:
            self._permitted(query.viewer, of)
        # What a filter reads is marked for searching or filtering, whoever asks.
        asked_as = Use.SEARCH if item.kind == "search" else Use.FILTER
        for of in of_search if searched else self.filter_reads[name]:
            self._on_road(of, asked_as)
        if searched:
            found = (
                or_(*(self._matches(of, value) for of in of_search))
                if of_search
                else false()
            )
        elif item.kind == "equals":
            expression = self.fields[item.fields[0]].expression
            if value == ME and _python_type(expression) is UUID:
                found = expression == query.viewer.person_id
            elif _python_type(expression) in (date, datetime) and (
                ".." in value or len(value) == 10
            ):
                found = _days(expression, value, query.zone)
            else:
                found = expression == _typed(expression, value)
        else:
            conditions = dict(item.conditions)
            if value not in conditions:
                raise QueryRefused(f"filter {name!r} is not one of its values")
            condition = conditions[value]
            if not isinstance(condition, ClauseElement) and callable(condition):
                condition = condition(moment.astimezone(query.zone).date())
            found = condition
        _check_sql(self.code, "a condition", found)
        read = _columns(found)
        if item.kind == "one_of" and read - self.known:
            raise QueryRefused(f"filter {name!r} reads a column no field declares")
        for permission, columns in self.kept.items():
            if read & columns and not query.viewer.holds(permission):
                raise QueryRefused(f"filter {name!r} needs a permission")
        return found

    #: A search here leaves out what a person may not see, so asking for it
    #: needs no field's right (``Dataset.filter_rights``).
    leaves_fields_out: Final = True

    def _visible(self, viewer: Viewer, name: str) -> bool:
        """Whether this person holds the field's right. A field that reads a
        kept column declares that right itself (``_check_computed``)."""
        right = self._column(name).permission
        return not right or viewer.holds(right)

    def searchable(self, viewer: Viewer, name: str) -> bool:
        """Whether the search ``name`` has any field left for this person."""
        item = self.filters[name]
        return any(self._visible(viewer, field) for field in item.fields)

    def _searched(
        self, viewer: Viewer, item: QueryFilter, value: str
    ) -> tuple[str, ...]:
        """The fields of a search this person's words are looked for in. One
        they may not see, or a private one asked with fewer than
        ``SHORTEST_PRIVATE`` characters, is left out without a word, so the
        answer is the same whether or not it holds the value."""
        found = []
        for name in item.fields:
            column = self._column(name)
            if not self._visible(viewer, name) or (
                column.private
                and not column.whole
                and len(value.strip()) < SHORTEST_PRIVATE
            ):
                continue
            found.append(name)
        return tuple(found)

    def _matches(self, name: str, value: str) -> ColumnElement[bool]:
        expression = self.fields[name].expression
        if self._column(name).whole:
            return func.lower(cast(expression, types.String)) == value.strip().lower()
        return expression.ilike(f"%{escape_like(value)}%", escape="\\")

    def _elsewhere(self, query: DatasetQuery, other: bool) -> Any:
        """What another module's box may choose, and what the box holds already;
        staff's ``barred`` beside both, asked with no right held."""
        key = self.fields[self.key].expression
        kept = [_record_id(key, value) for value in query.kept]
        found = or_(self.elsewhere, key.in_(kept)) if kept else self.elsewhere
        if other or self.barred is None:
            return found
        never = self.barred(replace(query.viewer, holds=lambda _right: False))
        _check_sql(self.code, "a condition", never, through=True)
        return and_(never, found)

    def _related(
        self, scope: TenantScope, query: DatasetQuery, name: str, value: str
    ) -> ColumnElement[bool]:
        item, rights = self.relations[name]
        for of in self.filter_reads[name]:
            self._on_road(of, Use.FILTER)
        if not all(query.viewer.holds(right) for right in rights):
            raise QueryRefused(f"filter {name!r} needs a permission")
        if why := id_set_refusal(name, _id_kind(item), value):
            raise QueryRefused(why)
        for step in item.steps:
            self._record_reached(scope, query.viewer, step.there, name)
        found = _related_condition(item, scope.tenant_id, value, query.viewer)
        _check_sql(self.code, "a condition", found)
        if item.record is None or value == NONE_VALUE:
            return found
        return _related_condition(
            item,
            scope.tenant_id,
            value,
            query.viewer,
            among=self._seen_records(scope, query.viewer, name, item.record),
        )

    def _seen_records(
        self, scope: TenantScope, viewer: Viewer, name: str, code: str
    ) -> Select[Any]:
        """The keys of the records of the data ``code`` this person sees: an id
        outside them filters as an unknown one, on every road."""
        data = installed_record(code)
        reader: Any = data.reader if data else None
        if data is None or not isinstance(reader, _QueryReader):
            raise QueryRefused(f"filter {name!r}: the records it names are not here")
        if not viewer.holds(data.permission):
            raise QueryRefused(f"filter {name!r} needs a permission")
        asked = DatasetQuery(viewer, (reader.key,), {}, None, 1)
        return reader.filtered_query(scope, asked).correlate(None)

    def _titled(self, query: DatasetQuery, tenant_id: UUID) -> ColumnElement[bool]:
        if "\x00" in query.titled:
            raise QueryRefused("a search needs a short text value")
        pattern = f"%{escape_like(query.titled)}%"
        found: list[ColumnElement[bool]] = []
        stored = self.named_for(query.viewer)
        if self.named_search is not None:
            found.append(self.named_search(tenant_id, query.titled))
            if query.viewer.audience != STAFF:
                stored = ()  # the stored title is nothing they are given
        for name in stored:
            self._permitted(query.viewer, name)
            # a title a computed column speaks for is on search, on no list
            if not self._on(name, Use.SEARCH):
                self._on_road(name, Use.LIST)
            words = cast(self.fields[name].expression, types.String)
            found.append(words.ilike(pattern, escape="\\"))
        return or_(*found)

    def _shown(self, audience: str) -> ShownTo | None:
        return next((s for s in self.shown_to if s.audience == audience), None)

    def may_read(self, viewer: Viewer) -> bool:
        """Whether this person holds the right to these records, as who they are."""
        if viewer.audience == STAFF:
            return viewer.holds(self.permission)
        item = self._shown(viewer.audience)
        return item is not None and viewer.holds(item.read)

    def _given(self, viewer: Viewer, name: str) -> None:
        """The key, or a field or computed column that names this audience."""
        if not self._is_given(viewer, name):
            raise QueryRefused(f"{name!r} is not for this audience")

    def _is_given(self, viewer: Viewer, name: str) -> bool:
        if name == self.key:
            return True
        item = self.fields.get(name) or self.answered.get(name)
        return item is not None and viewer.audience in item.column.to

    def _told(self, query: DatasetQuery, name: str) -> bool:
        """Whether a cursor may hold this order field's value: not a private
        one, one marked for the road, and for anyone but staff one given to
        them."""
        return (
            name not in self.hidden
            and self._on(name, query.road)
            and (query.viewer.audience == STAFF or self._is_given(query.viewer, name))
        )

    def named_for(self, viewer: Viewer) -> tuple[str, ...]:
        """The title fields that name a record to this person: for staff every
        one, for anyone else those they are given."""
        if viewer.audience == STAFF:
            return self.named_by
        return tuple(n for n in self.named_by if self._is_given(viewer, n))

    def _given_filters(self, viewer: Viewer, names: Iterable[str]) -> None:
        """For anyone but staff: each filter reads only fields given to them."""
        if viewer.audience == STAFF:
            return
        for name in names:
            reads = self.filter_reads.get(name)
            if name in self.relations or not reads:
                raise QueryRefused(f"filter {name!r} is not for this audience")
            for read in reads:
                self._given(viewer, read)

    def _own_records(
        self, scope: TenantScope, query: DatasetQuery
    ) -> list[ColumnElement[bool]]:
        """For anyone but staff: the data is shown to them, they ask only for and
        by what is given to them, and see only what belongs to them."""
        viewer = query.viewer
        item = self._shown(viewer.audience)
        if item is None or not viewer.holds(item.read):
            raise QueryRefused(f"{self.code}: not for this audience")
        # The data's own order may be by a field they are not given: the rows
        # come in that order and no value of it leaves (``_told``, ``screen``).
        for name in query.columns:
            self._given(viewer, name)
        self._given_filters(viewer, query.filters)
        if query.titled:
            # found by the words of the computed column, where one names them,
            # else by the title fields they are given, at least one
            if self.named_search:
                self._given(viewer, self.shown_as)
            elif not self.named_for(viewer):
                for name in self.named_by:
                    self._given(viewer, name)
        if item.account is None and item.named is None:
            return list(item.only)  # seen through the parent: ``_through_parents``
        if viewer.audience == OWN:  # theirs is what names them, nothing else
            return [
                item.account.in_(own_ids(item.account, viewer.person_id)),
                *item.only,
            ]
        need = item.need if viewer.doing == "" else viewer.doing
        day = None
        if dated_accounts(viewer.audience) and viewer.db is not None:
            from dotmac_kernel.display import company_zone

            zone = company_zone(viewer.db, scope.tenant_id)
            day = query.moment.astimezone(zone).date()
        accounts = accounts_of(viewer.audience, viewer.person_id, need, day)
        if accounts is None:
            raise QueryRefused(f"{self.code}: nothing says whose records are theirs")
        if item.account is None:
            assert item.named is not None
            return [item.named(accounts, viewer.person_id), *item.only]
        return [item.account.in_(accounts), *item.only]

    def _through_parents(
        self, scope: TenantScope, viewer: Viewer
    ) -> list[ColumnElement[bool]]:
        """Every parent filled in is one this person sees, and one is filled
        in. Where who sees a parent cannot be established, no row is shown."""
        if not self.seen:
            return []
        where: list[ColumnElement[bool]] = []
        filled: list[ColumnElement[bool]] = []
        for name, code in self.seen:
            column = self.table.c[name]
            filled.append(column.is_not(None))
            if _listing(code) is None:
                logger.warning(
                    "%s: nothing establishes who sees its parent %r, so no row "
                    "is shown",
                    self.code,
                    code,
                )
                return [false()]
            found = _ids_seen(code, scope, viewer)
            if not found:
                where.append(column.is_(None))
            else:
                where.append(
                    or_(column.is_(None), and_(*(column.in_(ids) for ids in found)))
                )
        where.append(or_(*filled))
        return where

    def _held_by_name(self, viewer: Viewer) -> bool:
        """Their own declaration names whose a record is, by a column that is no
        parent: that decides, and who sees the parent says nothing more."""
        if viewer.audience == STAFF:
            return False
        item = self._shown(viewer.audience)
        account = None if item is None else item.account
        named = None if account is None else _plain_column(account)
        return named is not None and named[1] not in {name for name, _ in self.seen}

    def _under(self, query: DatasetQuery) -> ColumnElement[bool]:
        """The records under one record, by the parent column their own kind
        declares. It only narrows: ``_through_parents`` in the same statement
        holds that the parent is one this person sees."""
        declared = kind_of(_base_table(self.table))
        name = declared.parent if declared else ""
        if query.viewer.audience == STAFF or name not in {n for n, _ in self.seen}:
            raise QueryRefused(f"{self.code}: nothing is listed under a record")
        column = self.table.c[name]
        return column == _record_id(column, query.under)

    def filtered_query(
        self,
        scope: TenantScope,
        query: DatasetQuery,
        *,
        every_row: bool = False,
        db: Session | None = None,
    ) -> Select[Any]:
        """The keys of the records asked for, in no order. Everything that decides
        which records they are is here and nowhere else."""
        # Here, so that a list of one page refuses as a longer one does.
        _secret_set()
        if query.viewer.person_id is None:
            raise QueryRefused(f"{self.code}: nobody is asking")
        moment = self._moment(scope, query)
        other = query.viewer.audience != STAFF
        own = self._own_records(scope, query) if other else []
        where: list[Any] = [
            _in_organisation(
                self.organisation, scope.tenant_id, query.viewer, shown=other
            ),
            *own,
        ]
        # ``sees_all`` and ``own`` are about staff.
        if (
            not other
            and self.sees_all is not None
            and not query.viewer.holds(self.sees_all)
        ):
            mine = self.own(query.viewer) if self.own else None
            if mine is None:
                raise QueryRefused(f"{self.code}: nothing says what this viewer sees")
            _check_sql(self.code, "a condition", mine, through=True)
            where.append(mine)
        # a choice that says no home is a box whose module isn't known: closed
        home = "" if query.offered and query.chooses_for is None else query.chooses_for
        if (
            self.elsewhere is not None
            and home is not None
            and home != self.code.partition(".")[0]
        ):
            where.append(self._elsewhere(query, other))
        elif not other and self.barred is not None:
            never = self.barred(query.viewer)
            _check_sql(self.code, "a condition", never, through=True)
            where.append(never)
        if self.known_only is not None:
            where.append(self.known_only(scope.tenant_id, query.viewer))
        if query.under or not self._held_by_name(query.viewer):
            where.extend(self._through_parents(scope, query.viewer))
        if query.under:
            where.append(self._under(query))
        if self.row_right is not None and not every_row:
            # an empty or unknown right is held by nobody
            held = [c for c in active_permissions().codes() if query.viewer.holds(c)]
            where.append(self.row_right.in_(held))
        if query.owners:
            if self.owner is None:
                raise QueryRefused(f"{self.code}: these are not lines of others")
            owner = self.fields[self.owner].expression
            where.append(owner.in_([_record_id(owner, v) for v in query.owners]))
        for name, value in sorted(query.filters.items()):
            if name in self.relations:
                where.append(self._related(scope, query, name, value))
            else:
                where.append(self._conditions(scope, query, name, value, moment))
        key = self.fields[self.key].expression
        if query.ids:
            where.append(key.in_([_record_id(key, value) for value in query.ids]))
        if query.titled:
            where.append(self._titled(query, scope.tenant_id))
        if query.offered and self.offered is not None:
            kept = [_record_id(key, value) for value in query.kept]
            offered = self.offered.params(
                dotmac_now=moment, dotmac_today=moment.astimezone(query.zone).date()
            )
            where.append(or_(offered, key.in_(kept)) if kept else offered)
        start, end = query.period_start, query.period_end
        if start or end:
            if self.period is None:
                raise QueryRefused(f"{self.code}: this data has no period")
            timed = isinstance(self.period.type, types.DateTime)
            if start:
                where.append(
                    self.period
                    >= (
                        datetime.combine(start, time.min, query.zone)
                        if timed
                        else start
                    )
                )
            if end and not timed:
                where.append(self.period <= end)
            elif end and end < date.max:
                after = end + timedelta(days=1)
                where.append(
                    self.period < datetime.combine(after, time.min, query.zone)
                )
        statement = select(key.label(_KEY)).select_from(self.tree).where(*where)
        statement = self._one_table(statement)
        db = db or query.viewer.db
        if db is None:
            return statement
        return for_company(statement, db, scope.tenant_id, moment)

    def unseen(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        """How many of the records asked for a row's own right keeps from this
        person: the number only."""
        counted = []
        for every_row in (True, False):
            found = self.filtered_query(
                scope, query, every_row=every_row, db=db
            ).subquery()
            statement = select(func.count()).select_from(found)
            counted.append(db.execute(statement).scalar_one())
        return counted[0] - counted[1]

    def series(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        date_field: str,
        per: str,
        total: str = "",
        currency: str = "",
        *,
        start: date,
        end: date,
    ) -> list[tuple[date, str, Any]]:
        """``(first day of the period, currency, count or sum)`` of the records
        asked for, over one of their dates. The same rows as the list, and only
        fields this person reads."""
        for name in filter(None, (date_field, total, currency)):
            item = self.fields.get(name)
            if item is None or (
                item.column.permission
                and not query.viewer.holds(item.column.permission)
            ):
                raise QueryRefused(f"{self.code}: {name!r} is not yours to read")
            if query.viewer.audience != STAFF:
                self._given(query.viewer, name)
        if per not in ("day", "week", "month"):
            raise QueryRefused(f"{self.code}: a period is a day, week or month")
        self.record_totals(scope, query.viewer, query.filters)
        keys = self.filtered_query(scope, query, db=db).subquery()
        at: Any = self.fields[date_field].expression
        if isinstance(at.type, types.DateTime):
            at = func.timezone(str(query.zone), at)
        bucket = sql_cast(func.date_trunc(per, at), types.Date)
        money: Any = self.fields[currency].expression if currency else literal("")
        value: Any = func.count()
        if total:
            value = func.sum(self.fields[total].expression)
        key: Any = self.fields[self.key].expression
        day_of = sql_cast(at, types.Date)
        statement = (
            select(bucket, money, value)
            .select_from(self.tree)
            .where(key.in_(select(keys.c[_KEY])), day_of >= start, day_of <= end)
            .group_by(bucket, money)
            .order_by(bucket)
        )
        statement = for_company(statement, db, scope.tenant_id, query.moment)
        return [(row[0], row[1], row[2]) for row in db.execute(statement)]

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        if query.filters:
            self.record_totals(scope, query.viewer, query.filters)
        found = self.filtered_query(scope, query, db=db).subquery()
        return db.execute(select(func.count()).select_from(found)).scalar_one()

    def tab_counts(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        tabs: Sequence[Mapping[str, str]],
    ) -> list[int]:
        """How many of the records asked for each set of tab filters leaves,
        read in one statement; a tab with a relation filter is counted by its
        own (inside a count, the related records are looked up row by row)."""
        for tab in tabs:
            self._given_filters(query.viewer, tab)
        if query.filters:
            self.record_totals(scope, query.viewer, query.filters)
        matching = self.filtered_query(scope, query, db=db)
        moment = self._moment(scope, query)
        counts = [0] * len(tabs)
        together: list[tuple[int, Any]] = []
        for place, tab in enumerate(tabs):
            conditions = [
                self._related(scope, query, name, value)
                if name in self.relations
                else self._conditions(scope, query, name, value, moment)
                for name, value in sorted(tab.items())
            ]
            total = func.count()
            if set(tab) & set(self.relations):
                alone = self._one_table(
                    matching.where(*conditions).with_only_columns(total)
                )
                alone = for_company(alone, db, scope.tenant_id, moment)
                counts[place] = int(db.execute(alone).scalar_one())
            else:
                together.append(
                    (place, total.filter(and_(*conditions)) if conditions else total)
                )
        if together:
            columns = [column for _, column in together]
            counted = self._one_table(matching.with_only_columns(*columns))
            row = db.execute(for_company(counted, db, scope.tenant_id, moment)).one()
            for (place, _), value in zip(together, row, strict=True):
                counts[place] = int(value)
        return counts

    def figure(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        filters: Mapping[str, str],
        total: str,
    ) -> list[tuple[str, Any]]:
        """How many of the records asked for ``filters`` leave, or with
        ``total`` the sum of that field, per currency for money (``("", n)``
        otherwise). Added up by the database."""
        self._given_filters(query.viewer, filters)
        self.record_totals(scope, query.viewer, {*query.filters, *filters})
        if total and query.viewer.audience != STAFF:
            self._given(query.viewer, total)
        matching = self.filtered_query(scope, query, db=db)
        moment = self._moment(scope, query)
        conditions = [
            self._related(scope, query, name, value)
            if name in self.relations
            else self._conditions(scope, query, name, value, moment)
            for name, value in sorted(filters.items())
        ]
        matching = for_company(matching.where(*conditions), db, scope.tenant_id, moment)
        if not total:
            counted = self._one_table(matching.with_only_columns(func.count()))
            return [("", db.execute(counted).scalar_one())]
        currency = self.currencies.get(total)
        for name in filter(None, (total, currency)):
            self._permitted(query.viewer, name)
            self._on_road(name, Use.LIST)
        amount = func.sum(self.fields[total].expression)
        if currency is None:
            summed = self._one_table(matching.with_only_columns(amount))
            summed = for_company(summed, db, scope.tenant_id, moment)
            return [("", db.execute(summed).scalar_one() or 0)]
        code = self.fields[currency].expression
        grouped = self._one_table(
            matching.with_only_columns(code, amount).group_by(code).order_by(code)
        )
        grouped = for_company(grouped, db, scope.tenant_id, moment)
        found = [
            (str(row[0] or ""), row[1])
            for row in db.execute(grouped)
            if row[1] is not None
        ]
        return found or [("", 0)]

    def _binding(self, scope: TenantScope, query: DatasetQuery) -> str:
        """What a cursor belongs to."""
        asked = [
            self.code,
            [[item.field, item.descending] for item in self.order],
            sorted(query.filters.items()),
            sorted(query.ids),
            sorted(query.owners),
            str(query.period_start),
            str(query.period_end),
            str(query.zone),
            str(scope.tenant_id),
            str(query.viewer.person_id),
            query.viewer.audience,
            query.offered,
            sorted(query.kept),
            query.titled,
            [
                self._searched(query.viewer, item, value)
                for name, value in sorted(query.filters.items())
                if (item := self.filters.get(name)) and item.kind == "search"
            ],
        ]
        if query.under:
            asked.append(query.under)
        return hashlib.sha256(json.dumps(asked).encode()).hexdigest()

    def _fingerprint(
        self,
        scope: TenantScope,
        viewer: Viewer,
        field_name: str,
        key: object,
        value: object,
    ) -> str:
        """Says whether a private value is still the one passed, and nothing else:
        it cannot be compared between organisations, people, lists, fields or
        records."""
        if isinstance(value, datetime) and value.utcoffset() is not None:
            value = value.astimezone(UTC)
        said = [
            str(scope.tenant_id),
            str(viewer.person_id),
            viewer.audience,
            self.code,
            field_name,
            str(key),
            _packed(value),
        ]
        return _keyed(b"dotmac.dataset.cursor.value.v1", json.dumps(said))

    def _passed(
        self,
        db: Session,
        scope: TenantScope,
        viewer: Viewer,
        packed: Sequence[Any],
    ) -> list[object]:
        """The order's values of the last record passed. A private one is not in
        the cursor: it is read again by that record's key, and has to be the one
        that was passed, or records would be skipped or shown twice."""
        hidden = {
            place: item[1]
            for place, item in enumerate(packed)
            if item is not None and item[0] == _HIDDEN
        }
        values = [
            None if place in hidden else _unpacked(item)
            for place, item in enumerate(packed)
        ]
        if not hidden:
            return values
        statement = (
            select(
                *(
                    _read_as(self.fields[self.order[place].field].expression)
                    for place in hidden
                )
            )
            .select_from(self.tree)
            .where(
                _in_organisation(
                    self.organisation,
                    scope.tenant_id,
                    viewer,
                    shown=self._shown(viewer.audience) is not None,
                ),
                self.fields[self.key].expression == values[-1],
            )
        )
        statement = for_company(self._one_table(statement), db, scope.tenant_id)
        row = db.execute(statement).first()
        if row is None:
            raise QueryRefused(_STALE)
        for (place, passed), value in zip(hidden.items(), row, strict=True):
            now = self._fingerprint(
                scope, viewer, self.order[place].field, values[-1], value
            )
            if not hmac.compare_digest(now, passed):
                raise QueryRefused(_STALE)
            values[place] = value
        return values

    def _after(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> ColumnElement[bool]:
        expressions = [self.fields[item.field].expression for item in self.order]
        said = self._said(scope, query)
        values = self._passed(db, scope, query.viewer, said["p"])
        passed: list[ColumnElement[bool]] = []
        same: list[ColumnElement[bool]] = []
        for item, expression, value in zip(
            self.order, expressions, values, strict=True
        ):
            if value is None:
                # Empty is last: nothing in this column comes after it.
                beyond: ColumnElement[bool] = false()
                equal = expression.is_(None)
            else:
                if _is_enum(expression):
                    # As the database says it: it may be a value unknown here.
                    said_so = bindparam(None, value, types.String, unique=True)
                    bound: Any = cast(said_so, expression.type)
                else:
                    bound = bindparam(None, value, expression.type, unique=True)
                further = expression < bound if item.descending else expression > bound
                beyond = or_(further, expression.is_(None))
                equal = expression == bound
            passed.append(and_(*same, beyond))
            same.append(equal)
        return or_(*passed)

    def _ordered(
        self,
        scope: TenantScope,
        query: DatasetQuery,
        order: Sequence[OrderBy],
        *extra: Any,
    ) -> Select[Any]:
        """The fields asked for, of the records asked for, in ``order``."""
        for name in query.columns:
            if name not in self.fields and name not in self.related_counts:
                raise QueryRefused(f"not a field of this data: {name!r}")
            self._permitted(query.viewer, name)
            # Staff always name their road. Anyone else is held field by field to
            # what is given to them (``_own_records``), and to the road where the
            # question names one.
            if query.viewer.audience == STAFF or query.road is not None:
                self._on_road(name, query.road)
        if (
            self._guarded()
            or self._held(query)
            or any(
                name in self.related_counts or name in self.answered
                for name in query.columns
            )
        ):
            extra = (*extra, self.fields[self.key].expression.label(_KEY))
        statement = self.filtered_query(scope, query).with_only_columns(
            *(
                _read_as(self.fields[n].expression).label(n)
                for n in query.columns
                if n in self.fields
            ),
            *extra,
        )
        return statement.order_by(
            *(
                (e.desc() if item.descending else e.asc()).nulls_last()
                for item in order
                for e in (self.fields[item.field].expression,)
            )
        )

    def _fill(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        rows: Sequence[Any],
        keys: Sequence[object],
        among: Any,
    ) -> None:
        """Puts each asked count in ``rows``: one grouped statement for each,
        over the records of ``among``."""
        for name in query.columns:
            if rows and (answer := self.answered.get(name)) is not None:
                told = answer.read(db, scope, tuple(keys), query.viewer)
                said = {str(key): value for key, value in told.items()}
                for row, key in zip(rows, keys, strict=True):
                    row[name] = _plain(said.get(str(key)))
                continue
            item = self.related_counts.get(name)
            if not isinstance(item, QueryCount) or not rows:
                continue
            self._record_reached(scope, query.viewer, item.via, name)
            statement = (
                select(item.via, func.count())
                .where(
                    _in_organisation(item.organisation, scope.tenant_id, query.viewer),
                    item.via.in_(among),
                )
                .group_by(item.via)
            )
            if item.where is not None:
                statement = statement.where(item.where)
            found = {str(key): int(total) for key, total in db.execute(statement)}
            for row, key in zip(rows, keys, strict=True):
                row[name] = found.get(str(key), 0)

    def _rows(
        self, db: Session, query: DatasetQuery, found: Sequence[Any]
    ) -> list[dict[str, object]]:
        dialect = db.get_bind().dialect
        readers = {
            name: self.fields[name].expression.type.result_processor(dialect, None)
            for name in query.columns
            if name in self.fields and _is_enum(self.fields[name].expression)
        }
        return [
            {
                n: _plain(row[n], readers.get(n))
                for n in query.columns
                if n in self.fields
            }
            for row in found
        ]

    def unindexed(
        self, sorted_by: Sequence[str], filtered_by: Sequence[str]
    ) -> list[str]:
        """Those of the fields to sort by and the filters that no declared
        index serves. An index serves a column it begins with, or begins with
        after the organisation; a partial index serves none."""
        tenant = _plain_column(self.organisation)
        wanted: dict[str, list[Any]] = {
            name: [self.fields[name].expression]
            for name in sorted_by
            if name != self.key
        }
        unserved = []
        for name in filtered_by:
            if name in self.relations:
                # Each step is probed by its own column.
                for step in self.relations[name][0].steps:
                    there = _plain_of(step.there)
                    leading = (
                        None
                        if step.organisation is THIS_ORGANISATION
                        else _plain_of(step.organisation).name
                    )
                    if not _indexed(there.table, there.name, leading):
                        unserved.append(name)
                        break
                continue
            item = self.filters[name]
            if item.kind == "equals":
                wanted[name] = [self.fields[item.fields[0]].expression]
            elif item.kind == "one_of":
                wanted[name] = [None]
        missing = unserved
        for name, expressions in wanted.items():
            columns: set[tuple[str, str]] = set()
            if expressions[0] is None:
                columns = _touched(self.filters[name], self.fields)
            elif _plain_column(expressions[0]) is not None:
                columns = _columns(expressions[0])
            if not columns or not all(self._indexed(c, tenant) for c in columns):
                missing.append(name)
        return sorted(missing)

    def _indexed(self, column: tuple[str, str], tenant: Any) -> bool:
        if column[0] != self.table.fullname:
            return False
        return _indexed(self.table, column[1], tenant[1] if tenant else None)

    def screen(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        *,
        order: Sequence[OrderBy],
        offset: int,
    ) -> list[dict[str, object]]:
        """``query.limit`` records from ``offset`` on, for a numbered page, in
        the order asked. It always ends on the key."""
        _at_least_one(query.limit)
        for item in order:
            if item.field not in self.fields:
                raise QueryRefused(f"not a field of this data: {item.field!r}")
            self._permitted(query.viewer, item.field)
            # The data's own order is declared in code; any other is asked for.
            if item.field not in [declared.field for declared in self.order]:
                if query.viewer.audience != STAFF:
                    self._given(query.viewer, item.field)
                self._on_road(item.field, Use.SORT)
        ending = next((i for i in order if i.field == self.key), OrderBy(self.key))
        ordering = [i for i in order if i.field != self.key] + [ending]
        statement = self._ordered(scope, query, ordering)
        statement = statement.offset(offset).limit(query.limit)
        statement = for_company(
            self._one_table(statement), db, scope.tenant_id, query.moment
        )
        found = db.execute(statement).mappings().all()
        rows = self._rows(db, query, found)
        self._count_in(db, scope, query, rows, found)
        self._hold_back(db, scope, query, rows, found)
        self._record_shown_rows(db, scope, query, found)
        return rows

    def _count_in(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        rows: Sequence[Any],
        found: Sequence[Any],
    ) -> None:
        if any(
            name in self.related_counts or name in self.answered
            for name in query.columns
        ):
            keys = [row[_KEY] for row in found]
            self._fill(db, scope, query, rows, keys, keys)

    def _others(
        self, past: frozenset[str]
    ) -> list[tuple[Any, frozenset[str], list[Any]]]:
        """What else a row of this data shows: its parents and joined records,
        as (the column holding the other's id, what is passed, its readers that
        have something to write down)."""
        links: list[tuple[Any, frozenset[str], list[Dataset]]] = []
        for name, code in self.seen:
            listed = None if code in past else _listing(code)
            if listed is not None:
                links.append((self.table.c[name], past | {code}, listed[1]))
        for target in self.joined:
            table = _base_table(target).fullname
            if table in past:
                continue
            links.append((target.c.id, past | {table}, _datas_of(table)))
        found = []
        for column, passed, datas in links:
            readers = [
                reader
                for reader in (_reader(data) for data in datas)
                if isinstance(reader, _QueryReader) and reader._guarded(passed)
            ]
            if readers:
                found.append((column, passed, readers))
        return found

    def _guarded(self, past: frozenset[str] = frozenset()) -> bool:
        """Whether a row here may show what must be written down: by this
        data's own word, a parent's or a joined record's."""
        return bool(self.recorded) or bool(self._others(past))

    def _private(
        self,
        db: Session,
        scope: TenantScope,
        viewer: Viewer,
        by: Any,
        values: Sequence[Any],
        past: frozenset[str] = frozenset(),
    ) -> dict[str, set[str]]:
        """Of the rows whose ``by`` is in ``values``, those only ``sees_all``
        showed, by the action to write them under: here or in what they show."""
        found: dict[str, set[str]] = {}
        if self._sees_private(viewer):
            mine = self.own(viewer) if self.own else None
            anyway: set[str] = set()
            if mine is not None:
                _check_sql(self.code, "a condition", mine, through=True)
                own = select(by).select_from(self.tree).where(by.in_(values), mine)
                anyway = {
                    str(value)
                    for value in db.scalars(for_company(own, db, scope.tenant_id))
                }
            if private := {str(value) for value in values} - anyway:
                found[str(self.recorded)] = private
        for column, passed, readers in self._others(past):
            pairs = db.execute(
                select(by, column)
                .select_from(self.tree)
                .where(by.in_(values), column.is_not(None))
            ).all()
            if not pairs:
                continue
            others = list({other for _, other in pairs})
            for reader in readers:
                there = reader._private(
                    db, scope, viewer, reader.table.c.id, others, passed
                )
                for action, ids in there.items():
                    if under := {str(row) for row, up in pairs if str(up) in ids}:
                        found.setdefault(action, set()).update(under)
        return found

    def _sees_private(self, viewer: Viewer) -> bool:
        return bool(
            self.recorded and self.sees_all is not None and viewer.holds(self.sees_all)
        )

    def _actions_of(
        self, viewer: Viewer, past: frozenset[str] = frozenset()
    ) -> set[str]:
        """The actions a total over this data would have to be written under."""
        found = {str(self.recorded)} if self._sees_private(viewer) else set()
        for _, passed, readers in self._others(past):
            for reader in readers:
                found |= reader._actions_of(viewer, passed)
        return found

    def record_totals(
        self, scope: TenantScope, viewer: Viewer, filters: Iterable[str]
    ) -> None:
        """A total gives no rows, but narrowed to one record it is the amount:
        that totals were asked, and by which filters, is written, or refused."""
        if viewer.system or viewer.audience != STAFF:
            return
        try:
            for action in sorted(self._actions_of(viewer)):
                private_reads.totals(
                    scope.tenant_id,
                    viewer.person_id,
                    self.code,
                    action,
                    sorted(filters),
                )
        except Exception as exc:
            raise QueryRefused(f"{self.code}: the read could not be recorded") from exc

    def _record_reached(
        self, scope: TenantScope, viewer: Viewer, column: Any, name: str
    ) -> None:
        """A count over, or a filter through, the table of ``column`` answers a
        number or yes/no about its records: written like a total of its data."""
        table = _base_table(_plain_of(column).table).fullname
        for data in _datas_of(table):
            reader = _reader(data)
            if isinstance(reader, _QueryReader):
                reader.record_totals(scope, viewer, [name])

    def record_private(
        self,
        db: Session,
        scope: TenantScope,
        viewer: Viewer,
        by: Any,
        values: Sequence[Any],
    ) -> None:
        """Write down what only ``sees_all`` showed, or refuse the read."""
        if not values or viewer.system or viewer.audience != STAFF:
            return
        try:
            for action, ids in self._private(db, scope, viewer, by, values).items():
                private_reads.seen(
                    scope.tenant_id, viewer.person_id, self.code, action, sorted(ids)
                )
        except Exception as exc:
            raise QueryRefused(f"{self.code}: the read could not be recorded") from exc

    def _held(self, query: DatasetQuery) -> list[tuple[str, Held]]:
        """The asked fields this viewer is given only for some records."""
        if self.resource is None or query.viewer.audience == STAFF:
            return []
        kind = self.resource.model.__kind__.code
        return [
            (name, condition)
            for name in query.columns
            if (condition := _HELD_BACK.get((kind, query.viewer.audience, name)))
        ]

    def _hold_back(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        rows: list[dict[str, object]],
        found: Sequence[Any],
    ) -> None:
        for name, condition in self._held(query) if found else ():
            key = self.fields[self.key].expression
            given = set(
                db.scalars(
                    select(key)
                    .select_from(self.tree)
                    .where(
                        key.in_([row[_KEY] for row in found]),
                        condition(db, scope.tenant_id, datetime.now(UTC)),
                    )
                )
            )
            for row, seen in zip(rows, found, strict=True):
                if seen[_KEY] not in given:
                    row[name] = None

    def _record_shown_rows(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        found: Sequence[Any],
    ) -> None:
        """Both roads that give rows: the list's pages and ``page``."""
        if found and self._guarded():
            key = self.fields[self.key].expression
            keys = [row[_KEY] for row in found]
            self.record_private(db, scope, query.viewer, key, keys)

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        _at_least_one(query.limit)
        ordered = [self.fields[item.field].expression for item in self.order]
        moment = self._moment(scope, query)
        statement = self._ordered(
            scope,
            query,
            self.order,
            *(_read_as(e).label(f"{_ORDER}{i}") for i, e in enumerate(ordered)),
        )
        if query.after is not None:
            statement = statement.where(self._after(db, scope, query))
        statement = statement.limit(query.limit + 1)
        statement = for_company(self._one_table(statement), db, scope.tenant_id, moment)
        found = db.execute(statement).mappings().all()
        taken = found[: query.limit]
        rows = self._rows(db, query, taken)
        self._count_in(db, scope, query, rows, taken)
        self._hold_back(db, scope, query, rows, taken)
        self._record_shown_rows(db, scope, query, taken)
        if len(found) <= query.limit:
            return DatasetPage(rows)
        said = {
            "q": self._binding(scope, query),
            "m": moment.isoformat(),
            "e": int(clock.time()) + _CURSOR_SECONDS,
            "p": [
                [
                    _HIDDEN,
                    self._fingerprint(
                        scope,
                        query.viewer,
                        item.field,
                        taken[-1][f"{_ORDER}{len(ordered) - 1}"],
                        taken[-1][f"{_ORDER}{i}"],
                    ),
                ]
                if not self._told(query, item.field)
                else _packed(taken[-1][f"{_ORDER}{i}"])
                for i, item in enumerate(self.order)
            ],
        }
        body = _encoded(json.dumps(said).encode())
        cursor = f"{body}.{_signature(body)}"
        if len(cursor) > _CURSOR_MOST:
            raise QueryRefused(f"{self.code}: a value is too long to page past")
        return DatasetPage(rows, cursor)


def _indexed(table: Table, column: str, leading: str | None) -> bool:
    """Whether a whole index of ``table`` begins with ``column``, or with
    ``leading`` (the organisation) and then ``column``."""
    keys = [
        [c.name for c in index.columns]
        for index in table.indexes
        if index.dialect_options["postgresql"].get("where") is None
    ]
    keys.append([c.name for c in table.primary_key.columns])
    keys += [
        [c.name for c in constraint.columns]
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    ]
    return any(key[:1] == [column] or key[:2] == [leading, column] for key in keys)


def _plain(value: object, read: Callable[[Any], object] | None = None) -> object:
    if read is not None and value is not None:
        try:
            value = read(value)
        except LookupError:
            return value
    if isinstance(value, Enum):
        return value.value
    return str(value) if isinstance(value, UUID) else value


def _touched(
    item: QueryFilter, fields: Mapping[str, QueryField]
) -> set[tuple[str, str]]:
    """The columns a filter's fields and conditions read."""
    read: set[tuple[str, str]] = set()
    for _, condition in item.conditions:
        if not isinstance(condition, ClauseElement) and callable(condition):
            condition = condition(date(2000, 1, 1))
        read |= _columns(condition)
    for name in item.fields:
        read |= _columns(fields[name].expression)
    return read


def _reads(
    item: QueryFilter, fields: Mapping[str, QueryField], identity: set[tuple[str, str]]
) -> tuple[str, ...]:
    """The fields a filter reads: those it names, and every private column's own
    field that they, or its conditions, touch."""
    read = _touched(item, fields) - identity
    others = tuple(
        name
        for name, other in fields.items()
        if name not in item.fields
        and (item.kind == "one_of" or other.column.private)
        and _plain_column(other.expression) in read
    )
    return item.fields + others


def _source_filter(
    code: str,
    item: QueryFilter,
    fields: Mapping[str, QueryField],
    identity: set[tuple[str, str]],
    private: set[tuple[str, str]],
    guarded: Mapping[tuple[str, str], str],
    known: set[tuple[str, str]],
) -> SourceFilter:
    if missing := set(item.fields) - set(fields):
        raise ValueError(f"{code}: filter {item.name!r} reads no field {missing}")
    for _, condition in item.conditions:
        if not isinstance(condition, ClauseElement) and callable(condition):
            condition = condition(date(2000, 1, 1))
        _check_sql(code, "a condition", condition)
        for table, name in sorted(_columns(condition) - known):
            raise ValueError(
                f"{code}: filter {item.name!r} reads {table}.{name}, "
                "which no field declares"
            )
    rights = {p for n in item.fields if (p := fields[n].column.permission)}
    # A private column read in a condition, offered as a field or not.
    hidden = bool((_touched(item, fields) - identity) & private)
    permission = rights.pop() if len(rights) == 1 else None
    # What it reads under a right, whether or not a field offers the column.
    touched = _touched(item, fields) - identity
    needed = tuple(sorted({guarded[c] for c in touched if c in guarded}))
    if item.kind == "search":
        for name in item.fields:
            kind = fields[name].expression.type
            if not isinstance(kind, types.String) or isinstance(kind, types.Enum):
                raise ValueError(f"{code}: {name!r} is not text to search in")
        if not item.fields:
            raise ValueError(f"{code}: a search names its fields")
        # No right of the searched fields: the reader leaves out what a person
        # may not see.
        return SourceFilter(
            item.name,
            reads=_reads(item, fields, identity),
            private=hidden,
            free_text=True,
        )
    if item.kind == "among":
        return SourceFilter(
            item.name,
            permission=item.permission,
            recorded=bool(item.choices),
            values=item.choices,
            reads=(),
        )
    if item.kind == "asker":
        return SourceFilter(item.name, recorded=True, values=("yes",), reads=())
    if item.kind == "equals":
        column = fields[item.fields[0]].column
        if _python_type(fields[item.fields[0]].expression) is None:
            raise ValueError(f"{code}: filter {item.name!r} has no type to compare")
        kind = column.type if item.name == column.name else ColumnType.TEXT
        return SourceFilter(
            item.name,
            type=kind,
            permission=permission,
            reads=_reads(item, fields, identity),
            private=hidden,
            rights=needed,
        )
    values = tuple(value for value, _ in item.conditions)
    if not values:
        raise ValueError(f"{code}: filter {item.name!r} lists no values")
    # The words are fixed in code, so the audit line may keep them.
    return SourceFilter(
        item.name,
        # a right the filter states itself: without it, it does not exist
        permission=item.permission,
        recorded=True,
        values=values,
        reads=_reads(item, fields, identity),
        private=hidden,
        rights=needed,
    )


def _source_relation(
    item: RelatedFilter,
    fields: Mapping[str, QueryField],
    declared: Mapping[tuple[str, str], _Marks],
    private: set[tuple[str, str]],
) -> SourceFilter:
    """The filter's rights: each step's, the end's, and that of the data's own
    column the first step starts at."""
    start = _plain_column(item.steps[0].here)
    assert start is not None
    right = declared[start][0] if start in declared else None
    rights = [*(step.permission for step in item.steps), item.permission, right]
    needed = tuple(dict.fromkeys(r for r in rights if r))
    reads = tuple(
        name
        for name, other in fields.items()
        if _plain_column(other.expression) == start
    )
    return SourceFilter(
        item.name,
        reads=reads,
        private=start in private,
        rights=needed,
        id_set=_id_kind(item),
        record=item.record,
    )


def _check_marks(data: Dataset, filters: Mapping[str, QueryFilter]) -> None:
    """In a marked data object a declared search or filter reads only fields
    marked for it: a declaration that could only ever be refused does not start."""
    for item in data.filters:
        declared = filters.get(item.name)
        search_of = declared if declared and declared.kind == "search" else None
        road = Use.SEARCH if search_of else Use.FILTER
        reads = search_of.fields if search_of else item.reads
        if unmarked := [
            name for name in reads if name != data.key and not data.allows(name, road)
        ]:
            raise ValueError(
                f"{data.code}: filter {item.name!r} reads {unmarked}, not marked "
                f"for {road.name}"
            )


def _base_table(selectable: Any) -> Any:
    return selectable.element if isinstance(selectable, Alias) else selectable


def _listing(code: str) -> tuple[Any, list[Dataset]] | None:
    """The kind ``code`` and every data object that lists it under its own right;
    ``None`` when that cannot be established."""
    target = kind_named(code)
    if target is None:
        return None
    declared, table = target
    try:
        installed = contributions.installed_datasets()
    except contributions.ContributionError:
        return None
    datas = [
        data
        for data in installed
        if data.table == table.fullname
        and data.permission == declared.read
        and isinstance(data.reader, _QueryReader)
    ]
    return (declared, datas) if datas else None


def owner_kind(said: Any) -> str:
    """The kind a column says whose a record is by: a link inside the module or
    to another module's kind. "": it links none."""
    if said is None:
        return ""
    return str((said.outside.kind if said.outside else said.link) or "")


def own_ids(account: Any, person_id: UUID) -> Any:
    """What a staff member's own rows hold in ``account``: their party id, or,
    for a link to a kind that names a party (``party_id``), their records of
    it. A link to anything else matches nothing."""
    column: Any = getattr(account, "expression", account)
    name = owner_kind(field_of(column))
    found = kind_named(name) if name else None
    if found is not None and "party_id" in found[1].c:
        return select(found[1].c.id).where(found[1].c.party_id == person_id)
    return [str(person_id) if _python_type(column) is str else person_id]


def _ids_seen(
    code: str, scope: TenantScope, viewer: Viewer
) -> list[Select[Any]] | None:
    """The ids of the kind ``code`` this person sees, by every data object that
    lists it under its own right; ``None`` when they see none. For anyone but
    staff those are the ones shown to their audience, at least one: a list made
    for staff alone says nothing of what an outsider sees."""
    listed = _listing(code)
    if listed is None:
        return None
    _, datas = listed
    if viewer.audience != STAFF:
        datas = [d for d in datas if _reader(d)._shown(viewer.audience) is not None]
    readers: list[Any] = [data.reader for data in datas]
    if not readers or not all(reader.may_read(viewer) for reader in readers):
        return None
    found = []
    for data in datas:
        reader: Any = data.reader
        asked = DatasetQuery(viewer, (reader.key,), {}, None, 1)
        statement = reader.filtered_query(scope, asked)
        found.append(statement.with_only_columns(reader.table.c.id).correlate(None))
    return found


def _datas_of(table: str) -> list[Dataset]:
    """The data objects that list the records of one table."""
    try:
        installed = contributions.installed_datasets()
    except contributions.ContributionError:
        return []
    return [data for data in installed if data.table == table]


def _reader(data: Dataset) -> Any:
    """The reader of a data object `_listing` gave: always a declared query."""
    return data.reader


def record_shown(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    ids: Sequence[Any],
) -> None:
    """For a road that shows records of the kind ``code`` without reading rows
    through a data object (a file of the record, a preview, a module's own page
    or download): write down those only ``sees_all`` shows, or refuse."""
    listed = _listing(code)
    for data in listed[1] if listed else ():
        reader: Any = data.reader
        reader.record_private(db, scope, viewer, reader.table.c.id, ids)


def _ids_to_act(
    code: str, scope: TenantScope, viewer: Viewer, need: str | None
) -> list[Select[Any]] | None:
    """``_ids_seen`` for doing something: seen, and theirs also for what doing it
    needs. Only customers have needs; for anyone else it is what they see."""
    seen = _ids_seen(code, scope, viewer)
    if seen is None or viewer.audience != CUSTOMER:
        return seen
    acted = _ids_seen(code, scope, replace(viewer, doing=need))
    return None if acted is None else [*seen, *acted]


def _check_limited_reads(
    code: str,
    primary: Any,
    seen: tuple[tuple[str, str], ...],
    joins: Sequence[QueryJoin],
    counts: Sequence[QueryCount],
    relations: Iterable[RelatedFilter],
) -> None:
    """A join, count or filter reads another table without its rows' parents.
    Refused for a table seen through parents, except where this data's own rows
    already settle it: its parent, a block of its fields, or its own lines."""
    base = _base_table(primary)
    own = kind_of(base)
    mine = None if own is None else own.code

    def own_rows_only(table: Any, column: str) -> bool:
        return mine is not None and seen_through(table) == ((column, mine),)

    for item in joins:
        table = _base_table(_selectable(item.target))
        if not seen_through(table) or own_rows_only(table, "id"):
            continue
        theirs = kind_of(table)
        read = _columns(item.on)
        if theirs is None or not any(
            (primary.fullname, name) in read
            for name, parent in seen
            if parent == theirs.code
        ):
            raise ValueError(
                f"{code}: a join to {table.name} would show rows past their parents"
            )
    for count in counts:
        via: Any = _plain_of(count.via)
        table = _base_table(via.table)
        if seen_through(table) and not own_rows_only(table, via.name):
            raise ValueError(f"{code}: a count over {table.name} passes its parents")
    for relation in relations:
        for place, step in enumerate(relation.steps):
            there: Any = _plain_of(step.there)
            table = _base_table(there.table)
            if seen_through(table) and (place or not own_rows_only(table, there.name)):
                raise ValueError(
                    f"{code}: a filter over {table.name} passes its parents"
                )


@dataclass(frozen=True)
class AddedFields:
    """A module's fields on another data object: its block of fields (a kind
    that ``extends`` the object's kind), as columns, filters, search and file
    columns of that object. Declared on the adding module's manifest and there
    only while it is loaded. ``needs`` names further modules the fields point
    into: with one of them not loaded the fields are left out, and what is
    stored stays. A person without the block's read right does not get them."""

    dataset: str
    model: Any
    fields: Sequence[QueryField]
    filters: Sequence[QueryFilter] = ()
    needs: tuple[str, ...] = ()


def add_fields(data: Dataset, additions: Sequence[AddedFields]) -> Dataset:
    """``data`` with the fields of ``additions``, refused as ``query_dataset``
    refuses a declaration."""
    reader = data.reader
    if not isinstance(reader, _QueryReader):
        raise ValueError(f"{data.code}: fields are added to query_dataset data only")
    said = dict(reader.declared_with)
    primary = _selectable(said["model"])
    own = kind_of(_base_table(primary))
    fields = list(said["fields"])
    filters = list(said["filters"])
    joins = list(said["joins"])
    for added in additions:
        table = _selectable(added.model)
        block = kind_of(_base_table(table))
        if (
            own is None
            or block is None
            or block.extends is None
            or block.extends.kind != own.code
        ):
            raise ValueError(f"{data.code}: added fields are a block of its own kind")
        for item in added.fields:
            column = item.column
            if column.permission is not None:
                raise ValueError(
                    f"{data.code}: {column.name!r} takes the block's read right"
                )
            if column.uses is not None and column.uses & (Use.CREATE | Use.CHANGE):
                raise ValueError(
                    f"{data.code}: {column.name!r}: forms do not write added fields"
                )
            if any(name != table.fullname for name, _ in _columns(item.expression)):
                raise ValueError(
                    f"{data.code}: {column.name!r} reads the block's table only"
                )
            fields.append(
                QueryField(replace(column, permission=block.read), item.expression)
            )
        filters.extend(added.filters)
        joins.append(
            join(
                added.model,
                and_(
                    table.c.id == primary.c.id,
                    table.c.tenant_id == primary.c.tenant_id,
                ),
            )
        )
    said.update(fields=tuple(fields), filters=tuple(filters), joins=tuple(joins))
    built = query_dataset(**said)
    built_reader: Any = built.reader
    built_reader.resource = reader.resource
    return replace(
        data,
        columns=built.columns,
        reader=built.reader,
        filters=built.filters,
        reaches=built.reaches,
    )


def query_dataset(
    *,
    code: str,
    label: str,
    permission: str,
    model: Any,
    organisation: Any,
    key: str,
    fields: Sequence[QueryField],
    filters: Sequence[QueryFilter | RelatedFilter] = (),
    order: Sequence[OrderBy] = (),
    joins: Sequence[QueryJoin] = (),
    period: Any = None,
    sees_all: str | None = None,
    own: Callable[[Viewer], ColumnElement[bool] | None] | None = None,
    every_reader_sees_all: bool = False,
    barred: Callable[[Viewer], ColumnElement[bool]] | None = None,
    export_permission: str | None = None,
    currencies: Mapping[str, str] | None = None,
    related: Sequence[RelatedColumns] = (),
    label_id: str = "",
    protections: Sequence[ColumnProtection] = (),
    counts: Sequence[QueryCount] = (),
    computed: Sequence[QueryComputed] = (),
    title: str | Sequence[str] | None = None,
    shown_as: str = "",
    offered: Any = None,
    elsewhere: Any = None,
    named_search: Callable[[UUID, str], ColumnElement[bool]] | None = None,
    row_right: Any = None,
    lines_of: LinesOf | None = None,
    shown_to: Sequence[ShownTo] = (),
    made: frozenset[str] = frozenset(),
    sees_all_recorded: str = "",
    known_only: Callable[[UUID, Viewer], ColumnElement[bool]] | None = None,
) -> Dataset:
    """A ``Dataset`` with its reader, or a refusal of the declaration.

    The ``key`` stands in page cursors and links: it must be meaningless.

    ``elsewhere`` is what may be chosen in the box of another module's record:
    a condition on the data's own table that no person and no right changes.
    There ``barred`` is asked beside it with no right held. The record a box
    already holds is shown as ``barred`` has it for somebody who holds no
    right.

    ``barred`` is a condition on the staff's rows that no right lifts: what a
    person may not see whatever they hold. ``known_only`` is one more such
    condition that needs the organisation (`private_records`), for every audience.

    ``sees_all_recorded`` is an audit action the module declares: a read that
    returns records only ``sees_all`` showed is written under it
    (`private_reads`), or refused.

    ``named_search(tenant_id, words)`` is the condition of the records a box
    finds by ``words`` besides their title, where a computed column names them
    (``shown_as``). Whoever is not staff is found by these words alone.

    A model whose kind is seen through other records (``doctype.seen_through``)
    is read through them on every road."""
    declared_with = dict(locals())
    limited = sees_all is not None and own is not None
    if (sees_all is None) != (own is None) or limited == every_reader_sees_all:
        raise ValueError(
            f"{code}: say who sees what: sees_all with own, or every_reader_sees_all"
        )
    refuse_reserved_names(
        code,
        [
            name
            for name in (
                *(f.column.name for f in fields),
                *(c.column.name for c in counts),
                *(c.column.name for c in computed),
                *(f.name for f in filters),
            )
            # the fields people make, added by `record_own_fields` alone
            if name not in made
        ],
    )
    by_name = {item.column.name: item for item in fields}
    answered = {item.column.name: item for item in computed}
    if len(answered) != len(computed) or set(answered) & (
        set(by_name) | {c.column.name for c in counts}
    ):
        raise ValueError(f"{code}: a computed column is declared twice")
    # One that sorts by an expression is also a field with that expression.
    ordered_by = [
        QueryField(c.column, c.order) for c in computed if c.order is not None
    ]
    fields = (*fields, *ordered_by)
    by_name = {item.column.name: item for item in fields}
    by_filter = {item.name: item for item in filters if isinstance(item, QueryFilter)}
    by_relation = {
        item.name: item for item in filters if isinstance(item, RelatedFilter)
    }
    by_count = {item.column.name: item for item in counts}
    if len(by_count) != len(counts) or set(by_count) & set(by_name):
        raise ValueError(f"{code}: a count is declared twice")
    declared_filters = len(by_filter) + len(by_relation)
    if len(by_name) != len(fields) or declared_filters != len(filters):
        raise ValueError(f"{code}: a field or filter is declared twice")
    for item in joins:
        _check_join(code, item)
    for one in fields:
        what = f"field {one.column.name!r}"
        _check_sql(code, what, one.expression, subqueries=False)
    _check_organisation(code, organisation, _selectable(model))
    for one in fields:
        if isinstance(one, QueryPresence):
            continue
        if looks_secret(one.column.name) or any(
            isinstance(part, Column) and holds_secret(part)
            for part in visitors.iterate(_plain_of(one.expression))
        ):
            raise ValueError(
                f"{code}: {one.column.name!r} holds a secret, which no road reads"
            )
    if offered is not None:
        _check_sql(code, "offered", offered, subqueries=False)
        if any(t != _selectable(model).fullname for t, _ in _columns(offered)):
            raise ValueError(f"{code}: offered reads only the data's own table")
    if elsewhere is not None:
        _check_sql(code, "elsewhere", elsewhere, subqueries=False)
        if any(t != _selectable(model).fullname for t, _ in _columns(elsewhere)):
            raise ValueError(f"{code}: elsewhere reads only the data's own table")
    if period is not None:
        _check_sql(code, "the period", period, subqueries=False)

    primary = _selectable(model)
    seen = seen_through(_base_table(primary))
    _check_limited_reads(code, primary, seen, joins, counts, by_relation.values())
    for shown in shown_to:
        if shown.names and (seen or shown.account is not None):
            raise ValueError(f"{code}: names are given of a list nobody owns")
        if shown.account is None:
            if shown.named is None and not seen and not shown.names:
                raise ValueError(
                    f"{code}: shown to {shown.audience!r}: name the account column, "
                    "or be seen through a parent"
                )
        else:
            account = _plain_column(shown.account)
            if account is None or account[0] != primary.fullname:
                raise ValueError(f"{code}: the account is a column of {primary}")
    for one in fields:
        if one.column.to and any(
            t != primary.fullname for t, _ in _columns(one.expression)
        ):
            raise ValueError(
                f"{code}: {one.column.name!r} reads another record, which is shown "
                "by its own declaration only"
            )
    if key not in by_name:
        raise ValueError(f"{code}: the key is one of the fields")
    primary_key = {(primary.fullname, c.name) for c in primary.primary_key.columns}
    organised = set() if organisation is THIS_ORGANISATION else _columns(organisation)
    own_keys = primary_key | organised
    declared = _protections(code, by_name, protections)
    # No join may match on what a permission keeps: who matches would show it.
    guarded = {c for c, (right, _) in declared.items() if right is not None}
    # What a fixed condition may read: the declared columns and the keys.
    known = own_keys | set(declared)
    for item in joins:
        target = _selectable(item.target)
        base: Any = target.element if isinstance(target, Alias) else target
        keys = own_keys | {(base.fullname, c.name) for c in base.primary_key.columns}
        known |= keys
        for column in sorted((_columns(item.on) & guarded) - keys):
            raise ValueError(
                f"{code}: a join may not read the protected {column[0]}.{column[1]}"
            )
    private = {c for c, (_, hidden) in declared.items() if hidden}
    shadowed = _shadowed(joins, private)
    for column in sorted(shadowed):
        if column in declared and not declared[column][1]:
            raise ValueError(
                f"{code}: {column[0]}.{column[1]} shows a private column through "
                "a join: mark it private"
            )
    _check_computed(code, by_name, declared, own_keys, shadowed)
    kept: dict[str, set[tuple[str, str]]] = {}
    for column, (right, _) in declared.items():
        if right is not None:
            kept.setdefault(right, set()).add(column)
    identity = by_name[key].expression
    identity = getattr(identity, "expression", identity)
    if not (
        isinstance(identity, Column)
        and identity.table == primary
        and not identity.nullable
        and {identity.name} in _unique_sets(identity.table)
        and _python_type(identity) is not None
    ):
        raise ValueError(f"{code}: the key is a unique, non-empty column of the model")

    for counted_item in counts:
        _check_count(code, counted_item, identity)
    relations: dict[str, SourceFilter] = {}
    for relation in by_relation.values():
        if relation.name in by_name or relation.name in by_count:
            raise ValueError(f"{code}: {relation.name!r} is a field and a relation")
        assert isinstance(primary, Table)
        _check_related(code, relation, primary)
        relations[relation.name] = _source_relation(
            relation, by_name, declared, private | shadowed
        )

    ordering = tuple(order)
    names = [item.field for item in ordering]
    if key not in names:
        ordering += (OrderBy(key),)
        names.append(key)
    if names[-1] != key or len(set(names)) != len(names) or set(names) - set(by_name):
        raise ValueError(f"{code}: order by distinct fields, the key last")
    for name in names:
        kind = by_name[name].expression.type
        if isinstance(kind, types.REAL) or (
            isinstance(kind, types.Float)
            and kind.precision is not None
            and kind.precision <= 24
        ):
            raise ValueError(f"{code}: single precision cannot be ordered by")
    if any(by_name[name].column.permission is not None for name in names):
        raise ValueError(f"{code}: the order would show a field kept by permission")
    if period is not None:
        kind = period.type
        if not isinstance(kind, types.Date) and not (
            isinstance(kind, types.DateTime) and kind.timezone
        ):
            raise ValueError(f"{code}: a period is a date or a moment with its zone")
        read = _columns(period) - primary_key
        if any(read & columns for columns in kept.values()):
            raise ValueError(
                f"{code}: the period would read a field kept by permission"
            )

    source_filters = tuple(
        relations[item.name]
        if isinstance(item, RelatedFilter)
        else _source_filter(
            code,
            item,
            by_name,
            primary_key,
            private | shadowed,
            {c: right for c, (right, _) in declared.items() if right is not None},
            known,
        )
        for item in filters
    )
    if sees_all_recorded and sees_all is None:
        raise ValueError(f"{code}: sees_all_recorded needs sees_all")
    reader = _QueryReader(
        recorded=sees_all_recorded,
        code=code,
        model=model,
        organisation=organisation,
        key=key,
        fields=by_name,
        filters=by_filter,
        order=ordering,
        joins=tuple(joins),
        period=period,
        sees_all=sees_all,
        own=own,
        barred=barred,
        known_only=known_only,
        kept=kept,
        known=known,
        hidden=frozenset(n for n in names if n != key and by_name[n].column.private),
        counts={
            **by_count,
            **{n: c for n, c in answered.items() if c.order is None},
        },
        answered=answered,
        relations={
            name: (item, relations[name].rights) for name, item in by_relation.items()
        },
        filter_reads={item.name: item.reads for item in source_filters},
        row_right=row_right,
        offered=offered,
        elsewhere=elsewhere,
        named_search=named_search,
        shown_as=shown_as,
        currencies=dict(currencies or {}),
        owner=lines_of.field if lines_of else None,
        shown_to=tuple(shown_to),
        permission=permission,
        seen=seen,
        declared_with=declared_with,
        named_by=(
            (title,)
            if isinstance(title, str)
            else tuple(title or (item.field for item in order[:1]))
        ),
    )
    everything = select(
        *(item.expression.label(name) for name, item in by_name.items())
    ).select_from(reader.tree)
    if organisation is not THIS_ORGANISATION:
        everything = everything.where(organisation == None)  # noqa: E711
    if len(everything.get_final_froms()) != 1:
        raise ValueError(f"{code}: a field reads a table that is not joined")
    data = Dataset(
        code=code,
        title=title if isinstance(title, str) else tuple(title or ()),
        shown_as=shown_as,
        table=_selectable(model).fullname,
        reaches=tuple(
            sorted(
                {_plain_of(item.via).table.fullname for item in counts}
                | {
                    _plain_of(step.there).table.fullname
                    for relation in by_relation.values()
                    for step in relation.steps
                }
            )
        ),
        label=label,
        label_id=label_id,
        columns=(
            *(f.column for f in fields),
            *(c.column for c in counts),
            *(c.column for c in computed if c.order is None),
        ),
        permission=permission,
        reader=reader,
        filters=source_filters,
        dated=period is not None,
        currencies=currencies or {},
        sees_all=sees_all,
        key=key,
        related=tuple(related),
        export_permission=export_permission,
        order=tuple(names),
        lines_of=lines_of,
        shown_to=tuple(shown_to),
    )
    _check_marks(data, by_filter)
    return data


def enum_choices(
    prefix: str, values: type[Enum]
) -> tuple[tuple[str, LocalizedText], ...]:
    """The ``choices`` of a field that holds ``values``: each value, with the
    message id ``<prefix>.<value>`` and the value itself as the default word."""
    return tuple(
        (str(item.value), LocalizedText(f"{prefix}.{item.value}".lower(), item.value))
        for item in values
    )


@dataclass(frozen=True, slots=True)
class ListReading:
    """One screen of a list. ``filters`` are those that were applied, ``after``
    the cursor that was used (``None`` on the first screen), ``columns`` those
    this viewer may see, private ones included: the rows hold them and no other.
    A file made without naming its fields leaves the private ones out."""

    total: int
    rows: Sequence[Mapping[str, object]]
    filters: Mapping[str, str]
    limit: int
    after: str | None
    following: str | None
    columns: tuple[str, ...]

    def links(
        self, path: str, sizes: Sequence[int], *, fixed: tuple[str, ...] = ()
    ) -> tuple[str | None, str | None, list[tuple[int, str]]]:
        """The first screen (``None`` when on it), the next one and the same
        list in other sizes. ``fixed`` names filters the address never says."""

        def link(limit: int, after: str | None = None) -> str:
            said = {k: v for k, v in self.filters.items() if k not in fixed}
            params = {**said, "limit": limit, "after": after}
            return f"{path}?{urlencode({k: v for k, v in params.items() if v})}"

        return (
            link(self.limit) if self.after else None,
            link(self.limit, self.following) if self.following else None,
            [(size, link(size)) for size in sizes],
        )


def read_list(
    data: Dataset,
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    filters: Mapping[str, str],
    *,
    after: str | None = None,
    limit: int,
) -> ListReading:
    """What a list page shows. Without the data's permission nothing is read. A
    field kept by a permission the viewer lacks is left out. A value that is none
    of a choice field's is left out, and a page link that is old or another's
    starts the list again. Any other refusal is raised."""
    _may_read(data, viewer)
    _at_least_one(limit)
    kept = _asked(data, filters)
    columns = tuple(
        column.name
        for column in data.columns
        if (column.permission is None or viewer.holds(column.permission))
        # A marked field is here only when it is on the list.
        and (column.uses is None or column.uses & (Use.LIST | Use.PICK))
    )

    def query(cursor: str | None) -> DatasetQuery:
        return DatasetQuery(viewer, columns, kept, cursor, limit, road=Use.LIST)

    total = data.reader.count(db, scope, query(None))
    try:
        found = data.reader.page(db, scope, query(after))
    except ReaderNotConfigured:
        raise
    except QueryRefused:
        if not after:
            raise
        after = None
        found = data.reader.page(db, scope, query(None))
    return ListReading(
        total, found.rows, kept, limit, after or None, found.next, columns
    )


def _may_read(data: Dataset, viewer: Viewer) -> None:
    if not viewer.holds(data.permission):
        raise QueryRefused("these records need a permission")


def _asked(data: Dataset, filters: Mapping[str, str]) -> dict[str, str]:
    """The filters that are applied: no empty value, and no value that is none of
    a choice field's."""
    choices = {
        column.name: {value for value, _ in column.choices}
        for column in data.columns
        if column.type == ColumnType.CHOICE
    }
    return {
        name: value
        for name, value in filters.items()
        if value and (name not in choices or value in choices[name])
    }


def all_records(
    data: Dataset,
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    ids: Sequence[str],
    filters: Mapping[str, str] | None = None,
) -> bool:
    """Whether there are ``ids`` and every one of them is a record this viewer
    reads in the list with ``filters``."""
    _may_read(data, viewer)
    if not ids:
        return False
    key = data.key
    if key is None:
        raise QueryRefused(f"{data.code}: this data names no record id")
    kept = _asked(data, filters or {})
    asked = DatasetQuery(viewer, (key,), kept, None, 1, ids=tuple(ids), road=Use.LIST)
    return data.reader.count(db, scope, asked) == len(set(ids))


__all__ = [
    "AddedFields",
    "ColumnProtection",
    "Condition",
    "ListReading",
    "OrderBy",
    "QueryCount",
    "QueryField",
    "QueryFilter",
    "QueryJoin",
    "QueryRefused",
    "ReaderNotConfigured",
    "RelatedFilter",
    "Step",
    "THIS_ORGANISATION",
    "add_fields",
    "all_records",
    "allow_row_function",
    "among",
    "among_mine",
    "asked_by",
    "company_today",
    "company_zone_name",
    "for_company",
    "given_only_while",
    "still_given",
    "asc",
    "computed",
    "counted",
    "QueryComputed",
    "desc",
    "enum_choices",
    "equals",
    "field",
    "install_this_organisation",
    "join",
    "one_of",
    "protect",
    "query_dataset",
    "read_list",
    "related",
    "search",
    "through",
]

"""What a module declares so its records can be listed, exported and reported.

A ``Dataset`` is typed columns, the filters it understands, the permission it
needs and a reader. The reader belongs to the declaring module and decides which
rows ``query.viewer`` may see; there is no "all rows" query without a viewer.

Declarations only: nothing here reads a database or does any reporting work.
The module that collects datasets is ``dotmac-reporting``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, tzinfo
from decimal import Decimal
from enum import Flag, StrEnum, auto
from typing import TYPE_CHECKING, Any, Final, Protocol, runtime_checkable
from uuid import UUID

from dotmac_kernel.audit_columns import looks_secret, looks_sensitive
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.web_surfaces import AUDIENCES, CUSTOMER, STAFF, LocalizedText

if TYPE_CHECKING:
    from sqlalchemy import Select
    from sqlalchemy.orm import Session

#: Who may be shown data besides staff.
OTHERS: Final = frozenset(AUDIENCES) - {STAFF}
#: A signed-in staff member asking for their own records only (``shown_to(STAFF)``).
#: Treated like an outsider everywhere: named fields, own rows, own actions.
OWN: Final = "own"

_CODE: Final = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")


class ColumnType(StrEnum):
    TEXT = "text"
    INTEGER = "integer"
    DECIMAL = "decimal"
    MONEY = "money"
    DATETIME = "datetime"
    DATE = "date"
    BOOLEAN = "boolean"
    #: One of a list of values fixed in code (``SourceColumn.choices``). A list
    #: that people edit is a related record.
    CHOICE = "choice"


class Use(Flag):
    """The roads a field is marked for. A data object marks all its fields (the
    key may stay unmarked: it is the record's id) or none; in a marked one a
    field appears only on the roads it names."""

    #: Shown on the list.
    LIST = auto()
    #: A person may add it to the list.
    PICK = auto()
    #: On the record page.
    PAGE = auto()
    CREATE = auto()
    CHANGE = auto()
    #: Both forms.
    FORM = CREATE | CHANGE
    FILE = auto()
    LOAD = auto()
    API = auto()
    SEARCH = auto()
    FILTER = auto()
    SORT = auto()
    TABS = auto()


NOWHERE: Final = Use(0)
LIST: Final = Use.LIST
PICK: Final = Use.PICK
PAGE: Final = Use.PAGE
CREATE: Final = Use.CREATE
CHANGE: Final = Use.CHANGE
FORM: Final = Use.FORM
FILE: Final = Use.FILE
LOAD: Final = Use.LOAD
API: Final = Use.API
SEARCH: Final = Use.SEARCH
FILTER: Final = Use.FILTER
SORT: Final = Use.SORT
TABS: Final = Use.TABS

#: A field marked for any of the key's roads may be read on the asking road: a
#: column a person added is on the list, and the record page also holds what the
#: list and the forms show.
ON_ROAD: Final[Mapping[Use, Use]] = {
    Use.LIST: Use.LIST | Use.PICK,
    Use.PICK: Use.PICK,
    Use.PAGE: Use.PAGE | Use.LIST | Use.FORM,
    Use.FILTER: Use.FILTER | Use.TABS,
}

#: What an example of each type is.
_EXAMPLES: Final[Mapping[ColumnType, tuple[type, ...]]] = {
    ColumnType.TEXT: (str,),
    ColumnType.INTEGER: (int,),
    ColumnType.DECIMAL: (Decimal, int),
    ColumnType.MONEY: (Decimal, int),
    ColumnType.DATETIME: (datetime,),
    ColumnType.DATE: (date,),
    ColumnType.BOOLEAN: (bool,),
    ColumnType.CHOICE: (str,),
}
#: The words of a yes/no field that names none of its own.
_YES_NO: Final = (
    ("true", LocalizedText("datasets.yes", "Yes")),
    ("false", LocalizedText("datasets.no", "No")),
)
#: A file kind has no dot; a dataset code always has one.
_KIND: Final = re.compile(r"[a-z][a-z0-9_]*")


#: A field that holds a message or a note, whatever its length.
_WRITTEN: Final = re.compile(
    r"(^|_)(body|text|message|messages|note|notes|comment|comments|remark|remarks"
    r"|reply)($|_)"
)


@dataclass(frozen=True, slots=True)
class SourceColumn:
    name: str
    type: ColumnType = ColumnType.TEXT
    label: str = ""
    #: Only a holder of this permission sees the column at all.
    permission: str | None = None
    #: The message id under which ``label`` is translated.
    label_id: str = ""
    #: A made-up value, for previews. Never a real record's.
    example: object = None
    #: Personal or sensitive: never chosen by default in a layout, an API or a
    #: connection; a person picks it on purpose. Not a right: ``permission``
    #: stays what it is. A name that looks sensitive must say yes or no.
    private: bool | None = None
    #: The values of a ``CHOICE`` field and their words, as ``FilterSpec.options``;
    #: a ``BOOLEAN`` field may name words for ``"true"`` and ``"false"``.
    choices: tuple[tuple[str, LocalizedText], ...] = ()
    #: The roads this field appears on; ``None``: the data object is not marked.
    uses: Use | None = None
    #: The code of the data object whose record's key this field holds.
    record: str | None = None
    #: This data is a related list, under these words, on the page of ``record``.
    panel: str | None = None
    #: A number's smallest and largest value, stricter than the database only.
    least: Decimal | int | None = None
    most: Decimal | int | None = None
    #: The right to change this field, when it differs from the form's.
    change_permission: str | None = None
    #: Searched by its whole value only, never ordered by: what is shown covered
    #: (a bank account or identity number) could be guessed a character at a time.
    whole: bool = False
    #: Whether this is the record's state. ``None``: not said.
    state: bool | None = None
    #: The values a new record may start with, for a state field.
    starts: tuple[str, ...] = ()
    #: The audiences besides staff that are given this field. Empty: staff only.
    to: frozenset[str] = frozenset()
    #: Words anybody may have written: a text of several lines, a message or a
    #: note. The kernel says it from the column and the name; no module does.
    free_text: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        if self.type is ColumnType.TEXT and _WRITTEN.search(self.name):
            object.__setattr__(self, "free_text", True)
        object.__setattr__(self, "to", frozenset(self.to))
        if stray := self.to - OTHERS - {OWN}:
            raise ValueError(f"{self.name}: given to unknown {sorted(stray)}")
        self._check_words()
        if self.private is None:
            if looks_sensitive(self.name):
                raise ValueError(
                    f"{self.name}: a name that looks sensitive says private or not"
                )
            object.__setattr__(self, "private", False)
        object.__setattr__(self, "choices", tuple(self.choices))
        values = [value for value, _ in self.choices]
        if self.type == ColumnType.CHOICE:
            if not values or len(set(values)) != len(values) or not all(values):
                raise ValueError(f"{self.name}: a choice field lists distinct values")
        elif self.type == ColumnType.BOOLEAN:
            if values and sorted(values) != ["false", "true"]:
                raise ValueError(f"{self.name}: yes/no words are for true and false")
        elif values:
            raise ValueError(f"{self.name}: only choice and yes/no fields have words")
        object.__setattr__(self, "starts", tuple(self.starts))
        if self.starts and (
            self.state is not True
            or (self.type == ColumnType.CHOICE and not set(self.starts) <= set(values))
        ):
            raise ValueError(
                f"{self.name}: start values are those of a state field's own values"
            )
        if self.example is None:
            return
        if type(self.example) not in _EXAMPLES[self.type] or (
            self.type == ColumnType.CHOICE and self.example not in values
        ):
            raise ValueError(f"{self.name}: the example is not a {self.type} value")

    def _check_words(self) -> None:
        if self.record is not None and not _CODE.fullmatch(self.record):
            raise ValueError(f"{self.name}: record names a data object's code")
        if self.panel is not None and (not self.panel or self.record is None):
            raise ValueError(f"{self.name}: a panel has words and names its record")
        if self.change_permission == "":
            raise ValueError(f"{self.name}: a right to change is a permission")
        limits = [n for n in (self.least, self.most) if n is not None]
        numbers = (ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY)
        if limits and self.type not in numbers:
            raise ValueError(f"{self.name}: only a number has a least or a most")
        if len(limits) == 2 and limits[0] > limits[1]:
            raise ValueError(f"{self.name}: the least is above the most")


#: Names that begin like this are for the fields people make; no declaration
#: in code takes one.
RESERVED_PREFIX: Final = "own_"


def refuse_reserved_names(where: str, names: Iterable[str]) -> None:
    taken = sorted({name for name in names if name.startswith(RESERVED_PREFIX)})
    if taken:
        raise ValueError(
            f"{where}: names beginning {RESERVED_PREFIX!r} are reserved for the "
            f"fields people make: {taken}"
        )


def number_of(value: str) -> Decimal:
    """``value`` as a number a database takes; ``ValueError`` when it is not one."""
    number = Decimal(value) if len(value) <= 100 else Decimal("nan")
    if not number.is_finite() or abs(number.adjusted()) > 100:
        raise ValueError("not a number of a sensible size")
    return number


def integer_of(value: str) -> int:
    """``value`` as a whole number of at most 64 bits."""
    number = int(value) if len(value) <= 20 else 2**63
    if not -(2**63) <= number < 2**63:
        raise ValueError("not a number of a sensible size")
    return number


def value_refusal(column: SourceColumn, value: object) -> str:
    """Why ``value`` is not one of ``column``; empty when it is, or is missing.
    A choice that is no longer listed is still text: old records keep theirs."""
    if value is None:
        return ""
    kind = column.type
    if kind in (ColumnType.TEXT, ColumnType.CHOICE):
        fits = isinstance(value, str)
    elif kind == ColumnType.BOOLEAN:
        fits = isinstance(value, bool)
    elif kind == ColumnType.INTEGER:
        fits = isinstance(value, int) and not isinstance(value, bool)
    elif kind in (ColumnType.DECIMAL, ColumnType.MONEY):
        fits = (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, Decimal) and value.is_finite()
        )
    elif kind == ColumnType.DATE:
        fits = isinstance(value, date) and not isinstance(value, datetime)
    else:
        fits = isinstance(value, datetime) and value.utcoffset() is not None
    if fits:
        return ""
    zoned = " with its time zone" if kind == ColumnType.DATETIME else ""
    return f"not a {kind} value{zoned}"


def shown_word(column: SourceColumn, value: object) -> object:
    """What a person reads for ``value``: the field's word for a choice or a
    yes/no, else the value. A value the field does not list stays as it is."""
    if column.type == ColumnType.BOOLEAN and isinstance(value, bool):
        words = column.choices or _YES_NO
        return dict(words)["true" if value else "false"].default
    if column.type == ColumnType.CHOICE and isinstance(value, str):
        word = dict(column.choices).get(value)
        return value if word is None else word.default
    return value


@dataclass(frozen=True, slots=True)
class SourceFilter:
    name: str
    type: ColumnType = ColumnType.TEXT
    #: Only a holder may filter by it. A filter named like a column with a
    #: permission needs that one too.
    permission: str | None = None
    #: Its value may be kept in the audit line though no field has its name.
    recorded: bool = False
    #: The only values it takes, when they are a fixed list. A field may still
    #: show a value that is not listed; only filtering by it is refused.
    values: tuple[str, ...] = ()
    #: The declared fields the filter reads, besides the one of its own name.
    #: A hand-written reader states it; empty says it reads no other.
    reads: tuple[str, ...] = field(kw_only=True)
    #: It reads something private that may not be a field: never recorded.
    private: bool = False
    #: Its value is words a person typed to search for. The audit line says that
    #: a search was used and never keeps the words, whatever else is declared.
    free_text: bool = field(default=False, kw_only=True)
    #: Further rights it needs: those of what it reads that no field shows.
    rights: tuple[str, ...] = field(default=(), kw_only=True)
    #: ``uuid`` or ``integer``: the value is record ids separated by commas, at
    #: most ``MOST_IDS``, or ``NONE_VALUE`` alone. A filter through a
    #: relationship (``dataset_query.related``).
    id_set: str = field(default="", kw_only=True)
    #: The data object whose records those ids name: a list takes the choices a
    #: person picks from it, with their own rights.
    record: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", tuple(self.values))
        object.__setattr__(self, "reads", tuple(self.reads))
        object.__setattr__(self, "rights", tuple(self.rights))
        if len(set(self.values)) != len(self.values) or not all(self.values):
            raise ValueError(f"{self.name}: a filter lists distinct values")


#: The most ids one filter value holds.
MOST_IDS: Final = 500
#: The filter value that asks for the records related to none.
NONE_VALUE: Final = "none"


#: What a customer's own account answers all of, and what staff may give a
#: person of a company one by one.
NEEDS: Final = frozenset({"money", "services", "requests", "pay"})


@dataclass(frozen=True, slots=True)
class ShownTo:
    """That ``audience`` sees these records, holding ``read``, and only their own:
    those whose ``account`` column holds one of their accounts, or else those
    whose parent they see. ``only`` narrows it further to the rows they may see
    at all (a message and not an internal note); staff are not narrowed."""

    audience: str
    read: str
    account: Any = None
    #: They may take what they see out in a file.
    files: bool = False
    #: Conditions on the records, all of which hold for this audience.
    only: tuple[Any, ...] = ()
    #: In place of ``account``: from the viewer's accounts and person, the
    #: condition that another row says a record is theirs (``doctype.named_by``).
    named: Callable[[Any, UUID], Any] | None = None
    #: Nobody's records in particular: every name is chosen from, and only names
    #: are given. See ``doctype.NAME_LISTS``.
    names: bool = False
    #: The need a person of a company must have been given to see these records
    #: (``accounts_of``); ``None``: a person's own accounts only.
    need: str | None = None

    def __post_init__(self) -> None:
        if self.need is not None and (
            self.audience != CUSTOMER or self.need not in NEEDS
        ):
            raise ValueError(f"no such need of a {self.audience}: {self.need!r}")
        if self.audience not in OTHERS | {OWN} or not self.read:
            raise ValueError(f"shown to one of {sorted(OTHERS)}, under a right")


_accounts: dict[str, Callable[..., Any]] = {}


#: Audiences whose accounts depend on the company's day.
_dated: set[str] = set()


def dated_accounts(audience: str) -> bool:
    return audience in _dated


def install_accounts(
    accounts: Mapping[str, Callable[..., Any]], *, dated: Collection[str] = ()
) -> None:
    """Said once at start by the app: for each audience besides staff, the ids of
    the accounts a signed-in person may act for, as a selection in the database.
    Never from an address or a form."""
    if unknown := set(accounts) - OTHERS:
        raise ValueError(f"accounts are said for {sorted(OTHERS)}: {sorted(unknown)}")
    _accounts.clear()
    _accounts.update(accounts)
    _dated.clear()
    _dated.update(dated)


def accounts_of(
    audience: str, person_id: UUID, need: str | None, day: date | None = None
) -> Any:
    """The person's accounts for ``need``, or ``None`` where the app says none.

    ``need=None`` is the person's own accounts only. A need adds the accounts of
    others this person was given that need on; only customers are given any, and
    their source then takes ``(person_id, need)``. There is no default: every
    road says which it means."""
    if need is not None and (audience != CUSTOMER or need not in NEEDS):
        raise ValueError(f"no such need of a {audience}: {need!r}")
    source = _accounts.get(audience)
    if source is None:
        return None
    if audience in _dated:  # nobody to say the day: nothing is theirs
        # such a source takes no need: asked with one, nothing is theirs
        return None if day is None or need is not None else source(person_id, day)
    return source(person_id) if need is None else source(person_id, need)


@dataclass(frozen=True, slots=True)
class Viewer:
    """Who is asking: the person (their party id), whether they hold a permission,
    and as what they ask. ``audience`` is said by every caller and has no default.
    Anyone but ``STAFF`` is answered only by data shown to them (``ShownTo``)."""

    person_id: UUID
    holds: Callable[[str], bool]
    audience: str
    #: Empty: they are reading, and each record says its own need. Before
    #: something is done it is asked again with what doing it needs: a need, or
    #: ``None`` for the person's own accounts only.
    doing: str | None = ""
    #: A data object with the organisation's own fields, for who reports on it.
    shape: Callable[[Any], Any] | None = field(default=None, compare=False)
    #: The session of who is asking, for a question that must be looked up
    #: (``asked_by(reads=True)``). ``None`` where a viewer is made without one.
    db: Any = field(default=None, compare=False)
    #: The application's own check: nothing it reads is shown to anybody, so it
    #: is not written down as this person's read (`private_reads`).
    system: bool = False


@dataclass(frozen=True, slots=True)
class DatasetQuery:
    viewer: Viewer
    columns: tuple[str, ...]
    filters: Mapping[str, str]
    after: str | None
    limit: int
    #: First and last day wanted, both included; ``None`` is every record.
    period_start: date | None = None
    period_end: date | None = None
    #: Only these records (values of ``Dataset.key``); empty is every record.
    #: The reader still returns only what the viewer may see.
    ids: tuple[str, ...] = ()
    #: The zone whose days the period counts. Each end stands on its own.
    zone: tzinfo = UTC
    #: The one "now" of this question: its count and every page use it.
    moment: datetime = field(default_factory=lambda: datetime.now(UTC), compare=False)
    #: The road asking. A marked data object answers no question without one.
    road: Use | None = None
    #: Asked only of a dataset with ``lines_of``: the reader gives the lines of
    #: exactly these owners. Empty is every record.
    owners: tuple[str, ...] = ()
    #: Only the records that may be newly chosen (``offered=`` of the data), and
    #: the ``kept`` ones: a choice made earlier stays and is shown.
    offered: bool = False
    kept: tuple[str, ...] = ()
    #: A choice for the box of a record: the module of that record, ``""`` where
    #: it isn't known. ``None``: reading, no choice (``data(elsewhere=)``); with
    #: ``offered`` it counts as ``""``.
    chooses_for: str | None = None
    #: Only the records whose title holds these words: how a choice is searched.
    titled: str = ""
    #: The list under one record, for who isn't staff: the records whose own
    #: declared parent is this id. The reader takes the column from the
    #: declaration; it is no field, filter or order of the question.
    under: str = ""


@dataclass(frozen=True, slots=True)
class DatasetPage:
    """``next`` is the cursor of the following page, ``None`` on the last."""

    rows: Sequence[Mapping[str, object]]
    next: str | None = None


@runtime_checkable
class DatasetReader(Protocol):
    """Read-only, and limited to what ``query.viewer`` may see."""

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int: ...

    def page(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> DatasetPage: ...


@runtime_checkable
class GuardedReader(Protocol):
    """A reader that says who may read its data, as ``query_dataset``'s does."""

    def may_read(self, viewer: Viewer) -> bool: ...


@runtime_checkable
class FiguringReader(Protocol):
    """A reader that counts and totals what a question leaves."""

    def figure(
        self,
        db: Session,
        scope: TenantScope,
        query: DatasetQuery,
        filters: Mapping[str, str],
        total: str,
    ) -> list[tuple[str, Any]]: ...


@runtime_checkable
class FilteringReader(Protocol):
    """A reader that gives the statement of the rows a question sees."""

    def filtered_query(
        self, scope: TenantScope, query: DatasetQuery
    ) -> Select[Any]: ...


class ListedRows:
    """A ``DatasetReader`` over rows a function works out, for a report no one
    table holds. ``rows(db, scope, query)`` answers every row the viewer may
    see, each with its ``id``, the period already applied and the number
    bounded by it."""

    def __init__(self, rows: Callable[..., Sequence[Mapping[str, Any]]]) -> None:
        self._rows = rows

    def _sorted(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[Mapping[str, Any]]:
        if query.filters:  # the function would answer as if nothing was asked
            raise BadRequestError("This data takes no filter.")
        found = self._rows(db, scope, query)
        if query.ids:
            found = [row for row in found if str(row["id"]) in query.ids]
        return sorted(found, key=lambda row: str(row["id"]))

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._sorted(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        rows = self._sorted(db, scope, query)
        if query.after is not None:
            rows = [row for row in rows if str(row["id"]) > query.after]
        taken = rows[: query.limit]
        return DatasetPage(
            [{key: row[key] for key in query.columns} for row in taken],
            str(taken[-1]["id"]) if len(rows) > len(taken) else None,
        )


@dataclass(frozen=True, slots=True)
class RelatedColumns:
    """Columns of one related record: "an invoice's customer has a name".

    ``via`` is this dataset's column holding the related record's key in
    ``dataset`` (a code, never an import). The related dataset's own reader and
    permissions decide what is seen; an unseen record leaves the cells empty.
    The columns are named ``<name>.<column>``.
    """

    name: str
    label: str
    dataset: str
    via: str
    columns: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LinesOf:
    """This dataset's records are lines of another's: an invoice's lines.

    ``field`` holds the owner's key. ``dataset`` is a code, never an import."""

    dataset: str
    field: str


@dataclass(frozen=True, slots=True)
class Dataset:
    code: str
    label: str
    columns: tuple[SourceColumn, ...]
    permission: str
    reader: DatasetReader
    filters: tuple[SourceFilter, ...] = ()
    #: The reader honours ``period_start`` and ``period_end``.
    dated: bool = False
    #: Money column name to the column that names its currency.
    currencies: Mapping[str, str] = field(default_factory=dict)
    #: The permission whose holder sees every record of this dataset. Without
    #: one, periods of this dataset cannot be closed.
    sees_all: str | None = None
    #: The column that identifies a record. Needed to export chosen records and
    #: to be another dataset's related record.
    key: str | None = None
    related: tuple[RelatedColumns, ...] = ()
    #: The right to take these records out in a file, needed with ``permission``.
    #: Without one ``export_dataset`` refuses the data.
    export_permission: str | None = None
    #: The columns the reader sorts by, always, first to last.
    order: tuple[str, ...] = ()
    #: The message id under which ``label`` is translated.
    label_id: str = ""
    #: The records are lines of another dataset's; the reader takes ``owners``.
    lines_of: LinesOf | None = None
    #: The fields that name a record in a lookup, one name or several; else the
    #: first of ``order``.
    title: str | tuple[str, ...] = ()
    #: A column the module answers that names a record to a person, in place of
    #: the title fields; those stay for order and search.
    shown_as: str = ""
    #: The table the records are in, and the tables a count or a filter by
    #: relationship reads besides: what the start compares (see
    #: ``refuse_reach_past_person_limits``).
    table: str = ""
    reaches: tuple[str, ...] = ()
    #: The audiences besides staff these records are shown to. Empty: staff only.
    shown_to: tuple[ShownTo, ...] = ()
    #: Records that never go outward: no report, AI list or other record's
    #: page reads it (:mod:`dotmac_kernel.never_out`).
    never_out: bool = False
    #: No amount is in these records, so a file of them needn't wait for the
    #: books (a duty's file waits while the accounting month is open). Said by
    #: the owner; unsaid means there may be money.
    holds_no_money: bool = False

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code) or len(self.code) > 120:
            raise ValueError("a dataset code is lowercase 'module.name'")
        names = [column.name for column in self.columns]
        if not names or len(set(names)) != len(names) or len(names) > 200:
            raise ValueError(f"{self.code}: 1 to 200 distinct columns are needed")
        secret = [name for name in names if looks_secret(name)]
        if secret:
            raise ValueError(f"{self.code}: a secret is not a field: {secret}")
        filters = [item.name for item in self.filters]
        if len(set(filters)) != len(filters):
            raise ValueError(f"{self.code}: a filter is declared twice")
        if not self.permission:
            raise ValueError(f"{self.code}: a dataset names the permission it needs")
        if self.key is not None and self.key not in names:
            raise ValueError(f"{self.code}: the key is one of the columns")
        if self.export_permission is not None and (
            self.key is None or self.order[-1:] != (self.key,)
        ):
            raise ValueError(
                f"{self.code}: data that can be exported names its key, and an "
                "order that ends with it"
            )
        unmarked = [c.name for c in self.columns if c.uses is None]
        if len(unmarked) < len(self.columns):
            if missing := [name for name in unmarked if name != self.key]:
                raise ValueError(
                    f"{self.code}: every field says its uses, or none does: {missing}"
                )
            if not getattr(self.reader, "enforces_uses", False):
                raise ValueError(
                    f"{self.code}: a reader of marked fields enforces their uses"
                )
        title = (self.title,) if isinstance(self.title, str) else tuple(self.title)
        if set(title) - set(names) or len(set(title)) != len(title):
            raise ValueError(f"{self.code}: the title names fields, each once")
        object.__setattr__(self, "title", title)
        if self.shown_as and self.shown_as not in names:
            raise ValueError(f"{self.code}: what names a record is a column")
        shown = [item.audience for item in self.shown_to]
        if len(set(shown)) != len(shown):
            raise ValueError(f"{self.code}: each audience is shown once")
        if shown and not getattr(self.reader, "enforces_audiences", False):
            raise ValueError(
                f"{self.code}: a reader of data shown to others limits them"
            )
        for column in self.columns:
            if stray := set(column.to) - set(shown):
                raise ValueError(
                    f"{self.code}: {column.name!r} is given to {sorted(stray)}, "
                    "whom the data is not shown to"
                )
        by_name = {column.name: column for column in self.columns}
        typed = []
        for item in self.filters:
            column = by_name.get(item.name)
            if column is not None and item.type != column.type:
                if item.type != ColumnType.TEXT:
                    raise ValueError(
                        f"{self.code}: filter {item.name!r} has another type than "
                        "its field"
                    )
                item = replace(item, type=column.type)
            elif column is None and item.type == ColumnType.CHOICE:
                raise ValueError(f"{self.code}: a choice filter is named like a field")
            typed.append(item)
        object.__setattr__(self, "filters", tuple(typed))
        if len(set(self.order)) != len(self.order) or not set(self.order) <= set(names):
            raise ValueError(f"{self.code}: order are distinct columns")
        if self.lines_of is not None and (
            self.lines_of.field not in names
            or self.key is None
            or self.order[:1] != (self.lines_of.field,)
            or self.order[-1:] != (self.key,)
        ):
            raise ValueError(
                f"{self.code}: lines name their owner's field, a key, and an order "
                "that starts with that field and ends with the key"
            )
        for item in self.filters:
            if not set(item.reads) <= set(names):
                raise ValueError(f"{self.code}: {item.name} reads no such field")
        prefixes = [item.name for item in self.related]
        if len(set(prefixes)) != len(prefixes) or any("." in name for name in names):
            raise ValueError(f"{self.code}: related names and columns must be plain")
        for join in self.related:
            if join.via not in names or not join.columns:
                raise ValueError(f"{self.code}: {join.name} names its link and columns")
        for money, currency in self.currencies.items():
            if money not in names or currency not in names:
                raise ValueError(f"{self.code}: a currency names two columns")
        if self.holds_no_money and (
            self.currencies or any(c.type == ColumnType.MONEY for c in self.columns)
        ):
            raise ValueError(f"{self.code}: it says it holds no money, and it does")

    def filter_rights(self, name: str) -> tuple[str, ...]:
        """Every right a person needs to use a filter, or to see what was asked
        of it: its own, those it states, that of the field of its name and that
        of every field it reads."""
        item = next((item for item in self.filters if item.name == name), None)
        columns = {column.name: column for column in self.columns}
        wanted = [item.permission, *item.rights] if item else []
        if item and item.record and (named := installed_record(item.record)):
            # whoever filters by records reads them
            wanted.append(named.permission)
        if not (
            item and item.free_text and getattr(self.reader, "leaves_fields_out", False)
        ):
            for read in (name, *(item.reads if item else ())):
                if read in columns:
                    wanted.append(columns[read].permission)
        return tuple(dict.fromkeys(right for right in wanted if right))

    @property
    def marked(self) -> bool:
        """Whether the fields say which roads they are on."""
        return any(column.uses is not None for column in self.columns)

    def allows(self, name: str, road: Use) -> bool:
        """Whether the field ``name`` may appear on ``road``: always in a data
        object that is not marked, else only when the field is marked for it.
        Whoever chooses the columns of a file, a page or an API asks this."""
        if not self.marked:
            return True
        column = next((c for c in self.columns if c.name == name), None)
        if column is None or column.uses is None:
            return False
        return bool(column.uses & ON_ROAD.get(road, road))

    @property
    def named_by(self) -> tuple[str, ...]:
        """The fields that name a record."""
        if self.shown_as:
            return (self.shown_as,)
        title = self.title
        return ((title,) if isinstance(title, str) else title) or self.order[:1]

    def name_of(self, row: Mapping[str, object]) -> str:
        """The words that name the record of ``row``: its title fields."""
        said = (row.get(name) for name in self.named_by)
        return " - ".join(str(value) for value in said if value not in (None, ""))

    def private_field(self, name: str) -> bool:
        """Whether the field ``name`` is private. The record's key says nothing,
        so it never counts here. A declared list refuses a private field as a
        sort, filter, search or tab: what may not be read in passing may not be
        guessed by asking."""
        if name == self.key:
            return False
        return any(c.name == name and c.private for c in self.columns)

    def private_filter(self, name: str) -> bool:
        """Whether a filter reads anything private."""
        item = next((item for item in self.filters if item.name == name), None)
        read = (name, *(item.reads if item else ()))
        return bool(item and item.private) or any(map(self.private_field, read))

    def closed_field(self, name: str) -> bool:
        """A private field without a right of its own: nobody asks by it."""
        return self.private_field(name) and any(
            c.name == name and c.permission in (None, self.permission)
            for c in self.columns
        )

    def closed_filter(self, name: str) -> bool:
        """Whether a filter reads a private field nobody may ask by."""
        if not self.private_filter(name):
            return False
        item = next((item for item in self.filters if item.name == name), None)
        read = (name, *(item.reads if item else ()))
        private = [field for field in read if self.private_field(field)]
        return not private or any(map(self.closed_field, private))

    def filter_recorded(self, name: str) -> bool:
        """Whether a filter's value may be kept (audit line, stored layout). Never
        for a search, nor when a field it reads is private; else when the filter
        is named like a field, or says its value is harmless."""
        item = next((item for item in self.filters if item.name == name), None)
        columns = {column.name: column for column in self.columns}
        own = columns.get(name)
        read = [columns[field] for field in item.reads] if item else []
        if own is not None:
            read.append(own)
        if item and (item.free_text or item.private):
            return False
        if any(column.private for column in read):
            return False
        return own is not None or bool(item and item.recorded)

    def filter_audited(self, name: str) -> bool:
        """Whether the audit line, which is kept for good, may hold the value.
        Never words a person typed: text without a fixed list of values keeps
        its name only, unless the filter says its value is harmless."""
        if not self.filter_recorded(name):
            return False
        item = next(item for item in self.filters if item.name == name)
        own = next((c for c in self.columns if c.name == name), None)
        return bool(
            item.recorded
            or item.values
            or item.id_set
            or item.type != ColumnType.TEXT
            or (own is not None and own.choices)
        )

    def filter_refusal(self, name: str, value: str) -> str:
        """Why ``value`` cannot filter by the declared filter ``name``."""
        declared = next(item for item in self.filters if item.name == name)
        if declared.id_set:
            return id_set_refusal(name, declared.id_set, value)
        if (
            not isinstance(value, str)
            or not value
            or len(value) > 500
            or "\x00" in value
        ):
            return f"filter {name!r} needs a short text value"
        if declared.values:
            if value in declared.values:
                return ""
            return f"filter {name!r} is not one of its values"
        kind = declared.type
        column = next((c for c in self.columns if c.name == name), None)
        try:
            if kind == ColumnType.INTEGER:
                integer_of(value)
            elif kind in (ColumnType.DECIMAL, ColumnType.MONEY):
                number_of(value)
            elif kind == ColumnType.DATETIME:
                if not _day_range(value):
                    datetime.fromisoformat(value)
            elif kind == ColumnType.DATE:
                if not _day_range(value):
                    date.fromisoformat(value)
            elif kind == ColumnType.BOOLEAN:
                if value not in ("true", "false"):
                    raise ValueError
            elif kind == ColumnType.CHOICE:
                if column is None or value not in dict(column.choices):
                    raise ValueError
        except (ValueError, ArithmeticError):
            return f"filter {name!r} is not a {kind} value"
        return ""


def _day_range(value: str) -> bool:
    """``2026-01-01..2026-01-31``, either end may be left out."""
    low, ranged, high = value.partition("..")
    if not ranged or not (low or high):
        return False
    for part in (low, high):
        if part:
            date.fromisoformat(part)
    return True


def id_set_refusal(name: str, kind: str, value: object) -> str:
    if value == NONE_VALUE:
        return ""
    refusal = f"filter {name!r} needs at most {MOST_IDS} record ids, or none"
    if not isinstance(value, str) or not value or len(value) > MOST_IDS * 40:
        return refusal
    parts = value.split(",")
    if len(parts) > MOST_IDS:
        return refusal
    read = UUID if kind == "uuid" else integer_of
    try:
        for part in parts:
            read(part)
    except (ValueError, ArithmeticError):
        return refusal
    return ""


@dataclass(frozen=True, slots=True)
class FileKind:
    """A file an outside party takes, such as bank payments: its fields, apart
    from any data object. Layouts are made for it; a ``FileFeed`` says which
    of an object's fields give each of its fields."""

    code: str
    #: Each with a made-up ``example``. They carry no right: a file's rights are
    #: those of the fields that feed them.
    fields: tuple[SourceColumn, ...]
    #: Fields carried exactly: an account number, an amount, a bank code. A
    #: layout holds each once, alone in its column, and it is read back.
    exact: tuple[str, ...] = ()
    #: Amount field to the field that names its currency.
    currencies: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _KIND.fullmatch(self.code) or len(self.code) > 120:
            raise ValueError("a file kind is a lowercase word without a dot")
        names = [column.name for column in self.fields]
        if not names or len(set(names)) != len(names):
            raise ValueError(f"{self.code}: a file kind has distinct fields")
        if any(looks_secret(name) for name in names):
            raise ValueError(f"{self.code}: a secret is not a field")
        for column in self.fields:
            if column.example is None or column.permission is not None:
                raise ValueError(
                    f"{self.code}: {column.name} has an example and no right"
                )
        if len(set(self.exact)) != len(self.exact) or not set(self.exact) <= set(names):
            raise ValueError(f"{self.code}: exact fields are fields of the kind")
        for money, currency in self.currencies.items():
            if money not in names or currency not in names:
                raise ValueError(f"{self.code}: a currency names two fields")


@dataclass(frozen=True, slots=True)
class FileFeed:
    """One data object feeding one file kind. It stands beside the object, so a
    new kind changes no object.

    Any manifest may declare one. The start only checks that the kind, the
    object and the fields exist and fit; a feed gives no right, since a file's
    rights are those of the object's own fields."""

    kind: str
    dataset: str
    #: Field of the kind to the object's own field.
    fields: Mapping[str, str]

    def refusal(self, kind: FileKind, dataset: Dataset) -> str:
        """Why ``dataset`` cannot feed ``kind`` this way; empty when it can."""
        theirs = {column.name: column for column in dataset.columns}
        wanted = {column.name: column for column in kind.fields}
        for name, own in self.fields.items():
            if name not in wanted:
                return f"{name!r} is not a field of the kind"
            if own not in theirs:
                return f"{own!r} is not a field of the data"
            if theirs[own].type != wanted[name].type:
                return f"{own!r} is of another type than {name!r}"
        missing = sorted(set(wanted) - set(self.fields))
        if missing:
            return f"nothing feeds {missing}"
        for money, currency in kind.currencies.items():
            if dataset.currencies.get(self.fields[money]) != self.fields[currency]:
                return f"{self.fields[currency]!r} is not the currency of that amount"
        exact = [self.fields[name] for name in kind.exact]
        if len(set(exact)) != len(exact):
            return "two exact fields are fed by one field"
        return ""


def installed_record(code: str) -> Dataset | None:
    """The installed data ``code``, whose records a filter or a field names."""
    from dotmac_kernel import contributions

    try:
        installed = contributions.installed_datasets()
    except contributions.ContributionError:
        return None
    return named_data(code, installed)


def named_data(code: str, installed: Sequence[Dataset]) -> Dataset | None:
    """The data ``code`` names. A link to another module's kind declared before
    that module was imported says ``module.kind``; it finds that kind's data."""
    found = next((data for data in installed if data.code == code), None)
    if found is not None:
        return found
    from dotmac_kernel.doctype import kind_named
    from dotmac_kernel.doctype_resource import _data_code

    module, _, name = code.partition(".")
    kind = kind_named(name)
    if kind is None:
        return None
    meant = _data_code(kind[0])
    if meant.partition(".")[0] != module:  # another module's kind of that name
        return None
    return next((data for data in installed if data.code == meant), None)


def reached_data(data: Dataset) -> tuple[Dataset, ...]:
    """``data``, its related records and the data its ``record=`` words name:
    every data object a list or a file of it reads."""
    codes = dict.fromkeys(
        (
            *(link.dataset for link in data.related),
            *(column.record for column in data.columns if column.record),
            *(item.record for item in data.filters if item.record),
        )
    )
    found = (installed_record(code) for code in codes)
    return (data, *(other for other in found if other is not None))


def asked_rights(data: Dataset) -> frozenset[str]:
    """Every right a list or a file of ``data`` may ask about. Whoever builds the
    context of one answers all of these: a right left out reads as not held, so
    a person who sees all gets their own records only, with nothing to say it."""
    wanted: list[str | None] = []
    for item in reached_data(data):
        wanted += [item.permission, item.export_permission, item.sees_all]
        wanted += [column.permission for column in item.columns]
        for chosen in item.filters:
            wanted += item.filter_rights(chosen.name)
    return frozenset(right for right in wanted if right)


def _check_names(data: Dataset) -> None:
    """The fields that name a record are shown to whoever picks it."""
    for column in data.columns:
        if column.name not in data.named_by:
            continue
        if column.private:
            raise ValueError(
                f"{data.code}: {column.name!r} is private, so it cannot name a choice"
            )
        if not data.allows(column.name, Use.LIST):
            raise ValueError(
                f"{data.code}: {column.name!r} names a choice and is not marked "
                "for lists"
            )


def refuse_reach_past_person_limits(datasets: Iterable[Dataset]) -> None:
    """Refuse at the start what would show a person records outside their view.

    Data is limited by person when it has ``sees_all``. A related count, or a
    filter by relationship, reads its table without that limit, so it may not
    read the table of limited data. A panel of data everyone sees all of may not
    stand on the page of limited data. A table no data object is declared over
    says nothing about its limit and is not caught here.
    """
    from dotmac_kernel.doctype import seen_through_named

    declared = {data.code: data for data in datasets}
    for data in declared.values():
        if seen_through_named(data.table) and not getattr(
            data.reader, "enforces_through", False
        ):
            raise ValueError(
                f"{data.code}: its records are seen through others, so it is "
                "declared with query_dataset"
            )
    limited = {
        data.table: data.code
        for data in declared.values()
        if data.table and data.sees_all is not None
    }
    named = {
        *(item.record for data in declared.values() for item in data.filters),
        *(column.record for data in declared.values() for column in data.columns),
    }
    for code, data in declared.items():
        if code in named:
            _check_names(data)
        if data.holds_no_money:
            for join in data.related:
                other = declared.get(join.dataset)
                if other is None or not other.holds_no_money:
                    raise ValueError(
                        f"{code}: it says it holds no money, but its related "
                        f"{join.dataset!r} doesn't"
                    )
    for data in declared.values():
        for item in data.filters:
            if item.record is not None and item.record not in declared:
                raise ValueError(
                    f"{data.code}: filter {item.name!r} takes its choices from "
                    f"{item.record!r}, which is no data"
                )
        if hit := sorted(set(data.reaches) & set(limited)):
            raise ValueError(
                f"{data.code}: counts or filters over {[limited[t] for t in hit]}, "
                "whose records are limited by person"
            )
        for column in data.columns:
            if column.panel is None:
                continue
            parent = declared.get(column.record or "")
            if parent is None:
                raise ValueError(
                    f"{data.code}: the panel's record {column.record!r} is no data"
                )
            if (
                data.sees_all is None
                and not seen_through_named(data.table)
                and (parent.sees_all is not None or seen_through_named(parent.table))
            ):
                raise ValueError(
                    f"{data.code}: everyone sees all of it, so it cannot be a panel "
                    f"of {parent.code}, which is limited by person"
                )


__all__ = [
    "API",
    "CHANGE",
    "CREATE",
    "ColumnType",
    "FILE",
    "FILTER",
    "FORM",
    "LIST",
    "LOAD",
    "NOWHERE",
    "PAGE",
    "ON_ROAD",
    "PICK",
    "SEARCH",
    "SORT",
    "STAFF",
    "ShownTo",
    "accounts_of",
    "dated_accounts",
    "install_accounts",
    "TABS",
    "Use",
    "Dataset",
    "DatasetPage",
    "DatasetQuery",
    "DatasetReader",
    "FileFeed",
    "FileKind",
    "LinesOf",
    "MOST_IDS",
    "NONE_VALUE",
    "RelatedColumns",
    "SourceColumn",
    "SourceFilter",
    "Viewer",
    "id_set_refusal",
    "installed_record",
    "reached_data",
    "asked_rights",
    "integer_of",
    "number_of",
    "refuse_reach_past_person_limits",
    "shown_word",
    "value_refusal",
]

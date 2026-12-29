"""A record kind: a data object and what is not a field.

The data object (``query_dataset``, every field saying its ``uses``) is the only
place for a field's name, heading, privacy, choices and where it appears. The
kind adds the name of one record, its address, the commands that create and
change it, and its other actions. It unfolds into the declarations the shared
pages already draw: a list (``list_of``) and its actions.

A declaration that could not work as written does not start.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from typing import Any, Final, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select, types
from sqlalchemy.orm import ColumnProperty, InstrumentedAttribute

from dotmac_kernel import other_work
from dotmac_kernel.audit_columns import holds_secret, looks_secret
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.chosen import chosen_by_person
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetQuery,
    SourceColumn,
    Use,
    Viewer,
)
from dotmac_kernel.display import company_zone, moment_of, typed_moment
from dotmac_kernel.doctype import HELP, field_of
from dotmac_kernel.field_values import Formats, ValueRefused, read_value
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.list_of import (
    DeclaredList,
    _may_choose,
    _RecordChoices,
    dataset_for,
    list_of,
)
from dotmac_kernel.lists import (
    FIELD_ERROR_WORDS,
    REQUEST_MEMO,
    ActionField,
    ActionKind,
    ActionSpec,
    AppliesTo,
    FieldError,
    FieldErrors,
    Figure,
    FilterSpec,
    ListContext,
    ListSpecError,
    Rights,
    TabSpec,
    VersionSpec,
    derived_version,
    left_as_opened,
    list_slot,
    rights_of,
)
from dotmac_kernel.models import Role
from dotmac_kernel.money import MoneyError, currency
from dotmac_kernel.record_forms import (
    QuestionnaireChoices,
    names_a_questionnaire,
)
from dotmac_kernel.settings_resolver import SettingSpec, all_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText

_FORM_USES: Final = Use.CREATE | Use.CHANGE
#: Set by the server, never typed: who and when.
_STAMPS: Final = frozenset(
    f"{what}_{part}"
    for what in ("created", "updated")
    for part in ("at", "by", "by_id")
)
#: The values a declared type may sit on.
_STORED: Final[Mapping[ColumnType, type]] = {
    ColumnType.TEXT: str,
    ColumnType.INTEGER: int,
    ColumnType.DECIMAL: Decimal,
    ColumnType.MONEY: Decimal,
    ColumnType.DATE: date,
    ColumnType.DATETIME: datetime,
    ColumnType.BOOLEAN: bool,
}
#: Column types with no declared shape: nothing draws or reads them safely.
_UNSHAPED: Final = (
    types.JSON,
    types.ARRAY,
    types.LargeBinary,
    types.TypeDecorator,
    types.UserDefinedType,
    types.NullType,
)


@dataclass(frozen=True, slots=True)
class Form:
    """How a record is created or changed: who may, the owner's one command, and
    the questions asked that are not fields."""

    rights: Rights
    run: Callable[..., Any]
    ask: tuple[ActionField, ...] = ()
    #: The opening values of the questions, ``now(ctx, record_id)``.
    now: Callable[..., Mapping[str, str]] | None = None
    #: Every word the command may refuse with.
    refusals: tuple[LocalizedText, ...] = ()
    #: ``create`` only: the setting each named field or question opens with.
    start: Mapping[str, SettingSpec[Any]] | None = None
    #: ``create`` only: offered only while it says yes.
    when: Callable[[ListContext], bool] | None = None


def _questions(ask: Sequence[ActionField]) -> tuple[ActionField, ...]:
    return tuple(replace(item, always=True) for item in ask)


@dataclass(frozen=True, slots=True)
class Action:
    """Another action on one record, or on the list: ``action(...)``."""

    code: str
    label: LocalizedText
    rights: Rights
    run: Callable[..., Any]
    ask: tuple[ActionField, ...]
    now: Callable[..., Mapping[str, Any]] | None
    #: ``covers(ctx, record_id)``: what else the version of an opened form
    #: covers, such as rows the action changes. Never shown.
    covers: Callable[..., Mapping[str, str]] | None
    refusals: tuple[LocalizedText, ...]
    #: The rest of its ``ActionSpec``.
    spec: Mapping[str, Any]
    #: The commands of other modules it runs, as ``module.kind.action``.
    asks: tuple[str, ...] = ()
    #: ``shows(ctx, record_id)``: ``(label, value)`` drawn on the form.
    shows: Callable[..., Sequence[tuple[LocalizedText, str | None]]] | None = None
    #: ``False``: an action of the list that makes no record.
    opens: bool = True


def action(
    code: str,
    label: LocalizedText,
    rights: Rights,
    command: Callable[..., Any],
    *,
    ask: Sequence[ActionField] = (),
    now: Callable[..., Mapping[str, Any]] | None = None,
    covers: Callable[..., Mapping[str, str]] | None = None,
    refusals: Sequence[LocalizedText] = (),
    how: ActionKind | None = None,
    confirm: LocalizedText | None = None,
    applies_to: AppliesTo | None = None,
    drawn_for: AppliesTo | None = None,
    unavailable: LocalizedText | None = None,
    counted: LocalizedText | None = None,
    counts: Callable[..., Mapping[str, int]] | None = None,
    bulk: bool | Literal["each"] = False,
    books: bool = False,
    lock: Callable[..., None] | None = None,
    tone: str = "neutral",
    more: bool = False,
    submit: LocalizedText | None = None,
    asks: Sequence[str] = (),
    when: Callable[[ListContext], bool] | None = None,
    works_out: Callable[..., Any] | None = None,
    on: str = "record",
    shows_once: bool = False,
    first: Callable[..., None] | None = None,
    shows: Callable[..., Sequence[tuple[LocalizedText, str | None]]] | None = None,
    needs_module: str = "",
    confirm_self: bool = False,
    opens: bool = True,
) -> Action:
    """``confirm_self``: each press asks the presser's own code (`ActionSpec`).

    ``command(ctx, record_id, values)`` returns nothing: the same shape as a
    change. ``values`` holds every question's typed answer.

    ``on="list"``: an action of the list, on no record (a form that makes one
    without the API or an import, "add the usual ones"). ``command(ctx,
    values)`` returns the id of a record it made, which is opened.

    ``opens=False``: an action of the list that changes a setting and makes no
    record. Only with ``on="list"`` and without ``how=``; its command returns
    nothing, and the person stays on the list.

    ``bulk="each"``: over ticked rows, each in a save of its own with its own
    refusal, after one preview by ``works_out`` saying who can and who can't
    (`list_bulk.run_each`, as for a list's own action)."""
    if not opens and (on != "list" or how is not None):
        raise ListSpecError(f"action {code!r}: opens=False is for the list, no how=")
    spec = {
        "how": how or ActionKind.CHANGE,
        "confirm": confirm,
        "applies_to": applies_to,
        "drawn_for": drawn_for,
        "unavailable": unavailable,
        "counted": counted,
        "counts": counts,
        "shows_once": shows_once,
        "bulk": bulk,
        "books": books,
        "lock": lock,
        "tone": tone,
        "more": more,
        "submit": submit,
        "when": when,
        "works_out": works_out,
        "first": first,
        "needs_module": needs_module,
        "confirm_self": confirm_self,
    }
    if on not in ("record", "list"):
        raise ListSpecError(f"action {code!r}: on is record or list")
    if on == "list":
        if now or covers or applies_to or bulk or books or lock or counts:
            raise ListSpecError(f"action {code!r}: it has no record to go by")
        spec["on"] = on
    return Action(
        code,
        label,
        rights,
        command,
        _questions(ask),
        now,
        covers,
        tuple(refusals),
        spec,
        tuple(asks),
        shows,
        opens,
    )


def form(
    rights: Rights,
    command: Callable[..., Any],
    *,
    ask: Sequence[ActionField] = (),
    now: Callable[..., Mapping[str, str]] | None = None,
    refusals: Sequence[LocalizedText] = (),
    start: Mapping[str, SettingSpec[Any]] | None = None,
    when: Callable[[ListContext], bool] | None = None,
) -> Form:
    """The owner's one command.

    ``create``: ``command(ctx, values)`` returns the new record's id. ``values``
    holds every offered field and question, except an empty field whose column
    has a default. ``change``: ``command(ctx, record_id, values)`` returns
    nothing. ``record_id`` has the key column's type and ``values`` holds only
    what the person changed; with nothing changed the command does not run.

    Values arrive typed (``str``, ``int``, ``Decimal``, ``bool``, ``date``, the
    enum of an enum column), ``None`` for an emptied one. A command refuses with
    ``ActionRefused(word)`` or ``FieldErrors({name: word})``, the word one of
    ``refusals``. It never commits."""
    return Form(
        rights,
        command,
        _questions(ask),
        now,
        tuple(refusals),
        dict(start) if start else None,
        when=when,
    )


@dataclass(frozen=True, slots=True)
class RecordKind:
    code: str
    name: LocalizedText
    #: The kind's own path under its facet's prefix.
    address: str
    data: Dataset
    declared: DeclaredList
    create: Form | None
    change: Form | None

    def list_slot(self, router: Any) -> None:
        """Serve the kind's list on ``router`` at its address."""
        spec = self.declared.spec
        list_slot(
            router, spec.code, name=spec.route, path=self.address, permission=spec.read
        )


def _on(data: Dataset, road: Use) -> tuple[str, ...]:
    return tuple(c.name for c in data.columns if (c.uses or Use(0)) & road)


def _check_address(where: str, address: str) -> None:
    parts = address.split("/")
    if (
        parts[0]
        or len(parts) < 2
        or not all(parts[1:])
        or any(part in (".", "..") for part in parts)
        or set(address) & set("{}?# ")
    ):
        raise ListSpecError(f"{where}: {address!r} is not a path of its own")


def _check_columns(where: str, fields: Mapping[str, Any]) -> None:
    for name, item in fields.items():
        kind = getattr(item.expression, "type", None)
        if isinstance(kind, _UNSHAPED):
            raise ListSpecError(
                f"{where}: {name!r} holds {type(kind).__name__}, which has no "
                "declared shape"
            )


def _check_marks(where: str, data: Dataset) -> None:
    """A field marked for searching or filtering has a filter that does it."""
    reader: Any = data.reader
    searched: set[str] = set()
    filtered: set[str] = set()
    for name, item in reader.filters.items():
        if item.kind == "search":
            searched.update(item.fields)
        else:
            filtered.update(reader.filter_reads[name])
    if lost := sorted(set(_on(data, Use.SEARCH)) - searched):
        raise ListSpecError(f"{where}: {lost} are marked and no filter searches them")
    if lost := sorted(set(_on(data, Use.FILTER)) - filtered):
        raise ListSpecError(f"{where}: {lost} are marked and no filter reads them")


def _check_command(where: str, what: str, command: Any, takes: int) -> None:
    if not callable(command):
        raise ListSpecError(f"{where}: {what} needs a command")
    if inspect.iscoroutinefunction(command) or inspect.iscoroutinefunction(
        type(command).__call__
    ):
        raise ListSpecError(f"{where}: {what} may not be async")
    try:
        inspect.signature(command).bind(*(None,) * takes)
    except (TypeError, ValueError):
        raise ListSpecError(f"{where}: {what} takes {takes} arguments") from None


def _check_value(where: str, column: SourceColumn, stored: Any) -> None:
    """The declared type and choices are ones the column holds."""
    if column.record is not None:
        return  # its values are the keys of the records it names
    name = column.name
    try:
        wanted = stored.type.python_type
    except NotImplementedError:
        return  # refused as a type no form asks
    expected = _STORED.get(column.type)
    if expected is not None and not column.choices and wanted is not expected:
        raise ListSpecError(
            f"{where}: {name!r} is declared {column.type.value} and the column "
            f"holds {wanted.__name__}"
        )
    if wanted is bool:
        return
    for value, _ in column.choices:
        if isinstance(stored.type, types.Enum):
            of = stored.type.enum_class
            held = [member.value for member in of] if of else stored.type.enums
            fits = value in {str(item) for item in held}
        elif wanted is str:
            fits = len(value) <= (getattr(stored.type, "length", None) or len(value))
        else:
            try:
                wanted(value)
                fits = True
            except (ValueError, TypeError, ArithmeticError):
                fits = False
        if not fits:
            raise ListSpecError(
                f"{where}: choice {value!r} of {name!r} can't be stored"
            )


def _is_link(column: Any) -> bool:
    """Whether the column names a record. One that only rides along in another
    column's key (the level a parent must be on) is an ordinary value."""

    def names_id(element: Any) -> bool:
        return element.target_fullname.rsplit(".", 1)[-1] == "id"

    return any(
        names_id(key) or not any(map(names_id, key.constraint.elements))
        for key in column.foreign_keys
    )


def _check_form_field(
    where: str, field: SourceColumn, expression: Any, reader: Any
) -> None:
    """A field on a form is one plain column of the record's own table, that a
    person may set."""
    name, table = field.name, reader.table
    if not (
        isinstance(expression, InstrumentedAttribute)
        and isinstance(expression.property, ColumnProperty)
        and len(expression.property.columns) == 1
        and expression.property.columns[0].table is table
    ):
        raise ListSpecError(f"{where}: {name!r} is not a column a form can write")
    column: Any = expression.property.columns[0]
    if column.primary_key or holds_secret(column):
        raise ListSpecError(f"{where}: {name!r} is not typed by a person")
    if expression.key == reader.organisation.key or column.name in _STAMPS:
        raise ListSpecError(f"{where}: {name!r} is set by the server")
    if column.computed is not None or column.identity is not None:
        raise ListSpecError(f"{where}: {name!r} is worked out by the database")
    if _is_link(column) and field.record is None:
        raise ListSpecError(f"{where}: {name!r} is a link: say record=")
    if isinstance(column.type, types.DateTime) and not column.type.timezone:
        raise ListSpecError(f"{where}: {name!r} is a time of no zone")
    _check_value(where, field, column)


#: The largest a whole number column takes, by its SQL type.
_WHOLE: Final = (
    (types.SmallInteger, 2**15),
    (types.BigInteger, 2**63),
    (types.Integer, 2**31),
)


def _roles(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(Role.slug, Role.name)
        .where(Role.tenant_id == ctx.tenant_id)
        .order_by(Role.name)
    )
    return [(str(slug), str(name)) for slug, name in rows]


@dataclass(frozen=True)
class _Offered:
    """The choices of a column that something composed can carry (``offered=``)."""

    choices: tuple[tuple[str, LocalizedText], ...]
    gate: Callable[[str], bool] | None
    company: Callable[[Any, Any, str], bool] | None = None

    def __call__(self, ctx: ListContext) -> tuple[tuple[str, str], ...]:
        return tuple(
            (v, w.default)
            for v, w in self.choices
            if (self.gate is None or self.gate(v))
            and (self.company is None or self.company(ctx.db, ctx.tenant_id, v))
        )


def _form_field(
    where: str, data_code: str, column: SourceColumn, expression: Any
) -> tuple[ActionField, type]:
    """The question a form asks for a field, and the type the command is given,
    all from the column of the table."""
    stored = expression.property.columns[0]
    kind = stored.type
    name = column.name
    try:
        wanted = kind.python_type
    except NotImplementedError:
        raise ListSpecError(f"{where}: {name!r} has no type a form asks") from None
    label = LocalizedText(
        column.label_id or f"{data_code}.{name}", column.label or name
    )
    how: dict[str, Any] = {"required": not stored.nullable}
    said_here = field_of(stored)
    if sentence := stored.info.get(HELP):
        how["help"] = LocalizedText(f"{label.message_id}.help", sentence)
    if box := other_work.made_for(stored):
        how.update(kind="select", options=other_work.OtherWorkChoices(box))
    elif said_here is not None and said_here.role:
        how.update(kind="select", options=_roles)
    elif names_a_questionnaire(stored):
        how.update(
            kind="select",
            options=QuestionnaireChoices(expression.class_, expression.key),
        )
    elif column.record is not None:
        said = field_of(stored)
        narrowed = dict(said.only) if said else {}
        shares = (expression.class_, said.shares) if said and said.shares else None
        how.update(
            kind="select",
            options=_Links(
                column.record,
                only=narrowed,
                shares=shares,
                home=data_code.partition(".")[0],
            ),
        )
    elif column.choices and wanted is not bool:
        gate = None if said_here is None else said_here.offered
        company = None if said_here is None else said_here.offered_for
        options = (
            column.choices
            if gate is None and company is None
            else _Offered(column.choices, gate, company)
        )
        how.update(kind="select", options=options)
    elif wanted is bool:
        if stored.nullable:
            raise ListSpecError(f"{where}: {name!r} is yes, no or empty; not on a form")
        how.update(kind="checkbox", required=False)
    elif wanted is str and not isinstance(kind, types.Enum):
        length = getattr(kind, "length", None)
        long = isinstance(kind, types.Text) or (length or 0) > 255
        how.update(kind="textarea" if long else "text", max_length=length)
    elif wanted is int:
        bound = next(size for cls, size in _WHOLE if isinstance(kind, cls))
        how.update(
            kind="number",
            value_type="integer",
            min_value=-bound if column.least is None else column.least,
            max_value=bound - 1 if column.most is None else column.most,
        )
    elif wanted is Decimal and isinstance(kind, types.Numeric):
        precision, scale = kind.precision, kind.scale
        least, most = column.least, column.most
        if precision is not None:
            largest = Decimal(10) ** (precision - (scale or 0)) - Decimal(10) ** -(
                scale or 0
            )
            least = -largest if least is None else least
            most = largest if most is None else most
        how.update(
            kind="number",
            value_type="money" if column.type == "money" else "decimal",
            decimals=scale,
            min_value=least,
            max_value=most,
        )
    elif wanted is date:
        how.update(kind="date", value_type="date")
    elif wanted is datetime:
        how.update(kind="datetime")
    else:
        raise ListSpecError(f"{where}: {name!r} has no type a form asks")
    return ActionField(name, label, **how), wanted


def _zone(ctx: ListContext) -> ZoneInfo:
    return company_zone(ctx.db, ctx.tenant_id)


def _typed(
    value: str | None, wanted: type, box: bool, ctx: ListContext | None = None
) -> Any:
    if box:
        return value == "1"
    if not value:
        return None
    if wanted is datetime:
        assert ctx is not None
        return moment_of(value, _zone(ctx))
    if wanted is date:
        return date.fromisoformat(value)
    return wanted(value)


def _answer(ctx: ListContext, item: ActionField, value: str) -> Any:
    """A question's answer, typed by what the question asks."""
    if isinstance(item.options, _Links):
        return item.options.key(ctx, value)
    if item.kind == "checkbox":
        return value == "1"
    if not value:
        return None
    kind = item.value_type or {"number": "decimal", "date": "date"}.get(item.kind)
    if kind == "integer":
        return int(value)
    if kind in ("decimal", "money"):
        return Decimal(value)
    if item.kind == "datetime":
        return moment_of(value, _zone(ctx))
    return date.fromisoformat(value) if kind == "date" else value


def _as_typed(value: object, box: bool, ctx: ListContext | None = None) -> str:
    """A stored value as the form writes it."""
    if box:
        return "1" if value else "0"
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime) and ctx is not None:
        return typed_moment(value, _zone(ctx))
    if isinstance(value, date):
        return value.isoformat()
    return str(getattr(value, "value", value))


def _defaulted(expression: Any) -> bool:
    column = expression.property.columns[0]
    return column.default is not None or column.server_default is not None


def _may_be_emptied(expression: Any) -> bool:
    """A text whose own first value is nothing: empty is a value of it, unless
    its owner keeps it filled."""
    column = expression.property.columns[0]
    kind = column.type
    if column.nullable or not isinstance(kind, types.String):
        return False
    said = field_of(column)
    if isinstance(kind, types.Enum) or (said is not None and said.kept_filled):
        return False
    return any(
        isinstance(first.arg, str) and first.arg == ""
        for first in (column.default, column.server_default)
        if first is not None
    )


def _named_data(code: str) -> str:
    """``code``, or the data code of the kind it names: by the kind alone, or
    as ``module.kind`` said before the module of the kind was imported."""
    from dotmac_kernel.contributions import ContributionError, installed_datasets
    from dotmac_kernel.dataset_query import _listing
    from dotmac_kernel.doctype import kind_named
    from dotmac_kernel.doctype_resource import _data_code

    try:
        installed = {data.code for data in installed_datasets()}
    except ContributionError:
        return code
    if code in installed:
        return code
    module, dot, name = code.rpartition(".")
    found = kind_named(name)
    if found is None:
        return code
    said = _data_code(found[0])
    if dot and said.partition(".")[0] != module:
        return code  # another module's kind of the same name
    if said in installed:
        return said
    listed = _listing(name)  # a data object written by hand
    return listed[1][0].code if listed and len(listed[1]) == 1 else said


class _Links(_RecordChoices):
    """What a form's link may be set to: the records of the data ``code`` this
    person sees that may be newly chosen, and the one the box holds. ``stored``
    answers that one for a record."""

    def __init__(
        self,
        code: str,
        stored: Callable[[ListContext, str], str] | None = None,
        kept: tuple[str, ...] = (),
        only: Mapping[str, str] | None = None,
        shares: tuple[Any, str] | None = None,
        home: str = "",
    ) -> None:
        super().__init__(code, "", home)
        self.stored = stored
        self.kept = kept
        self.only = dict(only or {})
        #: (model, column): a record's form offers only those with its value.
        self.shares = shares

    @property
    def code(self) -> str:
        """The data read. A question may name a record by its kind alone
        (``party``): that is the data of the kind, found when asked, as the
        module of the kind need not be imported before this one (D-1462)."""
        return _named_data(self._code)

    @code.setter
    def code(self, value: str) -> None:
        self._code = value

    def __call__(self, ctx: ListContext) -> tuple[tuple[str, str], ...]:
        return self._ask(ctx)[0]

    def named(
        self, ctx: ListContext, values: Sequence[str]
    ) -> tuple[tuple[str, str], ...]:
        try:
            return self._ask(ctx, ids=tuple(values))[0]
        except QueryRefused:  # not an id at all: no record has that value
            return ()

    def _ask(
        self,
        ctx: ListContext,
        *,
        titled: str = "",
        ids: tuple[str, ...] = (),
        offered: bool = True,
        kept: tuple[str, ...] = (),
        filters: Mapping[str, str] | None = None,
    ) -> tuple[tuple[tuple[str, str], ...], bool]:
        return super()._ask(
            ctx,
            titled=titled,
            ids=ids,
            offered=offered,
            kept=kept or self.kept,
            filters={**(filters or {}), **self.only},
        )

    def holding(self, value: str) -> _Links:
        kept = (value,) if value else ()
        return _Links(self.code, self.stored, kept, self.only, self.shares, self.home)

    @property
    def narrowed_by(self) -> str:
        return "" if self.shares is None else self.shares[1].removesuffix("_id")

    def given(self, values: Mapping[str, str]) -> _Links:
        """Narrowed to what a form being filled already says: the shared column
        under its own name, or the box that names that record."""
        if self.shares is None:
            return self
        column = self.shares[1]
        try:
            held = UUID(str(values.get(column) or values.get(self.narrowed_by)))
        except ValueError:
            return self
        only = {**self.only, column: str(held)}
        return _Links(self.code, self.stored, self.kept, only, self.shares, self.home)

    def for_record(self, ctx: ListContext, record_id: str) -> _Links:
        found = (
            self if self.stored is None else self.holding(self.stored(ctx, record_id))
        )
        return found.sharing(ctx, record_id)

    def sharing(self, ctx: ListContext, record_id: str) -> _Links:
        """Narrowed to what this record's own value of the shared column has."""
        if self.shares is None:
            return self
        model, column = self.shares
        row = ctx.db.get(model, UUID(record_id))
        value = None if row is None else getattr(row, column)
        if value is None or row.tenant_id != ctx.tenant_id:
            return self
        only = {**self.only, column: str(value)}
        return _Links(self.code, self.stored, self.kept, only, home=self.home)

    def installed(self, ctx: ListContext) -> bool:
        """Whether the module of these records is on."""
        try:
            dataset_for(ctx, self.code)
        except QueryRefused:
            return False
        return True

    def open_to(self, ctx: ListContext, value: str) -> bool:
        """Whether this person may pick at all, and see what the box holds."""
        if not self.installed(ctx):
            return False
        if not _may_choose(ctx, dataset_for(ctx, self.code)):
            return False
        return not value or bool(self.holding(value).named(ctx, [value]))

    def key(self, ctx: ListContext, value: str) -> Any:
        return _key_type(dataset_for(ctx, self.code))(value) if value else None


def _check_money(
    data: Dataset,
    fields: Mapping[str, tuple[ActionField, type]],
    values: Mapping[str, str],
    currency_of: Callable[[str], object],
) -> None:
    """Each amount given has no more decimals than its currency; without a known
    currency it is not taken. ``currency_of`` answers the record's code for a
    currency column the form did not send."""
    errors: dict[str, FieldError] = {}
    for name, (item, _) in fields.items():
        amount = values.get(name)
        if item.value_type != "money" or not amount:
            continue
        column = data.currencies[name]
        code = values[column] if column in values else currency_of(column)
        try:
            places = currency(str(getattr(code, "value", code) or "")).minor_units
        except MoneyError:
            errors[name] = FieldError(FIELD_ERROR_WORDS["no_currency"])
            continue
        places = places if item.decimals is None else min(places, item.decimals)
        try:
            read_value("money", amount, Formats(), decimals=places)
        except ValueRefused:
            errors[name] = FieldError(
                FIELD_ERROR_WORDS["too_many_decimals"], {"limit": str(places)}
            )
    if errors:
        raise FieldErrors(errors)


def _key_type(data: Dataset) -> type:
    reader: Any = data.reader
    return reader.fields[str(data.key)].expression.property.columns[0].type.python_type


def _returns_nothing(made: object) -> None:
    if made is not None:
        raise RuntimeError("this command returns nothing")


def _opening(
    now: Callable[..., Mapping[str, Any]],
    ask: Sequence[ActionField],
    ctx: ListContext,
    record_id: str,
    key: type,
) -> Mapping[str, str]:
    """What the questions open with, as the form writes it."""
    given = now(ctx, key(record_id))
    boxes = {item.name: item.kind == "checkbox" for item in ask}
    if stray := sorted(set(given) - set(boxes)):
        raise ListSpecError(f"now= answered {stray}, which is not a question")
    if lost := sorted(set(boxes) - set(given)):
        raise ListSpecError(f"now= did not answer {lost}")
    return {n: _as_typed(value, boxes[n], ctx) for n, value in given.items()}


def _bind_questions(
    ask: Sequence[ActionField],
    answers: Callable[[ListContext, str], Mapping[str, str]],
) -> None:
    """A link question keeps what it opened with among its choices."""
    for item in ask:
        if isinstance(item.options, _Links):
            item.options.stored = partial(_stored_answer, item.name, answers)


def _hidden(
    ctx: ListContext,
    ask: Sequence[ActionField],
    opening: Mapping[str, str],
) -> dict[str, str]:
    """The link questions this person may not be asked, and what each holds."""
    return {
        item.name: opening.get(item.name, "")
        for item in ask
        if isinstance(item.options, _Links)
        and not item.options.open_to(ctx, opening.get(item.name, ""))
    }


def _asked(
    ctx: ListContext,
    ask: Sequence[ActionField],
    opening: Mapping[str, str],
) -> tuple[str, ...]:
    """The questions this person is asked. A required one that can't be asked and
    holds nothing leaves no form to complete."""
    hidden = _hidden(ctx, ask, opening)
    for item in ask:
        if item.required and item.name in hidden and not hidden[item.name]:
            raise ActionNotFound(item.name)
    return tuple(item.name for item in ask if item.name not in hidden)


def _labels_held(
    ctx: ListContext, ask: Sequence[ActionField], opening: Mapping[str, str]
) -> tuple[tuple[LocalizedText, None], ...]:
    hidden = _hidden(ctx, ask, opening)
    return tuple((item.label, None) for item in ask if hidden.get(item.name))


def _stored_answer(
    name: str,
    answers: Callable[[ListContext, str], Mapping[str, str]],
    ctx: ListContext,
    record_id: str,
) -> str:
    return answers(ctx, record_id).get(name, "")


class _Action:
    """One other action: its opening answers and the one call to its command."""

    def __init__(self, data: Dataset, said: Action) -> None:
        self.said = said
        self.key_type = _key_type(data)
        if said.now is not None:
            _bind_questions(said.ask, self.answers)

    def _opening(self, ctx: ListContext, record_id: str | None) -> Mapping[str, str]:
        if self.said.now is None or not record_id:
            return {}
        return self.answers(ctx, record_id)

    def offered(self, ctx: ListContext, record_id: str | None) -> tuple[str, ...]:
        return _asked(ctx, self.said.ask, self._opening(ctx, record_id))

    def held(
        self, ctx: ListContext, record_id: str | None
    ) -> tuple[tuple[LocalizedText, str | None], ...]:
        """The questions kept from this person, then what the action ``shows``
        of the record."""
        said = self.said.shows
        return (
            *_labels_held(ctx, self.said.ask, self._opening(ctx, record_id)),
            *(said(ctx, record_id) if said and record_id else ()),
        )

    def answers(self, ctx: ListContext, record_id: str) -> Mapping[str, str]:
        assert self.said.now is not None
        return _opening(self.said.now, self.said.ask, ctx, record_id, self.key_type)

    def initial(self, ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, str]:
        return self.answers(ctx, str(record["id"]))

    def covered(self, ctx: ListContext, record_id: str) -> Mapping[str, str]:
        assert self.said.covers is not None
        return self.said.covers(ctx, self.key_type(record_id))

    def run(
        self,
        ctx: ListContext,
        record_id: str,
        values: Mapping[str, str],
        expected_version: str,
    ) -> None:
        # a question that could not be asked keeps what it holds
        kept = _hidden(ctx, self.said.ask, self._opening(ctx, record_id))
        typed = {
            item.name: _answer(
                ctx, item, kept.get(item.name, values.get(item.name, ""))
            )
            for item in self.said.ask
        }
        with chosen_by_person(ctx, typed):
            _returns_nothing(self.said.run(ctx, self.key_type(record_id), typed))

    def run_on_list(
        self,
        ctx: ListContext,
        record_id: str,
        values: Mapping[str, str],
        expected_version: str,
    ) -> str | None:
        kept = _hidden(ctx, self.said.ask, {})
        typed = {
            item.name: _answer(
                ctx, item, kept.get(item.name, values.get(item.name, ""))
            )
            for item in self.said.ask
        }
        with chosen_by_person(ctx, typed):
            made = self.said.run(ctx, typed)
        if not self.said.opens:
            _returns_nothing(made)
            return None
        if not isinstance(made, self.key_type) or isinstance(made, bool):
            raise RuntimeError(f"{self.said.code}: it returns a record's id")
        return str(made)


def _allowed(
    ctx: ListContext, columns: Mapping[str, SourceColumn], names: Sequence[str]
) -> tuple[str, ...]:
    """The fields of ``names`` this person's rights let them write."""
    return tuple(
        name
        for name in names
        if all(
            ctx.can(right)
            for right in (columns[name].permission, columns[name].change_permission)
            if right
        )
    )


class _CreateForm:
    """The new-record form of one kind: what this person is offered, what it
    opens with, and the one call to the owner's command."""

    def __init__(
        self,
        data: Dataset,
        said: Form,
        fields: Mapping[str, tuple[ActionField, type]],
    ) -> None:
        self.data = data
        self.said = said
        self.fields = fields
        self.columns = {c.name: c for c in data.columns}
        reader: Any = data.reader
        self.expressions = {n: reader.fields[n].expression for n in fields}
        self.key_type = _key_type(data)

    def rights(self) -> tuple[str, ...]:
        """The form's rights and those of every field a new record can't be made
        without: nobody is offered a form they can't complete."""
        needed = [
            right
            for name, (item, _) in self.fields.items()
            if item.required
            for right in (
                self.columns[name].permission,
                self.columns[name].change_permission,
            )
            if right
        ]
        return tuple(dict.fromkeys((*rights_of(self.said.rights), *needed)))

    def offered(self, ctx: ListContext, record_id: str | None) -> tuple[str, ...]:
        names = []
        for name in _allowed(ctx, self.columns, tuple(self.fields)):
            item = self.fields[name][0]
            if isinstance(item.options, _Links) and not item.options.open_to(ctx, ""):
                if item.required:  # nobody could complete this form
                    raise ActionNotFound("create")
                continue
            names.append(name)
        return (*names, *_asked(ctx, self.said.ask, {}))

    def _default(self, column: str) -> object:
        reader: Any = self.data.reader
        default = reader.fields[column].expression.property.columns[0].default
        return default.arg if default is not None and default.is_scalar else None

    def start(self, ctx: ListContext) -> Mapping[str, str]:
        """The column's own value, else the setting named for it."""
        opened: dict[str, str] = {}
        for name, (item, _) in self.fields.items():
            default = self.expressions[name].property.columns[0].default
            if default is not None and default.is_scalar:
                opened[name] = _as_typed(default.arg, item.kind == "checkbox", ctx)
        boxes = {
            item.name
            for item in (*(f for f, _ in self.fields.values()), *self.said.ask)
            if item.kind == "checkbox"
        }
        for name, spec in (self.said.start or {}).items():
            value = resolve(ctx.db, spec, tenant_id=ctx.tenant_id)
            opened[name] = _as_typed(value, name in boxes, ctx)
        return opened

    def run(
        self,
        ctx: ListContext,
        record_id: str,
        values: Mapping[str, str],
        expected_version: str,
    ) -> str:
        _check_money(self.data, self.fields, values, self._default)
        asks = {item.name: item for item in self.said.ask}
        typed: dict[str, Any] = {}
        offered = self.offered(ctx, None)
        typed.update(dict.fromkeys(_hidden(ctx, self.said.ask, {})))
        for name in offered:
            if name not in self.fields:
                typed[name] = _answer(ctx, asks[name], values.get(name, ""))
                continue
            item, wanted = self.fields[name]
            box = item.kind == "checkbox"
            value = _typed(values.get(name), wanted, box, ctx)
            column = self.expressions[name].property.columns[0]
            # emptied stays empty; only a column that can't be takes its default
            if value is None and not column.nullable:
                if _defaulted(self.expressions[name]):
                    continue
            typed[name] = value
        with chosen_by_person(ctx, typed):
            made = self.said.run(ctx, typed)
        if not isinstance(made, self.key_type) or isinstance(made, bool):
            raise RuntimeError("a create command returns the new record's id")
        return str(made)


class _ChangeForm:
    """The change form of one kind: which fields this person is offered for a
    record, what it opens with, and the one call to the owner's command. The
    same ``offered`` draws the form and checks the post."""

    def __init__(
        self,
        data: Dataset,
        said: Form,
        fields: Mapping[str, tuple[ActionField, type]],
    ) -> None:
        self.data = data
        self.said = said
        self.fields = fields
        self.columns = {c.name: c for c in data.columns}
        self.key_type = _key_type(data)

    def _stored(
        self,
        ctx: ListContext,
        record_id: str,
        names: tuple[str, ...],
        road: Use = Use.CHANGE,
    ) -> Mapping[str, object]:
        """The record as stored, through the data's own reader: marked fields,
        this person's rights and records, this organisation."""
        key = str(self.data.key)
        asked = DatasetQuery(
            Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db),
            (key, *names),
            {},
            None,
            1,
            ids=(record_id,),
            road=road,
        )
        try:
            rows = self.data.reader.page(ctx.db, TenantScope(ctx.tenant_id), asked).rows
        except QueryRefused:
            raise ActionNotFound("change") from None
        if not rows:
            raise ActionNotFound("change")
        return rows[0]

    def _open(
        self, ctx: ListContext, record_id: str
    ) -> tuple[tuple[str, ...], Mapping[str, object]]:
        """Which fields are offered for this record, and what they hold; worked
        out once per request."""
        info = getattr(ctx.db, "info", None)
        if info is None:
            return self._work_out(ctx, record_id)
        memo = info.setdefault(REQUEST_MEMO, {})
        key = (self, ctx.db.get_transaction(), record_id, ctx.actor_id, ctx.permissions)
        if key not in memo:
            memo[key] = self._work_out(ctx, record_id)
        return memo[key]

    def _work_out(
        self, ctx: ListContext, record_id: str
    ) -> tuple[tuple[str, ...], Mapping[str, object]]:
        allowed = _allowed(ctx, self.columns, tuple(self.fields))
        stored = self._stored(ctx, record_id, allowed)
        # a choice the field no longer lists can't be shown: it is not offered,
        # so saving the other fields leaves it as it is
        names = []
        for name in allowed:
            item = self.fields[name][0]
            held = _as_typed(stored[name], False, ctx)
            if isinstance(item.options, _Links):
                if not item.options.open_to(ctx, held):
                    continue
            # what it holds is among these choices already (`for_record`)
            elif isinstance(item.options, QuestionnaireChoices):
                pass
            elif item.kind == "select" and held:
                if isinstance(item.options, other_work.OtherWorkChoices):
                    # no list to be in: the box itself keeps the name it holds
                    if not item.options.more(ctx):
                        continue
                else:
                    # the column's own choices, else what the box offers
                    listed = self.columns[name].choices or (
                        item.options(ctx) if callable(item.options) else item.options
                    )
                    if held not in {value for value, _ in listed}:
                        continue
            names.append(name)
        return tuple(names), stored

    def held_link(self, name: str, ctx: ListContext, record_id: str) -> str:
        return _as_typed(self._open(ctx, record_id)[1].get(name), False, ctx)

    def held(
        self, ctx: ListContext, record_id: str | None
    ) -> tuple[tuple[LocalizedText, str | None], ...]:
        """What boxes not drawn hold: a link this person may not see is only said
        to be set; a choice no longer listed is shown as it is."""
        record = str(record_id)
        names, stored = self._open(ctx, record)
        kept = tuple(
            (
                item.label,
                None
                if isinstance(item.options, _Links)
                else _as_typed(stored[name], False, ctx),
            )
            for name, (item, _) in self.fields.items()
            if item.kind == "select"
            and name in stored
            and name not in names
            and stored[name] is not None
            # a module that is off has nothing to say here: its name is kept
            and not (
                isinstance(item.options, _Links) and not item.options.installed(ctx)
            )
        )
        return (*kept, *_labels_held(ctx, self.said.ask, self.answers(ctx, record)))

    def offered(self, ctx: ListContext, record_id: str | None) -> tuple[str, ...]:
        if record_id is None:
            return ()
        return (
            *self._open(ctx, record_id)[0],
            *_asked(ctx, self.said.ask, self.answers(ctx, record_id)),
        )

    def answers(self, ctx: ListContext, record_id: str) -> Mapping[str, str]:
        if self.said.now is None:  # no questions, or the start refused it
            return {}
        return _opening(self.said.now, self.said.ask, ctx, record_id, self.key_type)

    def initial(self, ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, str]:
        record_id = str(record["id"])
        names, stored = self._open(ctx, record_id)
        opened = {
            name: _as_typed(stored[name], self.fields[name][0].kind == "checkbox", ctx)
            for name in names
        }
        opened.update(self.answers(ctx, record_id))
        return opened

    def untouched(
        self, ctx: ListContext, record_id: str | None, posted: Mapping[str, str]
    ) -> tuple[str, ...]:
        """The offered names posted as the form opened them."""
        record = str(record_id)
        opened = self.initial(ctx, {"id": record})
        kinds = {name: item.kind for name, (item, _) in self.fields.items()}
        kinds.update({item.name: item.kind for item in self.said.ask})
        return tuple(
            name
            for name in self.offered(ctx, record)
            if left_as_opened(kinds[name], posted.get(name, ""), opened.get(name, ""))
        )

    def _emptied(self, name: str) -> bool:
        reader: Any = self.data.reader
        return self.fields[name][0].kind in ("text", "textarea") and _may_be_emptied(
            reader.fields[name].expression
        )

    def run(
        self,
        ctx: ListContext,
        record_id: str,
        values: Mapping[str, str],
        expected_version: str,
    ) -> None:
        _check_money(
            self.data,
            self.fields,
            values,
            lambda column: self._stored(ctx, record_id, (column,), Use.LIST)[column],
        )
        asks = {item.name: item for item in self.said.ask}
        # a question that could not be asked keeps what it holds
        kept = _hidden(ctx, self.said.ask, self.answers(ctx, record_id))
        typed: dict[str, Any] = {
            name: _answer(ctx, asks[name], value) for name, value in kept.items()
        }
        for name, value in values.items():
            if name in self.fields:
                item, wanted = self.fields[name]
                typed[name] = _typed(value, wanted, item.kind == "checkbox", ctx)
                # emptied stays empty: the column holds no "none"
                if typed[name] is None and self._emptied(name):
                    typed[name] = ""
            else:
                typed[name] = _answer(ctx, asks[name], value)
        with chosen_by_person(ctx, typed):
            _returns_nothing(self.said.run(ctx, self.key_type(record_id), typed))


def _version(
    data: Dataset,
    changeable: Sequence[str],
    state: Sequence[str],
    opened: Callable[..., Mapping[str, str]] | None,
) -> VersionSpec | None:
    """Covers the fields this person may change, the ``state`` fields actions
    change and the opening values of the questions."""
    if not (changeable or state or opened):
        return None
    reader: Any = data.reader
    fields = reader.fields
    columns = {c.name: c for c in data.columns}
    rights: dict[str, Rights] = {}
    for name in changeable:
        own = tuple(
            right
            for right in (columns[name].permission, columns[name].change_permission)
            if right
        )
        if own:
            rights[fields[name].expression.key] = own
    identity = fields[str(data.key)].expression
    return derived_version(
        identity.class_,
        kind=data.code,
        key=identity,
        organisation=reader.organisation,
        fields=tuple(fields[n].expression for n in changeable),
        state=tuple(fields[n].expression for n in state if n not in changeable),
        change_rights=rights,
        opened=opened,
        joined=reader.tree,
    )


def _check_questions(
    where: str,
    ask: Sequence[ActionField],
    fields: set[str],
    table: Any,
    boxes: Sequence[str] | None = None,
) -> None:
    """``boxes``: the fields a create or change form asks; none: an action."""
    filled: set[str] = set()
    for item in ask:
        if not item.fills:
            continue
        said = f"{where}: question {item.name!r} fills {item.fills!r}"
        if boxes is None:
            raise ListSpecError(f"{said}: only a create or change form fills a field")
        if item.fills not in table.columns:
            raise ListSpecError(f"{said}: no such field")
        if item.fills in boxes or item.fills in filled:
            raise ListSpecError(f"{said}: the form already asks it")
        filled.add(item.fills)
    asked = [item.name for item in ask]
    if len(set(asked)) != len(asked):
        raise ListSpecError(f"{where}: asks a question twice")
    for name in asked:
        if name in fields:
            raise ListSpecError(f"{where}: question {name!r} is named like a field")
        if name in table.columns:
            raise ListSpecError(f"{where}: question {name!r} is named like a column")
        if looks_secret(name):
            raise ListSpecError(f"{where}: question {name!r} is named like a secret")


def _check_start(where: str, said: Form, made: Mapping[str, Any]) -> None:
    """A setting opens a box only with a value of the box's kind, never a secret."""
    asks = {item.name: (item, None) for item in said.ask}
    for name, spec in (said.start or {}).items():
        item, wanted = {**asks, **made}[name]
        if spec.is_secret:
            raise ListSpecError(f"{where}: start {name!r} is a secret setting")
        if item.kind == "checkbox":
            takes: tuple[str, ...] = ("boolean",)
        elif wanted is int or item.value_type == "integer":
            takes = ("integer",)
        elif item.value_type in ("decimal", "money"):
            takes = ("integer", "money")
        elif item.value_type == "date":
            takes = ()
        else:
            takes = ("string", "text")
        if spec.value_type not in takes:
            raise ListSpecError(
                f"{where}: start {name!r} holds {spec.value_type}, not what the "
                "box takes"
            )


def _linked(ask: Sequence[ActionField], home: str) -> tuple[ActionField, ...]:
    """A ``record`` question as the choice of the records of that data, in a
    box of the module ``home``."""
    return tuple(
        replace(
            item, kind="select", record=None, options=_Links(item.record, home=home)
        )
        if item.record is not None
        else item
        for item in ask
    )


def _check_form(
    where: str, word: str, said: Form | None, marked: Sequence[str], names: set[str]
) -> None:
    if said is None:
        if marked:
            raise ListSpecError(
                f"{where}: {list(marked)} are marked for {word} and no form is declared"
            )
        return
    rights_of(said.rights)  # refuses none, or an empty one
    _check_command(where, f"the {word} form", said.run, 2 if word == "create" else 3)
    if said.now is not None:
        _check_command(where, "now=", said.now, 2)
    if not all(isinstance(item, LocalizedText) for item in said.refusals):
        raise ListSpecError(f"{where}: a refusal is a declared word")
    if not marked and not said.ask:
        raise ListSpecError(f"{where}: the {word} form asks nothing")
    asked = [item.name for item in said.ask]
    if said.now is not None and (word == "create" or not said.ask):
        raise ListSpecError(f"{where}: now= opens the questions of a change")
    if word == "change" and asked and said.now is None:
        raise ListSpecError(f"{where}: a change form opens its questions: give now=")
    if said.start and word != "create":
        raise ListSpecError(f"{where}: start= opens a new record only")
    for name, spec in (said.start or {}).items():
        if name not in marked and name not in asked:
            raise ListSpecError(f"{where}: start {name!r} is not on the create form")
        if spec not in all_specs():
            raise ListSpecError(f"{where}: start {name!r} is not a registered setting")


def _picks(fields: Sequence[Sequence[ActionField]]) -> tuple[str, ...]:
    """The data the forms pick from, whose rights the list asks about."""
    return tuple(
        dict.fromkeys(
            item.options.code
            for group in fields
            for item in group
            if isinstance(item.options, _Links)
        )
    )


def record_kind(
    data: Dataset,
    *,
    name: LocalizedText,
    heading: LocalizedText,
    address: str,
    tabs: Sequence[str | TabSpec] = (),
    filters: Sequence[FilterSpec] = (),
    create: Form | None = None,
    change: Form | None = None,
    actions: Sequence[Action] = (),
    state: Sequence[str] = (),
    unindexed_rows: int | None = None,
    page_size: int = 25,
    cards: Sequence[Figure] = (),
    asks_rights: Callable[[], Iterable[str]] | None = None,
) -> RecordKind:
    """The kind of the records of ``data``. ``name`` is one record ("Payee"),
    ``heading`` the list's heading ("Payees"); the data's ``title`` is the field
    that names a record. ``filters`` gives words of their own to filters that are
    not fields. ``asks_rights``: codes a command of this kind asks of the person
    beside its own right; a page looks up only what is declared, and answers no
    to the rest even for who holds them. It gives nobody a right."""
    where = f"record kind {data.code!r}"
    reader: Any = data.reader
    if not data.marked or not hasattr(reader, "screen") or data.key is None:
        raise ListSpecError(f"{where} needs marked data declared with query_dataset")
    if not data.title:
        raise ListSpecError(f"{where}: the data names its records (title=)")
    _check_address(where, address)
    fields = reader.fields
    _check_columns(where, fields)

    listed = _on(data, Use.LIST | Use.PICK)
    shown = _on(data, Use.LIST)
    if lost := sorted(set(_on(data, Use.FILE)) - set(listed)):
        raise ListSpecError(f"{where}: {lost} are in the file and not on the list")
    names = {c.name for c in data.columns}
    creatable, changeable = _on(data, Use.CREATE), _on(data, Use.CHANGE)
    _check_form(where, "create", create, creatable, names)
    _check_form(where, "change", change, changeable, names)
    _check_marks(where, data)
    for c in data.columns:
        if c.name in creatable or c.name in changeable:
            _check_form_field(where, c, fields[c.name].expression, reader)
    for said, boxes in ((create, creatable), (change, changeable)):
        if said is not None:
            _check_questions(where, said.ask, names, reader.table, boxes)
    for other in actions:
        if not isinstance(other, Action):
            raise ListSpecError(f"{where}: use action() to declare another action")
        label = f"{where}: action {other.code!r}"
        rights_of(other.rights)
        takes = 2 if other.spec.get("on") == "list" else 3
        _check_command(where, f"action {other.code!r}", other.run, takes)
        if other.now is not None:
            _check_command(where, f"now= of {other.code!r}", other.now, 2)
        if not all(isinstance(item, LocalizedText) for item in other.refusals):
            raise ListSpecError(f"{label}: a refusal is a declared word")
        _check_questions(label, other.ask, names, reader.table)

    for c in data.columns:
        if c.type is ColumnType.MONEY and c.name in (*creatable, *changeable):
            unit = data.currencies.get(c.name)
            if unit is None or not data.allows(unit, Use.LIST):
                raise ListSpecError(f"{where}: {c.name!r} names no currency")
    asked = [
        *(create.ask if create else ()),
        *(change.ask if change else ()),
        *(item for other in actions if isinstance(other, Action) for item in other.ask),
    ]
    if unpriced := [item.name for item in asked if item.value_type == "money"]:
        raise ListSpecError(f"{where}: question {unpriced} names no currency")
    home = data.code.partition(".")[0]
    create, change = (
        replace(said, ask=_linked(said.ask, home)) if said is not None else None
        for said in (create, change)
    )
    actions = tuple(replace(other, ask=_linked(other.ask, home)) for other in actions)
    if stray := sorted(set(state) - set(fields)):
        raise ListSpecError(f"{where}: state {stray} are not fields of the data")
    changes: tuple[ActionSpec, ...] = ()
    if create is not None:
        made = {}
        for c in data.columns:
            if c.name not in creatable:
                continue
            item, wanted = _form_field(where, data.code, c, fields[c.name].expression)
            column = fields[c.name].expression.property.columns[0]
            if _defaulted(fields[c.name].expression):
                if (
                    wanted is bool
                    and column.default is None
                    and c.name not in (create.start or {})
                ):
                    raise ListSpecError(
                        f"{where}: {c.name!r} has a default only the database "
                        "knows; a new record's box can't open with it (start=)"
                    )
                item = replace(item, required=False)
            made[c.name] = (item, wanted)
        _check_start(where, create, made)
        new = _CreateForm(data, create, made)
        changes = (
            ActionSpec(
                "create",
                LocalizedText(f"{data.code}.new", f"New {name.default}"),
                new.rights(),
                new.run,
                fields=(*(item for item, _ in made.values()), *create.ask),
                how=ActionKind.CHANGE,
                on="list",
                start=new.start,
                offered=new.offered,
                refusals=create.refusals,
                when=create.when,
            ),
        )
    if change is not None:
        made = {}
        for c in data.columns:
            if c.name not in changeable:
                continue
            item, wanted = _form_field(where, data.code, c, fields[c.name].expression)
            expression = fields[c.name].expression
            if item.kind in ("text", "textarea") and _may_be_emptied(expression):
                item = replace(item, required=False)
            made[c.name] = (item, wanted)
        screen = _ChangeForm(data, change, made)
        for n, (item, _) in made.items():
            if isinstance(item.options, _Links):
                item.options.stored = partial(screen.held_link, n)
        if change.now is not None:
            _bind_questions(change.ask, screen.answers)
        changes = (
            *changes,
            ActionSpec(
                "change",
                LocalizedText(f"{data.code}.change", "Change"),
                change.rights,
                screen.run,
                fields=(*(item for item, _ in made.values()), *change.ask),
                how=ActionKind.CHANGE,
                initial=screen.initial,
                offered=screen.offered,
                untouched=screen.untouched,
                held=screen.held,
                refusals=change.refusals,
            ),
        )

    openers: dict[str, Callable[[ListContext, str], Mapping[str, str]]] = {}
    if change is not None and change.now:
        openers["change"] = screen.answers
    for other in actions:
        run = _Action(data, other)
        if other.now is not None:
            openers[other.code] = run.answers
        if other.covers is not None:
            openers[f"{other.code}.covers"] = run.covered
        changes = (
            *changes,
            ActionSpec(
                other.code,
                other.label,
                other.rights,
                run.run_on_list if other.spec.get("on") == "list" else run.run,
                fields=other.ask,
                initial=run.initial if other.now is not None else None,
                offered=run.offered,
                held=run.held,
                refusals=other.refusals,
                **other.spec,
            ),
        )

    def opened(ctx: ListContext, record_id: str) -> Mapping[str, str]:
        return {
            f"{code}.{name}": value
            for code, answers in openers.items()
            for name, value in answers(ctx, record_id).items()
        }

    words = {item.key: item for item in filters}
    searched = {f.name for f in data.filters if f.free_text}
    offered = [f.name for f in data.filters if f.name not in searched]
    if stray := sorted(set(words) - set(offered)):
        raise ListSpecError(f"{where}: {stray} are not filters of the data")
    declared = list_of(
        data,
        title=heading,
        route=f"{data.code.replace('.', '_')}_list",
        columns=listed,
        optional=tuple(n for n in listed if n not in shown),
        sortable=tuple(n for n in listed if n in _on(data, Use.SORT)),
        # a data order declared newest first opens newest first
        direction="desc" if reader.order[0].descending else "asc",
        filters=tuple(words.get(n, n) for n in offered),
        tabs=tabs,
        file_columns=_on(data, Use.FILE),
        cards=cards,
        actions=changes,
        version=_version(
            data,
            changeable,
            tuple(state),
            opened if openers else None,
        )
        # An action needs a version to refuse a stale button. Where nothing
        # says what it changes, the version covers every field.
        or (
            # read-only columns a module computes are no stored field
            _version(
                data,
                (),
                tuple(
                    c.name
                    for c in data.columns
                    if c.name in getattr(data.reader, "fields", ())
                ),
                None,
            )
            if any(a.on == "record" for a in changes)
            else None
        ),
        export_permission=data.export_permission,
        unindexed_rows=unindexed_rows,
        page_size=page_size,
        picks=_picks((*(a.fields for a in changes),)),
        asks_rights=asks_rights,
    )
    return RecordKind(data.code, name, address, data, declared, create, change)


__all__ = ["Action", "Form", "RecordKind", "action", "form", "record_kind"]

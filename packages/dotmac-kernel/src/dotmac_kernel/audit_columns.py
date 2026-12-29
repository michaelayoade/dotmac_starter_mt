"""What the audit may say about a table's columns.

A module declares this once, on its own model::

    @audited(private=("account_number",), harmless=("token_expires_at",))
    class PayoutAccount(Base):
        ...

``record`` (the default) puts the table's changes in the audit. A private
column is named as changed and its values are never written. Without any
declaration a column is private when its name looks sensitive or it holds free
text; ``harmless`` is how a module says otherwise, column by column. A name
that looks sensitive must be declared one way or the other
(:func:`undeclared_columns`), so the answer is a decision and not an accident.

A primary key is written in every line (``entity_id``), so a recorded table
whose key is private is refused: a fingerprint instead would need a key to hold
and rotate, and a reader could not find the record by it. A column of a custom
type may change the value on its way to the database, so it is private; one that
encrypts is private whatever is declared.

One declaration per model: a different second one is refused (an identical one
is nothing new). A subclass on its parent's table adds to the parent's: private
and recording once said stay said.

The declaration sits on the table, so it needs no manifest and serves an
application's own tables as well as a module's.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar, cast

from sqlalchemy import ARRAY, JSON, LargeBinary, MetaData, String, Table
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.sql.schema import Column
from sqlalchemy.types import TypeDecorator, UserDefinedType

__all__ = [
    "AuditColumns",
    "AuditColumnsError",
    "audited",
    "declaration_of",
    "is_private",
    "looks_private",
    "looks_sensitive",
    "undeclared_columns",
    "withheld",
]

_INFO = "dotmac_audit"
# Every declared table by its record type (``schema.table``; no ``public.``).
_DECLARED: dict[str, Table] = {}
# A bounded string above this length is where people write sentences.
_SHORT_TEXT = 255

# Words are the parts of a column name between underscores.
_CREDENTIALS = (
    r"password|passwd|passphrase|passcode|secrets?|token|otp|pin|cvv|credentials?"
    r"|apikey|secretkey"
    r"|(?:api|access|private|secret|signing|encryption|client|shared|auth"
    r"|license|licence|activation|recovery|master|wrapped|data|session)_key"
)
_NETWORK_CREDENTIALS = r"(?:wpa|wifi|pppoe)_(?:key|pass)|psk|totp_seed|snmp_community"
_SECRET = re.compile(rf"(?:^|_)(?:{_CREDENTIALS})(?:_|$)")
_SENSITIVE = re.compile(
    r"(?:^|_)(?:"
    # credentials
    + _CREDENTIALS
    # network and second-factor credentials: kept out of records, not yet
    # refused as fields
    + "|"
    + _NETWORK_CREDENTIALS
    # bank and pay (a key to a row about them says nothing)
    + r"|(?:bank_account|salary|(?:net|gross|basic)_pay)(?![a-z_]*_id$)"
    r"|nuban|bank_verification_number"
    # account, card and identity numbers
    r"|account_(?:number|num|no)|iban|card_(?:number|no)|pan"
    r"|nin|bvn|ssn|passport|national_id|identity_(?:number|no)"
    r"|id_number|tax_id|tin"
    # birth dates
    r"|dob|birth_?date|date_of_birth|birthday"
    r")(?:_|$)"
)
_FREE_TEXT = re.compile(
    r"(?:^|_)(?:comments?|description|notes?|remarks?|body|message|narrative"
    r"|reason|instructions)(?:_text)?$"
)

_ENCRYPTS = re.compile(r"encrypt|cipher|sealed", re.IGNORECASE)
_MODEL = "dotmac_audit_model"
_POSITION = re.compile(
    r"(?:^|_)(?:coordinates|geo|geom|gps|geolocation|lat|latitude|lng|lon|longitude"
    r"|point)(?:_|$)|(?:^|_)location$"
)

_Model = TypeVar("_Model", bound=type[DeclarativeBase])


class AuditColumnsError(ValueError):
    """An audit declaration that does not match its table."""


@dataclass(frozen=True, slots=True)
class AuditColumns:
    record: bool = True
    private: frozenset[str] = frozenset()
    harmless: frozenset[str] = frozenset()
    #: Why the history of this record is off, where its status has steps.
    because: str = ""


def audited(
    *,
    record: bool = True,
    private: tuple[str, ...] | list[str] = (),
    harmless: tuple[str, ...] | list[str] = (),
    because: str = "",
) -> Callable[[_Model], _Model]:
    """Declare a model's audit columns (column names, not attribute names).

    ``because``: with ``record=False``, why there is no history. A record whose
    status has steps gives it; its steps stay declared all the same."""

    def declare(model: _Model) -> _Model:
        table = cast(Table, model.__table__)
        if isinstance(private, str) or isinstance(harmless, str):
            raise AuditColumnsError(f"{table.name}: give column names as a tuple")
        if record and because:
            raise AuditColumnsError(f"{table.name} is recorded: no reason to give")
        declared = AuditColumns(
            record, frozenset(private), frozenset(harmless), because
        )
        unknown = (declared.private | declared.harmless) - set(table.columns.keys())
        if unknown:
            raise AuditColumnsError(f"{table.name} has no column {sorted(unknown)}")
        both = declared.private & declared.harmless
        if both:
            raise AuditColumnsError(
                f"{table.name}: {sorted(both)} declared both private and harmless"
            )
        if declared.record:
            undecided = [
                column.name
                for column in table.columns
                if looks_sensitive(column.name)
                and column.key not in declared.private | declared.harmless
            ]
            if undecided:
                raise AuditColumnsError(
                    f"{table.name} is recorded; declare {undecided} private or "
                    "harmless"
                )
            if table.fullname.endswith("audit_events"):
                raise AuditColumnsError("the audit does not record itself")
        previous: AuditColumns | None = table.info.get(_INFO)
        if previous is not None and previous != declared:
            first: type = table.info[_MODEL]
            if first is model or not issubclass(model, first):
                raise AuditColumnsError(
                    f"{table.name} is already declared differently: declare it once"
                )
            secret = previous.private | declared.private
            recorded = previous.record or declared.record
            declared = AuditColumns(
                recorded,
                secret,
                (previous.harmless | declared.harmless) - secret,
                "" if recorded else previous.because or declared.because,
            )
        if declared.record:
            exposed = [
                column.name
                for column in table.primary_key.columns
                if _private(column, declared)
            ]
            if exposed:
                raise AuditColumnsError(
                    f"{table.name}: the key {exposed} is private and every audit "
                    "line names it; record a table keyed by something else"
                )
        table.info[_INFO] = declared
        table.info.setdefault(_MODEL, model)
        _DECLARED[table.fullname.removeprefix("public.")] = table
        if declared.record:
            from dotmac_kernel.audit_record import record_table

            record_table(table, getattr(model, "registry", None))
        return model

    return declare


_COPY = "dotmac_copy_of"
_COPIES: list[Table] = []


def copy_of(source: type) -> Callable[[_Model], _Model]:
    """The table is written from ``source``'s rows and says nothing of its own:
    what changes in it is what the audit says of the source. Only for a pure
    copy; the start refuses one whose source isn't audited."""

    def declare(model: _Model) -> _Model:
        table = cast(Table, model.__table__)
        table.info[_COPY] = source.__table__  # type: ignore[attr-defined]
        _COPIES.append(table)
        return model

    return declare


_MESSAGES = "dotmac_message_rows"


def message_rows() -> Callable[[_Model], _Model]:
    """Each row of the table is a message to somebody, as a row of the kernel's
    own outbox is: a preview counts them as messages. Not for a table that says
    anything of a record."""

    def declare(model: _Model) -> _Model:
        table = model.__table__
        assert isinstance(table, Table)
        table.info[_MESSAGES] = True
        return model

    return declare


def holds_messages(table: Table) -> bool:
    return bool(table.info.get(_MESSAGES))


def _recorded_table(table: Table) -> bool:
    said = declaration_of(table)
    return said is not None and said.record


def audit_covers(table: Table) -> bool:
    """The audit says every change of ``table``: it is recorded, or a copy of a
    table that is."""
    source = table.info.get(_COPY)
    return _recorded_table(table if source is None else source)


def check_copies() -> None:
    for table in _COPIES:
        if not audit_covers(table):
            raise AuditColumnsError(
                f"{table.fullname}: copy_of a table that isn't audited"
            )


def declaration_of(table: Table) -> AuditColumns | None:
    return table.info.get(_INFO)


def looks_secret(name: str) -> bool:
    """A name of a password, token or key."""
    return _SECRET.search(name.lower()) is not None


def holds_secret(column: Column[Any]) -> bool:
    """A password, token or key: by its name or by a type that encrypts."""
    name = column.name.lower()
    return (
        looks_secret(name)
        or re.search(rf"(?:^|_)(?:{_NETWORK_CREDENTIALS})(?:_|$)", name) is not None
        or _encrypts(column)
    )


def looks_sensitive(name: str) -> bool:
    return _SENSITIVE.search(name.lower()) is not None


def looks_private(name: str) -> bool:
    """A name that says its value is sensitive or a position."""
    return looks_sensitive(name) or _POSITION.search(name.lower()) is not None


def _holds_free_text(column: Column[Any]) -> bool:
    kind = getattr(column.type, "impl", column.type)
    if isinstance(kind, JSON | ARRAY | LargeBinary):
        return True
    if isinstance(kind, String):
        if getattr(kind, "enums", None):
            return False
        if kind.length is None or kind.length > _SHORT_TEXT:
            return True
        return _FREE_TEXT.search(column.name.lower()) is not None
    return False


def is_private(column: Column[Any]) -> bool:
    """Whether the audit must withhold this column's values."""
    declared = declaration_of(column.table) if column.table is not None else None
    return _private(column, declared)


def _encrypts(column: Column[Any]) -> bool:
    kind = type(column.type)
    return getattr(kind, "audit_private", False) or any(
        _ENCRYPTS.search(base.__name__) for base in kind.__mro__
    )


def _private(column: Column[Any], declared: AuditColumns | None) -> bool:
    if _encrypts(column):
        return True
    if _POSITION.search(column.name.lower()):
        return True  # the trail never holds a position, whatever is declared
    if declared is not None:
        if column.key in declared.private:
            return True
        if column.key in declared.harmless:
            return False
    return (
        looks_sensitive(column.name)
        or isinstance(column.type, TypeDecorator | UserDefinedType)
        or _holds_free_text(column)
    )


def declared_table(name: str) -> bool:
    """Whether something in this application declared the table's columns."""
    return name in _DECLARED


def withheld(record_type: str, field: str, *, unknown: bool) -> bool:
    """Whether a stored value of ``record_type``'s column ``field`` must not be
    shown, by the declaration as it is now. ``unknown`` answers for a table or
    column nothing in this application declares."""
    if _POSITION.search(field.lower()):
        return True
    table = _DECLARED.get(record_type.removeprefix("public."))
    column = None
    if table is not None:
        column = next((c for c in table.columns if c.name == field), None)
    if column is None:
        return unknown or looks_sensitive(field)
    return is_private(column)


def undeclared_columns(metadata: MetaData) -> list[str]:
    """``table.column`` for every sensitive-looking name nobody has decided on."""
    missing: list[str] = []
    for table in metadata.tables.values():
        declared = declaration_of(table)
        decided = declared.private | declared.harmless if declared else frozenset()
        missing += [
            f"{table.fullname}.{column.name}"
            for column in table.columns
            if looks_sensitive(column.name) and column.key not in decided
        ]
    return sorted(missing)

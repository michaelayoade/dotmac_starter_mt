"""The declaration of one kind of import, made by the module that owns the data.

A module lists `imports` in its `dependencies` and contributes each kind to the
`imports.kinds` extension point on its manifest. Composition refuses a kind
declared twice, so there is one owner per code and no registry filled at import.

The rights a kind names are ordinary `PermissionSpec` codes, declared by the
owning module like any other permission.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.settings_resolver import SettingSpec
from dotmac_kernel.tabular import cell_text
from dotmac_kernel.wording import ColumnCatalogueSpec
from sqlalchemy.orm import Session

from dotmac_imports.contracts import (
    FORBIDDEN_STATUSES,
    FieldDeclarationError,
    FieldSet,
    FieldSpec,
    ImportIssue,
    UnknownImportKind,
    normalize_column,
)
from dotmac_imports.documents import DocumentForm
from dotmac_imports.take_back import TakeBack

if TYPE_CHECKING:
    from dotmac_imports.access import ImportCaller

KINDS_POINT: Final = "imports.kinds"
#: Example column layouts a module ships for its kinds.
LAYOUTS_POINT: Final = "imports.layouts"
_KIND_CODE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)*")
_CHOICE_NAME = re.compile(r"[a-z][a-z0-9_]{0,40}")


@dataclass(frozen=True, slots=True)
class LayoutExample:
    """A column layout a module shows how to use; offered beside saved ones."""

    code: str
    kind: str
    name: str
    #: (field name, column heading) in order.
    columns: tuple[tuple[str, str], ...]
    date_order: str = "iso"
    decimal_sign: str = "point"
    skip_rows: int = 0

    def __post_init__(self) -> None:
        if not _KIND_CODE.fullmatch(self.code) or not self.name.strip():
            raise FieldDeclarationError(f"layout example {self.code!r} is not valid")
        if not self.columns or self.skip_rows < 0:
            raise FieldDeclarationError(f"{self.code}: a layout names its columns")


@dataclass(frozen=True, slots=True, repr=False)
class ImportRecord:
    """One record: the rows that share its key, in file order.

    `row_numbers` identify the rows; an issue's `row` is one of them.
    `source_rows` are the numbers a spreadsheet shows for the same rows, for
    words a person reads; empty when they are not known.

    Its repr is disabled because imported values are transient material.
    `issues` are cells that could not be read for certain; a record with any is
    refused and no code of the kind sees it.
    """

    rows: tuple[Mapping[str, str], ...]
    row_numbers: tuple[int, ...]
    source_rows: tuple[int, ...] = ()
    issues: tuple[ImportIssue, ...] = ()

    @property
    def first(self) -> Mapping[str, str]:
        return self.rows[0]


@dataclass(frozen=True, slots=True)
class KindContext:
    """What a kind is told about the run it is working for.

    `db` is the engine's open transaction. A kind must never commit or roll it
    back, and sends messages only through the outbox.
    """

    db: Session
    tenant_id: UUID
    actor_id: UUID
    run_id: UUID
    destination: str
    sheet: str
    #: What was chosen for the whole file (bank account, opening date), in the
    #: same written form as the values of a row.
    choices: Mapping[str, str] = field(default_factory=dict)
    #: Records of this run already taken back, for the judging of the others.
    gone: frozenset[UUID] = frozenset()
    #: Field name to the heading of the file's column, where one was matched.
    headings: Mapping[str, str] = field(default_factory=dict)


#: The permitted values of a choice for this organisation: (value, label).
ChoiceOptions = Callable[[Session, UUID], Sequence[tuple[str, str]]]


@dataclass(frozen=True, slots=True)
class FileChoice:
    """Something a person says once for the whole file, fixed after the check."""

    name: str
    label: str
    value_type: str = "text"
    required: bool = True
    #: For `choice` and `reference`: what may be chosen. Only the organisation's
    #: own records may be listed, because a value outside the list is refused.
    options: ChoiceOptions | None = None
    #: The value names the run's destination (a bank account), so the same file
    #: for another destination is another import.
    destination: bool = False
    #: The number field whose lines this decimal must equal in sum, so that a
    #: file whose total differs from its lines saves nothing.
    total_of: str | None = None

    def __post_init__(self) -> None:
        if self.total_of is not None and self.value_type != "decimal":
            raise FieldDeclarationError(
                f"file choice {self.name!r}: a total is a decimal"
            )
        if not _CHOICE_NAME.fullmatch(self.name) or not self.label.strip():
            raise FieldDeclarationError(f"file choice {self.name!r} is not valid")
        if self.value_type not in (
            "text",
            "date",
            "decimal",
            "integer",
            "choice",
            "reference",
        ):
            raise FieldDeclarationError(f"file choice {self.name!r}: unknown type")
        if (self.value_type in ("choice", "reference")) != (self.options is not None):
            raise FieldDeclarationError(
                f"file choice {self.name!r}: a choice or reference lists its options"
            )


RecordCheck = Callable[[KindContext, ImportRecord], Sequence[ImportIssue]]
FileCheck = Callable[[KindContext, Sequence[ImportRecord]], Sequence[ImportIssue]]
RecordWriter = Callable[[KindContext, ImportRecord], Mapping[str, object]]
#: What a good record will do, in words for the person, before it is loaded.
RecordTells = Callable[[KindContext, ImportRecord], str]
#: By the reader's rights now, how one stored reason is shown to them.
ReasonRule = Callable[[Session, "ImportCaller"], Callable[[str], str]]


def _no_locks(context: KindContext, records: Sequence[ImportRecord]) -> Sequence[str]:
    return ()


@dataclass(frozen=True, slots=True)
class Twins:
    """Two rows of one file that say the same, where nothing says they are one
    record: the later one waits unless the person asks for it too."""

    #: What makes two rows the same; None where identity already says it.
    key: Callable[[ImportRecord], str | None]
    #: Why the later row waits, or None where the person asked for it.
    asks: Callable[[KindContext, ImportRecord, int], ImportIssue | None]


@dataclass(frozen=True)
class CheckingKind:
    """The part of a kind a trial is given. It has no writer."""

    code: str
    fields: FieldSet
    record_key: tuple[str, ...]
    check: RecordCheck
    check_file: FileCheck | None
    identity: Callable[[ImportRecord], str | None]
    exists: Callable[[KindContext, ImportRecord], bool]
    has_own_number: Callable[[ImportRecord], bool] | None
    #: File choices whose value the lines must add up to.
    totals: tuple[FileChoice, ...] = ()
    #: The whole file is one record.
    one_record: bool = False
    twins: Twins | None = None
    tells: RecordTells | None = None
    #: A refused document may be left out, so it is kept by name.
    leaves_out: bool = False

    @property
    def needs_whole_file(self) -> bool:
        return self.check_file is not None or bool(self.totals) or self.one_record


#: How a list draws a value a field of each type gives.
_DRAWN_AS = {
    "text": ("text", "record_link", "status", "note"),
    "integer": ("number", "record_link"),
    "decimal": ("number", "money"),
    "date": ("date",),
    "datetime": ("date",),
    "boolean": ("text", "status"),
    "choice": ("text", "status"),
    "reference": ("text", "record_link"),
}


@dataclass(frozen=True)
class ImportKind:
    """One kind of import.

    `identity` says what makes a record the same record; it must answer for any
    record and return None when that cannot be decided with certainty. `exists`
    says whether such a record is already there. `locks` names what the writer
    will lock (accounts, say); the engine takes every name in one fixed order
    before the first write, so before any number series. `acquire` replaces the
    default transaction advisory lock for a name, with a row lock for example.
    `locks` and `acquire` must not create or change data: a lock on something
    that does not exist yet uses the default lock name. Records the trial
    refused are not passed to them.

    `show_reason` is for reasons that may hold what not every reader may see.
    Every reading applies it, with the reader's rights and not the starter's;
    without it a reason is shown as stored. It never changes what is stored and
    must not write. A stored reason may hold several, joined as
    "code: message; code: message"; whole ones only, those that do not fit are
    left out.

    `check`, `check_file`, `exists` and `identity` must not write. The engine
    throws away what a trial or a refused record wrote, but an all-or-nothing
    import keeps what the check of a skipped record wrote.

    The engine's transaction guard catches mistakes in our own modules, not
    deliberate evasion: a commit hidden behind nested SQL comments, or a raw
    `ROLLBACK TO` the engine's savepoint, is not refused beforehand.
    """

    code: str
    name: str
    permission: str
    fields: FieldSet
    check: RecordCheck
    write: RecordWriter
    identity: Callable[[ImportRecord], str | None]
    exists: Callable[[KindContext, ImportRecord], bool]
    record_key: tuple[str, ...] = ()
    #: Further rights asked with ``permission``, all of them.
    also: tuple[str, ...] = ()
    check_file: FileCheck | None = None
    has_own_number: Callable[[ImportRecord], bool] | None = None
    locks: Callable[[KindContext, Sequence[ImportRecord]], Sequence[str]] = _no_locks
    acquire: Callable[[KindContext, str], None] | None = None
    good_rows_permitted: bool = False
    columns: ColumnCatalogueSpec | None = None
    show_reason: ReasonRule | None = None
    #: Said once for the whole file.
    choices: tuple[FileChoice, ...] = ()
    #: Money is always all or nothing.
    money: bool = False
    #: The kind's own row limits, declared and shown by its owner's settings.
    atomic_max_rows: SettingSpec[int] | None = None
    good_rows_max_rows: SettingSpec[int] | None = None
    #: How one line of an applied import is taken back; None: no undo. Money
    #: is taken back only as untouched drafts, else corrected the ordinary way.
    take_back: TakeBack | None = None
    #: A record with lines: the two-part form its export gives is read too.
    documents: DocumentForm | None = None
    #: The whole file is one record with its lines (a statement): what belongs
    #: to the record is a choice for the file, not a column on every row. It is
    #: saved all or nothing.
    one_record: bool = False
    #: How a row is known to be a record already there, as the import page says
    #: it; "" where the kind doesn't say.
    recognised_by: str = ""
    #: Sentences the record's owner says where its file is loaded.
    notes: tuple[str, ...] = ()
    twins: Twins | None = None
    #: Said of each good row of a checked file, shown before "Import". Like
    #: ``check`` it must not keep anything written.
    tells: RecordTells | None = None
    #: The record kinds a load writes, as an automation names them. Empty: not
    #: said, so every scheduled rule is named before the load.
    makes: tuple[str, ...] = ()
    #: Ordinary work that comes by file (payments, a statement), not records
    #: moved in: what follows is as if typed.
    daily: bool = False

    def _check_state(self, item: FieldSpec) -> None:
        """A state field says its start values; a file never sets money moved.
        Where the data object says nothing, names and values are looked at."""
        where = f"{self.code}: field {item.name!r}"
        said = {normalize_column(v) for v in item.choices}
        if not item.holds_state:
            if item.starts:
                raise FieldDeclarationError(f"{where} is no state, so starts none")
            if item.state is None:
                if said & FORBIDDEN_STATUSES:
                    raise FieldDeclarationError(
                        f"{where} holds a value a file may never set"
                    )
                if self.money and item.value_type in ("choice", "boolean"):
                    raise FieldDeclarationError(
                        f"{where}: a money import says whether it is the record's state"
                    )
            return
        starts = {normalize_column(v) for v in item.starts}
        if item.value_type not in ("text", "choice", "boolean") or not starts:
            raise FieldDeclarationError(
                f"{where} is a state a file may never set, unless its start "
                "values are named (a text, choice or yes/no field)"
            )
        if starts & FORBIDDEN_STATUSES or (
            item.value_type == "boolean"
            and item.speaks_of_money_moved
            and starts != {"false"}
        ):
            raise FieldDeclarationError(f"{where} would start as a file may never set")
        if item.value_type == "choice" and not starts <= said:
            raise FieldDeclarationError(f"{where} starts with a value it has not")

    def __post_init__(self) -> None:
        if not _KIND_CODE.fullmatch(self.code) or len(self.code) > 60:
            raise FieldDeclarationError(f"import kind code {self.code!r} is not valid")
        if not self.name.strip() or not self.permission:
            raise FieldDeclarationError(f"{self.code}: a name and a right are required")
        if self.money and self.take_back and not self.take_back.drafts_only:
            raise FieldDeclarationError(
                f"{self.code}: a money import has no undo but of untouched drafts"
            )
        if self.money and self.good_rows_permitted:
            raise FieldDeclarationError(
                f"{self.code}: a money import is saved all or nothing"
            )
        if self.one_record and (self.record_key or self.good_rows_permitted):
            raise FieldDeclarationError(
                f"{self.code}: a file that is one record has no record key and is "
                "saved all or nothing"
            )
        numbers = {
            f.name
            for f in self.fields.fields
            if f.required and f.value_type in ("decimal", "integer")
        }
        for choice in self.choices:
            if FieldSpec(choice.name).holds_state:
                raise FieldDeclarationError(
                    f"{self.code}: a choice for the whole file is never a state"
                )
        for choice in self.choices:
            if choice.total_of is None:
                continue
            if not self.money or choice.total_of not in numbers:
                raise FieldDeclarationError(
                    f"{self.code}: a file total sums a required number field of "
                    "a money import"
                )
        for item in self.fields.fields:
            self._check_state(item)
            if (
                self.money
                and item.value_type == "decimal"
                and item.decimals is None
                and not item.currency_field
            ):
                raise FieldDeclarationError(
                    f"{self.code}: amount {item.name!r} of a money import says its "
                    "decimals or its currency field"
                )
            if item.currency_field and item.currency_field not in self.fields.names:
                raise FieldDeclarationError(
                    f"{self.code}: field {item.name!r} names no currency field"
                )
        for item in self.fields.fields:
            if not item.label.strip():
                raise FieldDeclarationError(
                    f"{self.code}: field {item.name!r} states no heading"
                )
            if cell_text(item.label) != item.label:
                raise FieldDeclarationError(
                    f"{self.code}: a template would change the heading of {item.name!r}"
                )
        names = [choice.name for choice in self.choices]
        if (
            len(set(names)) != len(names)
            or sum(choice.destination for choice in self.choices) > 1
        ):
            raise FieldDeclarationError(f"{self.code}: file choices are not distinct")
        unknown = set(self.record_key) - self.fields.names
        if unknown:
            raise FieldDeclarationError(
                f"{self.code}: record key names undeclared fields {sorted(unknown)}"
            )
        pointed = {f.column_key for f in self.fields.fields if f.column_key}
        shown = {c.key for c in self.columns.columns} if self.columns else set()
        if self.columns is not None and self.columns.dataset:
            drawn = {c.key: c.kind for c in self.columns.columns}
            for f in self.fields.fields:
                if f.column_key is None or f.column_key not in drawn:
                    continue
                if (
                    f.name != f.column_key
                    or drawn[f.column_key] not in _DRAWN_AS[f.value_type]
                ):
                    raise FieldDeclarationError(
                        f"{self.code}: field {f.name!r} differs from column "
                        f"{f.column_key!r} in name or type"
                    )
        if pointed - shown:
            raise FieldDeclarationError(
                f"{self.code}: fields point at columns the list does not declare: "
                f"{sorted(pointed - shown)}"
            )

    def checking(self) -> CheckingKind:
        return CheckingKind(
            code=self.code,
            fields=self.fields,
            record_key=self.record_key,
            check=self.check,
            check_file=self.check_file,
            identity=self.identity,
            exists=self.exists,
            has_own_number=self.has_own_number,
            totals=tuple(c for c in self.choices if c.total_of is not None),
            one_record=self.one_record,
            twins=self.twins,
            tells=self.tells,
            leaves_out=self.leaves_out,
        )

    @property
    def leaves_out(self) -> bool:
        """Money documents (journals, orders): where a person ticks it, those
        the check refused stay out and the rest is saved. Never where the kind
        asks something of the whole file."""
        return self.money and self.documents is not None and not self.needs_whole_file

    @property
    def needs_whole_file(self) -> bool:
        """Cannot be worked in parts."""
        return (
            self.check_file is not None
            or self.one_record
            or self.has_own_number is not None
            or any(choice.total_of for choice in self.choices)
        )


def all_kinds(refused: dict[str, str] | None = None) -> tuple[ImportKind, ...]:
    """The kinds modules declare, and those made from record definitions."""
    from dotmac_imports.definitions import derived_kinds

    declared = tuple(
        k for k in active_contributions(KINDS_POINT) if isinstance(k, ImportKind)
    )
    codes = {kind.code for kind in declared}
    return (*declared, *(k for k in derived_kinds(refused) if k.code not in codes))


def get_kind(code: str) -> ImportKind:
    refused: dict[str, str] = {}
    for kind in all_kinds(refused):
        if kind.code == code:
            return kind
    if code in refused:
        raise UnknownImportKind(f"{code!r} cannot be imported: {refused[code]}")
    raise UnknownImportKind(f"no installed module declares the import kind {code!r}")


__all__ = [
    "KINDS_POINT",
    "LAYOUTS_POINT",
    "CheckingKind",
    "ChoiceOptions",
    "FileCheck",
    "FileChoice",
    "ImportKind",
    "ImportRecord",
    "KindContext",
    "LayoutExample",
    "ReasonRule",
    "RecordCheck",
    "RecordTells",
    "RecordWriter",
    "all_kinds",
    "get_kind",
]

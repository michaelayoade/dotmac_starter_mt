"""Pure contracts for the bulk-import run ledger (ADR-0025).

Nothing here touches a database, a file, or a domain. What a domain says about
one kind of data is `dotmac_imports.kinds.ImportKind`.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

if TYPE_CHECKING:
    from dotmac_kernel.datasets import SourceColumn


class ImportsError(Exception):
    """Base for refusals made by the imports module.

    Deliberately not named `ImportError`: both source products defined a row
    error class with that name, shadowing the builtin that Python raises when a
    module fails to load, in files that also do conditional imports.
    """


class ImportRunNotFound(ImportsError):
    """No run with this id exists in the requested tenant scope."""


class InvalidRunState(ImportsError):
    """The requested transition is not valid from the run's current status."""


class PromotionRefused(ImportsError):
    """This validated run cannot be promoted into an apply run."""


class SourceMismatch(ImportsError):
    """An apply run's input is not the input its dry run validated."""


class MalformedSource(ImportsError):
    """The supplied bytes are not decodable as the declared layout."""


class FieldDeclarationError(ImportsError):
    """A field set is self-contradictory and cannot map any document."""


class UnmappedRequiredField(ImportsError):
    """A required field has no source column in the supplied mapping."""


class UnknownImportKind(ImportsError):
    """No installed module declares this kind of import."""


class ImportRefused(ImportsError):
    """The caller, or the person who started the run, may not do this."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class CancelRefused(ImportsError):
    """This run can no longer be stopped."""


class FileBeingApplied(ImportsError):
    """Another run of the same content, kind, destination and sheet is open."""


class RunTakenOver(ImportsError):
    """Another worker owns this run now."""


class WriterCommitted(ImportsError):
    """A kind's writer committed or rolled back the engine's transaction."""


class ChoiceRefused(ImportsError):
    """Something said for the whole file is missing or not permitted."""

    def __init__(self, name: str, message: str) -> None:
        self.name = name
        self.message = message
        super().__init__(f"{name}: {message}")


class ImportMode(enum.StrEnum):
    """Fixed when the trial is created, stored on the run, never changed."""

    ALL_OR_NOTHING = "all_or_nothing"
    GOOD_ROWS = "good_rows"


class RunStatus(enum.StrEnum):
    """The run lifecycle, ported from Sub's `ImportRunStatus`.

    `DRY_RUN_READY` is the state that makes the two-phase contract real: it is
    reached only by a run that validated every row and wrote nothing, and it is
    the only state `promote` accepts.
    """

    PENDING = "pending"
    RUNNING = "running"
    DRY_RUN_READY = "dry_run_ready"
    COMPLETED = "completed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        RunStatus.COMPLETED,
        RunStatus.COMPLETED_WITH_ERRORS,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    }
)


class RowStatus(enum.StrEnum):
    """The outcome of one input line."""

    OK = "ok"
    ERROR = "error"
    SKIPPED = "skipped"


class SourceLayout(enum.StrEnum):
    """How the stored bytes are decoded into rows.

    Only `CSV` is decodable by this release. `XLSX` is declarable so a run
    recorded against a spreadsheet keeps its true layout, and so the column is
    not migrated when the decoder arrives with the first adopter that needs it
    (see the module README).
    """

    CSV = "csv"
    XLSX = "xlsx"


_FIELD_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,62}$")

FIELD_VALUE_TYPES: frozenset[str] = frozenset(
    {
        "text",
        "integer",
        "decimal",
        "date",
        "datetime",
        "boolean",
        "choice",
        "reference",
    }
)

# A persisted error is an operator-facing classification, never a dump of a
# source row or an exception. Keeping the bound in the public contract makes a
# diagnostic adapter prove that it is safe before the ledger can retain it.
MAX_SAFE_ERROR_MESSAGE: int = 500

# Sub's loader stopped at 10_000 rows with a "Row limit exceeded" error; ERP
# has no row ceiling at all and relies on the operator. A default that is
# generous but finite keeps a malformed 2 GB upload from becoming a run.
DEFAULT_MAX_ROWS: int = 50_000


@dataclass(frozen=True, slots=True)
class ImportIssue:
    """A bounded, persistence-safe error supplied deliberately by a domain.

    `message` must be suitable for an operator and must not quote imported
    values, credentials, SQL, or a raw exception. The module can enforce the
    shape and size; the domain adapter remains responsible for the semantic
    redaction because only it knows what its values mean.
    """

    code: str
    message: str
    #: The declared field at fault, when one is.
    field: str | None = None
    #: The row at fault, when it is not the record's first: one of the record's
    #: `row_numbers` (of any record's, for a check of the whole file), never a
    #: spreadsheet row from `source_rows`. For any other number a record's issue
    #: is shown at the record's first row; a check of the whole file is refused.
    row: int | None = None

    def __post_init__(self) -> None:
        if self.field is not None and not _FIELD_NAME_RE.fullmatch(self.field):
            raise ValueError(f"issue field {self.field!r} is not a field name")
        if not _ERROR_CODE_RE.fullmatch(self.code):
            raise ValueError(
                f"error code {self.code!r} must match {_ERROR_CODE_RE.pattern}"
            )
        if not self.message.strip():
            raise ValueError("a safe error message cannot be blank")
        if len(self.message) > MAX_SAFE_ERROR_MESSAGE:
            raise ValueError(
                "a safe error message cannot exceed "
                f"{MAX_SAFE_ERROR_MESSAGE} characters"
            )


class RowRejected(ImportsError):
    """An expected domain refusal of a record, safe to persist.

    Any other exception from a writer is unexpected: it is never converted to a
    record error or copied into the ledger.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field: str | None = None,
        row: int | None = None,
    ) -> None:
        self.issue = ImportIssue(code, message, field=field, row=row)
        super().__init__(f"{self.issue.code}: {self.issue.message}")


class RowSkipped(ImportsError):
    """A deliberate, persistence-safe non-write outcome.

    A product uses this for a row that is valid but already satisfied, such as
    ERP's ``skip_duplicates`` import policy.  It is distinct from
    :class:`RowRejected`: skipped rows do not block promotion and an apply run
    must not invoke its domain writer for them.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field: str | None = None,
        row: int | None = None,
    ) -> None:
        self.issue = ImportIssue(code, message, field=field, row=row)
        super().__init__(f"{self.issue.code}: {self.issue.message}")


def normalize_column(column: str) -> str:
    """The comparison form of a source column heading.

    Spreadsheet headings differ from each other by case, punctuation and
    whitespace far more often than by meaning — ERP's alias table carries
    ``Account Name``, ``AccountName``, ``account_name`` and ``GL Account Name``
    as separate strings for exactly this reason. Normalising once here is what
    lets a field declare four aliases instead of forty.
    """
    return re.sub(r"[^a-z0-9]+", "_", column.strip().lower()).strip("_")


#: A file can never say that something was approved or money moved.
FORBIDDEN_STATUSES: Final = frozenset(
    {
        "approved",
        "posted",
        "paid",
        "partially_paid",
        "cleared",
        "settled",
        "reconciled",
        "succeeded",
    }
)
#: A name that speaks of money having moved or been agreed.
_MOVED_NAME = re.compile(
    rf"^((is|has|was)_)?({'|'.join(sorted(FORBIDDEN_STATUSES))})(_(at|on|date))?$"
)
#: The second layer, where the data object says nothing.
_STATE_NAME = re.compile(rf"(^|_)(status|state)$|{_MOVED_NAME.pattern}")


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """One field a domain expects, and the source headings that mean it.

    What a list shows of the same value stays with the list's column catalogue;
    `column_key` points at it, so no label is typed twice. `value_type`,
    The engine reads every typed cell by `value_type`, `decimals` and
    `choices` (`dotmac_imports.values`); a kind finds a `reference` itself.
    """

    name: str
    required: bool = False
    aliases: frozenset[str] = frozenset()
    value_type: str = "text"
    decimals: int | None = None
    choices: tuple[str, ...] = ()
    #: A stricter right needed to write this field.
    write_permission: str | None = None
    #: For a linked record: the key that finds it (its number or code).
    reference_key: str | None = None
    column_key: str | None = None
    #: An ID, code or phone: a number cell of a workbook is refused, because
    #: Excel drops leading zeros and rounds long numbers.
    keeps_text: bool = False
    #: The words of the choices, as a file may write them.
    choice_words: tuple[tuple[str, str], ...] = ()
    #: The data object a linked record is named from (the field word `record`).
    record: str | None = None
    #: A number's smallest and largest value, where the data says so.
    least: Decimal | int | None = None
    most: Decimal | int | None = None
    #: The field holds a state of the record, whatever it is called: a file
    #: may never set approved, posted, paid or cleared in it.
    state: bool | None = None
    #: For a state field, the values a new record may start with.
    starts: tuple[str, ...] = ()
    #: The field of the same row that names the currency, whose decimals an
    #: amount then has.
    currency_field: str | None = None
    #: The currency the kind names for this amount, also where the row's own
    #: currency cell is empty.
    currency: str | None = None
    #: What a person reads for the field, and whether it is private. Set by
    #: ``of`` from the data object's field, never typed beside it.
    label: str = ""
    label_id: str = ""
    private: bool = False

    @classmethod
    def of(cls, source: SourceColumn, **import_only: Any) -> FieldSpec:
        """The import field of a data object's field: its name, type and list
        column come from the field. ``import_only`` says what the file needs
        (``required``, ``aliases``...)."""
        from dotmac_kernel.datasets import Use
        from dotmac_kernel.money import registered_currency

        owned = {"name", "value_type", "column_key", "label", "label_id"}
        owned |= {"choices", "private", "choice_words"}
        owned |= {"state", "starts"}
        owned |= {"record", "least", "most"}
        taken = owned & set(import_only)
        if taken:
            raise FieldDeclarationError(f"the field owns {sorted(taken)}")
        if source.uses is None or not source.uses & Use.LOAD:
            raise FieldDeclarationError(
                f"field {source.name!r} of the data is not marked LOAD"
            )
        if source.change_permission:
            if "write_permission" in import_only:
                raise FieldDeclarationError("the field owns ['write_permission']")
            import_only["write_permission"] = source.change_permission
        if source.type == "money":
            if "decimals" in import_only:
                raise FieldDeclarationError("the field owns ['decimals']")
            code = import_only.get("currency")
            found = registered_currency(code) if code else None
            if code and found is None:
                raise FieldDeclarationError(
                    f"field {source.name!r}: currency {code!r} is not registered"
                )
            if "currency_field" not in import_only:
                if found is None:
                    raise FieldDeclarationError(
                        f"field {source.name!r}: an amount names its currency or "
                        "its currency field"
                    )
                import_only["decimals"] = found.minor_units
        value_type = "decimal" if source.type == "money" else str(source.type)
        if source.record is not None:
            value_type = "reference"
            import_only.setdefault("reference_key", source.record)
        return cls(
            source.name,
            value_type=value_type,
            column_key=source.name,
            label=source.label,
            label_id=source.label_id,
            private=bool(source.private),
            state=source.state,
            starts=source.starts,
            record=source.record,
            least=source.least,
            most=source.most,
            choices=tuple(value for value, _ in source.choices)
            if value_type == "choice"
            else (),
            choice_words=tuple(
                (value, getattr(word, "default", str(word)))
                for value, word in source.choices
            )
            if value_type == "choice"
            else (),
            **import_only,
        )

    @property
    def holds_state(self) -> bool:
        """What the data object says; where it says nothing, what the name says."""
        if self.state is not None:
            return self.state
        return _STATE_NAME.search(self.name) is not None

    @property
    def speaks_of_money_moved(self) -> bool:
        return _MOVED_NAME.search(self.name) is not None

    def __post_init__(self) -> None:
        if self.currency_field is not None and self.value_type != "decimal":
            raise FieldDeclarationError(
                f"field {self.name!r}: a currency belongs to a decimal field"
            )
        if self.value_type not in FIELD_VALUE_TYPES:
            raise FieldDeclarationError(
                f"field {self.name!r}: value type {self.value_type!r} is not one of "
                f"{sorted(FIELD_VALUE_TYPES)}"
            )
        if self.decimals is not None and (
            self.value_type != "decimal" or self.decimals < 0
        ):
            raise FieldDeclarationError(
                f"field {self.name!r}: decimals belong to a decimal field"
            )
        if bool(self.choices) != (self.value_type == "choice"):
            raise FieldDeclarationError(
                f"field {self.name!r}: choices belong to a choice field"
            )
        if bool(self.reference_key) != (self.value_type == "reference"):
            raise FieldDeclarationError(
                f"field {self.name!r}: a reference field names its reference key"
            )
        if not _FIELD_NAME_RE.match(self.name):
            raise FieldDeclarationError(
                f"field name {self.name!r} must match {_FIELD_NAME_RE.pattern} — "
                "it is the key the validator and applier receive, not a label"
            )
        if any(not alias.strip() for alias in self.aliases):
            raise FieldDeclarationError(f"field {self.name!r} has a blank alias")

    def matches(self) -> frozenset[str]:
        """Every normalised heading that resolves to this field, its own name
        and its heading included."""
        return frozenset(
            {
                normalize_column(self.name),
                *([normalize_column(self.label)] if self.label else ()),
                *(normalize_column(a) for a in self.aliases),
            }
        )

    @property
    def heading(self) -> str:
        """What the template and the pages call the field."""
        return self.label or self.name


@dataclass(frozen=True, slots=True)
class FieldSet:
    """The domain's declaration of what a row of this kind contains.

    This is the vocabulary boundary. ERP's `COLUMN_ALIASES`, its six accounting
    vendor detectors and Sub's `ENTITY_CONFIG` are all values of this type held
    by their own products; the module ships the mechanism and none of the
    vocabulary (ADR-0025 § 5).
    """

    fields: tuple[FieldSpec, ...]

    def __post_init__(self) -> None:
        if not self.fields:
            raise FieldDeclarationError("a field set must declare at least one field")
        names = [field.name for field in self.fields]
        if len(set(names)) != len(names):
            raise FieldDeclarationError(f"duplicate field name in {sorted(names)}")
        claimed: dict[str, str] = {}
        for field in self.fields:
            for match in field.matches():
                owner = claimed.get(match)
                if owner is not None:
                    raise FieldDeclarationError(
                        f"heading {match!r} is claimed by both {owner!r} and "
                        f"{field.name!r} — an ambiguous alias would map a column "
                        "to whichever field happened to be declared first"
                    )
                claimed[match] = field.name

    @property
    def required_names(self) -> frozenset[str]:
        return frozenset(field.name for field in self.fields if field.required)

    @property
    def names(self) -> frozenset[str]:
        return frozenset(field.name for field in self.fields)

    def field_for(self, column: str) -> str | None:
        """The declared field a source heading resolves to, if any."""
        normalized = normalize_column(column)
        for field in self.fields:
            if normalized in field.matches():
                return field.name
        return None


@dataclass(frozen=True, slots=True)
class ColumnMapping:
    """Declared field → source column, as chosen or confirmed by an operator.

    Stored as ordered pairs rather than a dict so the contract is deeply
    immutable and the persisted mapping is byte-stable across runs.
    """

    pairs: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        fields = [field for field, _ in self.pairs]
        if len(set(fields)) != len(fields):
            raise FieldDeclarationError(
                f"a field is mapped twice in {sorted(fields)} — one field, one "
                "source column"
            )
        columns = [column for _, column in self.pairs]
        if len(set(columns)) != len(columns):
            raise FieldDeclarationError(
                f"a source column is mapped twice in {sorted(columns)}"
            )

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, str]) -> ColumnMapping:
        return cls(tuple(sorted(mapping.items())))

    def as_dict(self) -> dict[str, str]:
        return dict(self.pairs)

    @property
    def fields(self) -> frozenset[str]:
        return frozenset(field for field, _ in self.pairs)


@dataclass(frozen=True, slots=True)
class SourceDocument:
    """The stored bytes a run reads, owned by `dotmac-files` (ADR-0022).

    The module holds an opaque file id and the checksum that file module already
    computed. It never validates, opens, streams or deletes the object, and it
    never learns a provider or a storage key.
    """

    file_id: UUID
    checksum_sha256: str
    layout: SourceLayout = SourceLayout.CSV
    delimiter: str = ","
    encoding: str = "utf-8"
    #: For a kept workbook: the checksum of the bytes as they were sent, before
    #: its macro parts were left out.
    sent_checksum_sha256: str | None = None

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", self.checksum_sha256):
            raise MalformedSource(
                "checksum_sha256 must be 64 lowercase hex digits — it is what "
                "proves an apply run reads the bytes its dry run validated"
            )
        if len(self.delimiter) != 1:
            raise MalformedSource("delimiter must be exactly one character")


@dataclass(frozen=True, slots=True)
class Preview:
    """What an operator confirms before a run is created."""

    columns: tuple[str, ...]
    mapping: ColumnMapping
    unmapped_columns: tuple[str, ...]
    missing_required_fields: tuple[str, ...]
    sample: tuple[tuple[tuple[str, str], ...], ...] = ()

    @property
    def is_mappable(self) -> bool:
        return not self.missing_required_fields


@dataclass(frozen=True, slots=True)
class RunProgress:
    """The durable checkpoint after one caller-owned transaction."""

    run_id: UUID
    processed: int
    ok: int
    failed: int
    skipped: int
    status: RunStatus

    @property
    def is_complete(self) -> bool:
        """Nothing is left for a worker to do (whatever the outcome)."""
        return (
            self.status == RunStatus.DRY_RUN_READY or self.status in TERMINAL_STATUSES
        )


@dataclass(frozen=True, slots=True)
class ImportRowOutcome:
    """Persistence-safe row verdict returned to an adopting product.

    The projection deliberately omits imported values and domain result data.
    A product can compare dry-run verdicts row for row without retaining a
    second copy of the source or carrying live ORM rows beyond a transaction.

    `row_number` counts the rows that say something, from 1. `source_row` is the
    number to show a person: the row a spreadsheet gives the same file, where the
    heading is row 1, empty rows count, and a cell with line breaks stays one
    row. It is None for a row saved before it was recorded, and for a part
    registered without its numbers.
    """

    row_number: int
    row_fingerprint_sha256: str
    status: RowStatus
    error_code: str | None
    error_message: str | None
    error_field: str | None = None
    source_row: int | None = None
    #: For a file joined from records and lines: the row's own sheet and row,
    #: which is what a person is shown.
    source_part: str | None = None
    source_part_row: int | None = None


@dataclass(frozen=True, slots=True)
class EarlierImport:
    """A finished import of the same content, kind, destination and sheet, shown
    only to a reader who may open it."""

    run_id: UUID
    status: RunStatus
    completed_at: datetime | None
    ok_rows: int
    skipped_rows: int
    failed_rows: int
    file_name: str | None
    #: The id of the person who started it.
    started_by: str | None


@dataclass(frozen=True, slots=True)
class EarlierImports:
    """Whether the file was loaded before, and the imports the reader may open."""

    loaded_before: bool
    earlier: tuple[EarlierImport, ...]


#: The reasons a background job gives when it gives a run up. A run ended with
#: one is "stopped"; an application uses these, not words of its own.
WORK_GAVE_UP_CODES: tuple[str, ...] = (
    "worker_failed",
    "part_too_slow",
    "queue_unavailable",
)


class RunState(enum.StrEnum):
    """What a person is told a run is doing. One function decides it, for the
    list, its filter and a single run; the words belong to the pages."""

    WAITING = "waiting"
    CHECKING = "checking"
    READY = "ready"
    NOTHING_TO_SAVE = "nothing_to_save"
    REFUSED = "refused"
    SAVING = "saving"
    FINISHED = "finished"
    FINISHED_ROWS_LEFT_OUT = "finished_rows_left_out"
    CANCELLED = "cancelled"
    STOPPED_RIGHT_REMOVED = "stopped_right_removed"
    STOPPED = "stopped"
    NO_PROGRESS = "no_progress"
    #: A check that was imported. In the list, only where the reader may not
    #: open the import.
    IMPORTED = "imported"


@dataclass(frozen=True, slots=True)
class ImportRunView:
    """A run as one reader sees it: a copy, never the stored row. Reasons are
    as the kind shows them to this reader."""

    id: UUID
    tenant_id: UUID
    kind: str
    status: str
    state: RunState
    dry_run: bool
    mode: str
    source_run_id: UUID | None
    source_file_id: UUID
    source_checksum_sha256: str
    source_layout: str
    source_delimiter: str
    source_encoding: str
    column_mapping: list[list[str]] | None
    total_rows: int
    ok_rows: int
    failed_rows: int
    skipped_rows: int
    destination: str
    sheet: str
    file_name: str | None
    formats: dict[str, str] | None
    file_claimed: bool
    work_id: UUID | None
    unused_columns: list[str] | None
    original_file_id: UUID | None
    original_checksum_sha256: str | None
    sent_checksum_sha256: str | None
    protective_apostrophe: bool | None
    error_code: str | None
    error_message: str | None
    error_field: str | None
    error_row: int | None
    choices: dict[str, str] | None
    heading_row: int
    files_released_at: datetime | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class RunLine:
    """One line of the run list: a check with its import. Either is None when the
    reader may not open it, and `imported` also while there is none."""

    state: RunState
    check: ImportRunView | None
    imported: ImportRunView | None


@dataclass(frozen=True, slots=True)
class RunPage:
    lines: tuple[RunLine, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class RowPage:
    rows: tuple[ImportRowOutcome, ...]
    total: int
    limit: int
    offset: int


__all__ = [
    "DEFAULT_MAX_ROWS",
    "FIELD_VALUE_TYPES",
    "MAX_SAFE_ERROR_MESSAGE",
    "TERMINAL_STATUSES",
    "WORK_GAVE_UP_CODES",
    "CancelRefused",
    "ChoiceRefused",
    "ColumnMapping",
    "EarlierImport",
    "EarlierImports",
    "FieldDeclarationError",
    "FieldSet",
    "FieldSpec",
    "FileBeingApplied",
    "ImportIssue",
    "ImportMode",
    "ImportRefused",
    "ImportRowOutcome",
    "ImportRunNotFound",
    "ImportRunView",
    "ImportsError",
    "InvalidRunState",
    "MalformedSource",
    "Preview",
    "PromotionRefused",
    "RowPage",
    "RowRejected",
    "RowSkipped",
    "RowStatus",
    "RunLine",
    "RunPage",
    "RunProgress",
    "RunState",
    "RunStatus",
    "RunTakenOver",
    "SourceDocument",
    "SourceLayout",
    "SourceMismatch",
    "UnknownImportKind",
    "UnmappedRequiredField",
    "WriterCommitted",
    "normalize_column",
]

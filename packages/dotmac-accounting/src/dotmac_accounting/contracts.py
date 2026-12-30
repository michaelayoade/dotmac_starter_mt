"""Pure commands, vocabulary and refusals for ``dotmac-accounting``."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID


class AccountingError(ValueError):
    """Base for fail-closed accounting contract errors."""


class NotFound(AccountingError):
    """A row does not exist in the declared tenant scope."""


class Conflict(AccountingError):
    """A tenant identity or source command conflicts with existing state."""


class InvalidAccount(AccountingError):
    """An account/category command is malformed or inadmissible."""


class InvalidPeriod(AccountingError):
    """A fiscal period definition or transition is inadmissible."""


@dataclass(frozen=True, slots=True)
class OpenItem:
    """Made or received for a month, and not in its books."""

    #: A journal's number, or the source a consequence names.
    what: str
    on: date
    #: The journal's status, or the intake's state.
    state: str
    why: str


class PeriodHasOpenItems(InvalidPeriod):
    """A month is not closed while something of it waits or was refused."""

    def __init__(self, items: tuple[OpenItem, ...]) -> None:
        self.items = items
        listed = "; ".join(f"{item.what} ({item.state})" for item in items)
        super().__init__(f"{len(items)} of this month are not booked: {listed}")


class InvalidDimension(AccountingError):
    """An accounting dimension/value assignment is inadmissible."""


class InvalidJournal(AccountingError):
    """A journal is malformed, unbalanced or cannot be posted."""


class InvalidTransition(AccountingError):
    """A journal lifecycle transition is not allowed."""


class PostingConfigRefused(AccountingError):
    """A posting-rule or output-tax-timing change was refused at save.

    ``code`` is a stable refusal code (for example ``tax_timing_mapping_conflict``);
    ``detail`` names the role/key/account involved and never a secret.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


class IntakeNotEnabled(AccountingError):
    """``enabled.<owner>`` is false: the producer keeps the fact queued and
    redelivers; no intake row is created while an owner is disabled."""


class PostingIntakeIncomplete(InvalidPeriod):
    """A period close was refused: the posting intake is not complete for it.

    ``code`` is always ``posting_intake_incomplete``; ``detail`` names the owner
    and the reason code only.
    """

    code = "posting_intake_incomplete"

    def __init__(self, detail: str = "") -> None:
        self.detail = detail
        super().__init__(f"{self.code}: {detail}" if detail else self.code)


class AccountClass(enum.StrEnum):
    ASSET = "ASSET"
    LIABILITY = "LIABILITY"
    EQUITY = "EQUITY"
    REVENUE = "REVENUE"
    EXPENSE = "EXPENSE"
    OTHER_COMPREHENSIVE_INCOME = "OTHER_COMPREHENSIVE_INCOME"


class AccountChangeKind(enum.StrEnum):
    RECODE = "RECODE"
    FLAGS = "FLAGS"
    RETIRE = "RETIRE"
    ACTIVATE = "ACTIVATE"


class AccountKind(enum.StrEnum):
    CONTROL = "CONTROL"
    POSTING = "POSTING"
    STATISTICAL = "STATISTICAL"


class NormalBalance(enum.StrEnum):
    DEBIT = "DEBIT"
    CREDIT = "CREDIT"


class PeriodStatus(enum.StrEnum):
    FUTURE = "FUTURE"
    OPEN = "OPEN"
    SOFT_CLOSED = "SOFT_CLOSED"
    REOPENED = "REOPENED"
    LOCKED = "LOCKED"


class JournalKind(enum.StrEnum):
    STANDARD = "STANDARD"
    ADJUSTMENT = "ADJUSTMENT"
    CLOSING = "CLOSING"
    OPENING = "OPENING"
    REVERSAL = "REVERSAL"


class JournalStatus(enum.StrEnum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    POSTED = "POSTED"
    REVERSED = "REVERSED"
    VOID = "VOID"


def _required(value: str, label: str, *, maximum: int) -> str:
    normalized = value.strip()
    if not normalized:
        raise AccountingError(f"{label} is required")
    if len(normalized) > maximum:
        raise AccountingError(f"{label} must be at most {maximum} characters")
    return normalized


def _code(value: str, label: str, *, maximum: int) -> str:
    return _required(value, label, maximum=maximum).upper()


def _currency(value: str) -> str:
    currency = _code(value, "currency code", maximum=3)
    if len(currency) != 3:
        raise AccountingError("currency code must be exactly three characters")
    return currency


def _fingerprint(value: str) -> str:
    fingerprint = value.strip().lower()
    if len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
        raise AccountingError("source fingerprint must be a 64-character SHA-256")
    return fingerprint


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    owner: str
    document_kind: str
    document_id: str
    version: str
    fingerprint: str

    def normalized(self) -> SourceIdentity:
        return SourceIdentity(
            owner=_required(self.owner, "source owner", maximum=120),
            document_kind=_required(
                self.document_kind, "source document kind", maximum=80
            ),
            document_id=_required(self.document_id, "source document id", maximum=255),
            version=_required(self.version, "source version", maximum=120),
            fingerprint=_fingerprint(self.fingerprint),
        )

    def payload(self) -> dict[str, str]:
        value = self.normalized()
        return {
            "owner": value.owner,
            "document_kind": value.document_kind,
            "document_id": value.document_id,
            "version": value.version,
            "fingerprint": value.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class CreateAccountCategory:
    code: str
    name: str
    account_class: AccountClass
    description: str | None = None
    parent_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class CreateAccount:
    code: str
    name: str
    category_id: UUID
    kind: AccountKind
    normal_balance: NormalBalance
    description: str | None = None
    parent_id: UUID | None = None
    currency_code: str | None = None
    posting_allowed: bool = True
    is_cash: bool = False


@dataclass(frozen=True, slots=True)
class CreateFiscalYear:
    code: str
    name: str
    start_date: date
    end_date: date


@dataclass(frozen=True, slots=True)
class CreateFiscalPeriod:
    fiscal_year_id: UUID
    period_number: int
    name: str
    start_date: date
    end_date: date
    is_adjustment: bool = False


@dataclass(frozen=True, slots=True)
class CreateDimension:
    code: str
    name: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class CreateDimensionValue:
    dimension_id: UUID
    code: str
    name: str
    parent_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class JournalLineInput:
    account_id: UUID
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")
    description: str | None = None
    dimension_value_ids: tuple[UUID, ...] = ()

    def validate(self) -> None:
        if self.debit < 0 or self.credit < 0:
            raise InvalidJournal("journal amounts cannot be negative")
        if (self.debit > 0) == (self.credit > 0):
            raise InvalidJournal("each journal line must carry an amount on one side")
        if len(set(self.dimension_value_ids)) != len(self.dimension_value_ids):
            raise InvalidDimension("a journal line cannot repeat a dimension value")

    def payload(self) -> dict[str, object]:
        return {
            "account_id": str(self.account_id),
            "debit": str(self.debit),
            "credit": str(self.credit),
            "description": self.description,
            "dimension_value_ids": sorted(
                str(value) for value in self.dimension_value_ids
            ),
        }


@dataclass(frozen=True, slots=True)
class CreateJournal:
    number: str
    kind: JournalKind
    entry_date: date
    posting_date: date
    currency_code: str
    exchange_rate: Decimal
    description: str
    source: SourceIdentity
    lines: tuple[JournalLineInput, ...]
    reference: str | None = None
    #: Who made it, for the second-person setting; not part of its content.
    made_by: str | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        reference = (
            _required(self.reference, "journal reference", maximum=255)
            if self.reference is not None
            else None
        )
        return {
            "number": _code(self.number, "journal number", maximum=50),
            "kind": self.kind.value,
            "entry_date": self.entry_date.isoformat(),
            "posting_date": self.posting_date.isoformat(),
            "currency_code": _currency(self.currency_code),
            "exchange_rate": str(self.exchange_rate),
            "description": _required(self.description, "description", maximum=2000),
            "reference": reference,
            "source": self.source.payload(),
            "lines": [line.payload() for line in self.lines],
        }


@dataclass(frozen=True, slots=True)
class ReverseJournal:
    journal_id: UUID
    number: str
    posting_date: date
    reason: str
    #: Absent: recorded as who did it.
    approval_reference: str | None
    reversed_by: str
    reopen_token: UUID | None = None
    #: The day the reversal is dated, where that is not the day it is posted.
    entry_date: date | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        dated = (
            {} if self.entry_date is None else {"dated": self.entry_date.isoformat()}
        )
        return dated | {
            "journal_id": str(self.journal_id),
            "number": _code(self.number, "reversal number", maximum=50),
            "posting_date": self.posting_date.isoformat(),
            "reason": _required(self.reason, "reversal reason", maximum=2000),
            "approval_reference": _required(
                self.approval_reference or f"by:{self.reversed_by}"[:255],
                "approval reference",
                maximum=255,
            ),
            "reversed_by": _required(self.reversed_by, "reversed by", maximum=255),
            "reopen_token": str(self.reopen_token) if self.reopen_token else None,
        }


@dataclass(frozen=True, slots=True)
class VoidDraftJournal:
    """Governed retirement of a journal that was never posted.

    ``voided_by`` requests, ``approved_by`` decides; they may be one person
    unless the setting "Somebody else must approve voiding a journal" is on. A
    posted journal can never be voided: it is corrected only by ``ReverseJournal``.
    """

    journal_id: UUID
    reason: str
    voided_by: str
    approved_by: str | None
    #: Absent: recorded as who did it.
    approval_reference: str | None

    def fingerprint_payload(self) -> dict[str, object]:
        voided_by = _required(self.voided_by, "voided by", maximum=255)
        approved_by = _required(
            self.approved_by or voided_by, "approved by", maximum=255
        )
        return {
            "journal_id": str(self.journal_id),
            "reason": _required(self.reason, "void reason", maximum=2000),
            "voided_by": voided_by,
            "approved_by": approved_by,
            "approval_reference": _required(
                self.approval_reference or f"by:{voided_by}"[:255],
                "approval reference",
                maximum=255,
            ),
        }


@dataclass(frozen=True, slots=True)
class RecodeAccount:
    """Change an account's code; its identity (``id``) never changes.

    ``code_pattern`` is the tenant's chart-policy regular expression for the
    new code (for example ``[0-9]{4}``); the caller owns that policy and the
    code must match it completely. Posted ledger lines keep the code they were
    posted under as history.
    """

    account_id: UUID
    new_code: str
    reason: str
    actor: str
    code_pattern: str | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "account_id": str(self.account_id),
            "new_code": _code(self.new_code, "account code", maximum=40),
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
            "code_pattern": self.code_pattern,
        }


@dataclass(frozen=True, slots=True)
class UpdateAccountFlags:
    """Correct the control/posting flags of an account (``None`` = unchanged)."""

    account_id: UUID
    reason: str
    actor: str
    kind: AccountKind | None = None
    posting_allowed: bool | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        if self.kind is None and self.posting_allowed is None:
            raise InvalidAccount("a flag update must change at least one flag")
        return {
            "account_id": str(self.account_id),
            "kind": None if self.kind is None else self.kind.value,
            "posting_allowed": self.posting_allowed,
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
        }


@dataclass(frozen=True, slots=True)
class RetireAccount:
    """Retire an account: inactive and non-posting.

    ``open_subledger_items`` is the caller's attestation of open items held by
    owning modules against this account (accounting cannot see sibling
    modules); any positive value refuses the retirement.
    """

    account_id: UUID
    reason: str
    actor: str
    open_subledger_items: int

    def fingerprint_payload(self) -> dict[str, object]:
        if isinstance(self.open_subledger_items, bool) or not isinstance(
            self.open_subledger_items, int
        ):
            raise InvalidAccount("open subledger items must be an integer count")
        if self.open_subledger_items < 0:
            raise InvalidAccount("open subledger items must not be negative")
        return {
            "account_id": str(self.account_id),
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
            "open_subledger_items": self.open_subledger_items,
        }


@dataclass(frozen=True, slots=True)
class ActivateAccount:
    """Reactivate a retired account; posting stays off unless asked for."""

    account_id: UUID
    reason: str
    actor: str
    posting_allowed: bool = False

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "account_id": str(self.account_id),
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
            "posting_allowed": self.posting_allowed,
        }


def _canon(value: object) -> object:
    """Recursively sort mapping keys so a rule map fingerprints stably."""
    if isinstance(value, Mapping):
        return {str(k): _canon(v) for k, v in sorted(value.items())}
    return value


@dataclass(frozen=True, slots=True)
class SavePostingRules:
    """Replace the rule map of one producer (``rules.<owner>``).

    ``rules`` is ``{role: account_id}`` for a keyless role and
    ``{role: {key_name: {value | "*": account_id}}}`` for a keyed role.
    """

    owner: str
    rules: Mapping[str, object]
    reason: str
    actor: str
    actor_party_id: UUID | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "owner": _required(self.owner, "rules owner", maximum=60),
            "rules": _canon(self.rules),
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
        }


@dataclass(frozen=True, slots=True)
class ScheduleOutputTaxTiming:
    """Append an effective-dated ``output_tax_timing`` row.

    ``rules`` optionally carries replacement rule maps (owner -> rules) saved
    in the same transaction, so a switch and the mapping it requires are
    validated together.
    """

    effective_from: date
    timing: str
    reason: str
    actor: str
    actor_party_id: UUID | None = None
    rules: Mapping[str, Mapping[str, object]] | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "effective_from": self.effective_from.isoformat(),
            "timing": _required(self.timing, "timing", maximum=20),
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
            "rules": None if self.rules is None else _canon(self.rules),
        }


@dataclass(frozen=True, slots=True)
class WithdrawOutputTaxTiming:
    """Withdraw a scheduled row while its fiscal period is still FUTURE.

    ``rules`` optionally carries replacement rule maps saved in the same
    transaction (a withdrawn ``on_settlement`` row may leave a deferred-tax
    mapping that must go with it).
    """

    effective_from: date
    reason: str
    actor: str
    actor_party_id: UUID | None = None
    rules: Mapping[str, Mapping[str, object]] | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "effective_from": self.effective_from.isoformat(),
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
            "rules": None if self.rules is None else _canon(self.rules),
        }


@dataclass(frozen=True, slots=True)
class SetOutputTaxTimingBaseline:
    """Initialise the whole ``output_tax_timing`` list.

    Allowed only while the tenant has no intake row for any owner. This
    relaxes the future-period-start rule for a tenant with no posting history
    (nothing posted is affected); it is how a deployment seed such as a
    cash-basis regime from a history floor is set, with no direct write.
    ``rows`` are ``(effective_from, timing)`` pairs, strictly ascending.
    """

    rows: tuple[tuple[date, str], ...]
    reason: str
    actor: str
    actor_party_id: UUID | None = None
    rules: Mapping[str, Mapping[str, object]] | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "rows": [[d.isoformat(), t] for d, t in self.rows],
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
            "rules": None if self.rules is None else _canon(self.rules),
        }


@dataclass(frozen=True, slots=True)
class SetPostingEnabled:
    """Switch ``enabled.<owner>``. Enabling runs the enable guard (A2)."""

    owner: str
    enabled: bool
    reason: str
    actor: str
    actor_party_id: UUID | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "owner": _required(self.owner, "owner", maximum=60),
            "enabled": self.enabled,
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
        }


@dataclass(frozen=True, slots=True)
class SetFrozenPostingSetting:
    """Write ``posting_timezone``, ``opening_items``, ``history_floor`` or
    ``functional_currency``: refused once the tenant has any intake row, because
    changing them would reinterpret evidence already received."""

    key: str
    value: str
    reason: str
    actor: str
    actor_party_id: UUID | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "key": _required(self.key, "setting key", maximum=120),
            "value": self.value,
            "reason": _required(self.reason, "change reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
        }


@dataclass(frozen=True, slots=True)
class PostInReopenedPeriod:
    """Governed Finance command (design 5.7): post one waiting intake row into a
    REOPENED period with that period's current reopen token."""

    owner: str
    document_kind: str
    document_id: str
    version: str
    reopen_token: UUID
    reason: str
    actor: str
    actor_party_id: UUID | None = None

    def fingerprint_payload(self) -> dict[str, object]:
        return {
            "owner": _required(self.owner, "owner", maximum=60),
            "document_kind": _required(
                self.document_kind, "document kind", maximum=120
            ),
            "document_id": _required(self.document_id, "document id", maximum=255),
            "version": _required(self.version, "version", maximum=120),
            "reopen_token": str(self.reopen_token),
            "reason": _required(self.reason, "reason", maximum=2000),
            "actor": _required(self.actor, "actor", maximum=255),
        }


@dataclass(frozen=True, slots=True)
class CloseCheck:
    code: str
    passed: bool
    evidence_reference: str
    fingerprint: str

    def payload(self) -> dict[str, object]:
        return {
            "code": _code(self.code, "close check code", maximum=80),
            "passed": self.passed,
            "evidence_reference": _required(
                self.evidence_reference, "close check evidence", maximum=255
            ),
            "fingerprint": _fingerprint(self.fingerprint),
        }


@dataclass(frozen=True, slots=True)
class PeriodCloseEvidence:
    checks: tuple[CloseCheck, ...]

    def payload(self) -> dict[str, object]:
        if not self.checks:
            raise InvalidPeriod("period close requires at least one close check")
        payload = [check.payload() for check in self.checks]
        failed = [str(check["code"]) for check in payload if not check["passed"]]
        if failed:
            raise InvalidPeriod(f"period close checks failed: {', '.join(failed)}")
        codes = [str(check["code"]) for check in payload]
        if len(set(codes)) != len(codes):
            raise InvalidPeriod("period close check codes must be unique")
        return {"checks": payload}


__all__ = [
    "AccountChangeKind",
    "AccountClass",
    "AccountKind",
    "AccountingError",
    "ActivateAccount",
    "CloseCheck",
    "Conflict",
    "CreateAccount",
    "CreateAccountCategory",
    "CreateDimension",
    "CreateDimensionValue",
    "CreateFiscalPeriod",
    "CreateFiscalYear",
    "CreateJournal",
    "InvalidAccount",
    "InvalidDimension",
    "InvalidJournal",
    "InvalidPeriod",
    "IntakeNotEnabled",
    "InvalidTransition",
    "JournalKind",
    "JournalLineInput",
    "JournalStatus",
    "NormalBalance",
    "NotFound",
    "PeriodCloseEvidence",
    "PeriodStatus",
    "RecodeAccount",
    "PostInReopenedPeriod",
    "PostingConfigRefused",
    "PostingIntakeIncomplete",
    "RetireAccount",
    "ReverseJournal",
    "SavePostingRules",
    "ScheduleOutputTaxTiming",
    "SetFrozenPostingSetting",
    "SetOutputTaxTimingBaseline",
    "SetPostingEnabled",
    "SourceIdentity",
    "UpdateAccountFlags",
    "VoidDraftJournal",
    "WithdrawOutputTaxTiming",
]

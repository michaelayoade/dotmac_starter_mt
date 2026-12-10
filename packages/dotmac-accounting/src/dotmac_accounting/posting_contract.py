"""``accounting.posting.consequence.v1``: the posting-intake CONTRACT.

Accounting owns this schema (ADR-0041 / ADR-0020 amendments, 2026-12-07).
Producers (billing is the first) send an *account-free* consequence: the
economic roles a fact moves and the signed amounts, under structural keys.
Accounting alone resolves accounts, period, date and numbering from posting
rules held as settings. This module is **contract only**: the typed message, its
canonical digest, the published JSON schema and its pinned digest, and the
``PostingIntake`` Protocol the A2 engine will implement. It has no engine, no
session and no I/O.

Neither side imports the other. A producer ships its own frozen type and a
conformance test (``dotmac_accounting.posting_conformance``) that serialises it
against ``SCHEMA_DIGEST_V1``.

Tenant scope is never in the payload: it comes from the trusted binding (the
caller scope in-process, the Integrator destination binding across deployments).

Canonical digest (``compute_digest``) -- implementable by a producer with only
the standard library:

1. take the payload without ``digest``;
2. instants become UTC with exactly six fractional digits and a ``Z`` suffix;
   ``exchange_rate`` becomes the kernel canonical decimal text (no exponent, no
   insignificant zeroes); ``keys`` pairs are sorted by name (names are unique);
   ``lines`` and ``sequence`` keep their order;
3. serialise as JSON with sorted object keys, separators ``(",", ":")``,
   ``ensure_ascii=False`` and ``allow_nan=False``, encoded as UTF-8;
4. SHA-256, lowercase hex, 64 characters, with no prefix.

The serialisation in step 3 equals RFC 8785 (JCS) of the canonical document:
object keys are fixed ASCII names, strings use the JCS escaping, and every
number is an integer bounded by +/-(2**53 - 1) (``amount``) or a small
``minor_units``, so a JCS implementation in any language produces the same
bytes. ``digest`` is the SHA-256 of those JCS bytes.

``sequence`` orders posting within one ``partition_key``; it never decides
exactly-once (identity does). Its parts are compared element-wise by Unicode
code point; the number of parts is fixed per (owner, document_kind); the
producer renders fixed-width parts (a canonical instant, zero-padded integers,
lowercase UUIDs). Unpadded integers would otherwise sort ``"10" < "9"``.

Dispositions: ``post`` (non-empty lines, no reason, no ``opening``);
``no_posting`` (lines ``[]``, a stable ``reason_code``: there is nothing to
post, never a hidden movement); ``opening`` (non-empty clearing-form lines
against the producer's opening-clearing role plus an ``opening`` object). The
producer never chooses between carried and clearing: the intake applies the
``opening_items`` setting.

``opening = {window_ref, admission}``: ``window_ref`` is the producer's opening
custody unit (for billing, the opening window id as text); ``admission`` is
``pre_seal`` if and only if no seal row existed for that window in the emitting
transaction, else ``post_seal``. No instant is carried: the seal does not exist
when pre-seal facts are emitted, so it arrives separately as an
``OpeningSealSummary`` (``record_opening_seal``). Intake rule (A2): under
``clearing`` post the lines whatever the admission; under ``carried`` a
``pre_seal`` row waits ``opening_seal_pending`` until a seal summary for its
``window_ref`` reconciles (count and chained digest equal to the intake's
``pre_seal`` rows) and then becomes ``no_posting``; a ``post_seal`` row is
``refused(opening_after_seal)``.

The seal summary is bound by structural typing, with no mapping code: the
composition registers the producer's read function as the per-owner
``OpeningSealSource`` port (or, across deployments, the receiver calls
``record_opening_seal``). A producer's own frozen value with the five attributes
of ``OpeningSealSummaryLike`` satisfies the Protocol; accounting never imports
the producer. The intake VALIDATES every value it reads through the port (field
types, an aware ``sealed_at``, a 64-hex ``chained_digest``, ascending unique
``held_partition_keys``, and the reconciliation against its own rows) and never
trusts an object because it has the right shape.

``admission = "held_release"`` is the third value: the emitting command is the
producer's hold-admission path for a partition the seal listed as held (the
release of a held partition, with any variances recorded in the same command).
Unwinds and inverses after the seal stay ``post_seal``. For ``opening``
messages ``partition_key`` is the producer's opening partition (for billing,
the billing account). Under ``carried`` a ``held_release`` row waits
``opening_seal_pending`` until the seal summary is known: if its
``partition_key`` is in ``OpeningSealSummary.held_partition_keys`` it becomes
``no_posting``, otherwise ``refused(opening_after_seal)``; under ``clearing``
the lines post.

Seal summary content (stated by the producer, never derived by accounting):
``OpeningSealSummary.pre_seal_count`` and ``chained_digest`` cover every
consequence for that ``window_ref`` whose ``admission`` is ``pre_seal``;
``held_partition_keys`` are the seal's held partitions as ``partition_key`` text,
ascending and unique. ``chained_digest`` is ``summary_chain_digest`` over those
consequences' ``(document_id, version, fingerprint)``, in ``sequence`` order
(element-wise, by code point; ``sequence_ordered`` does the ordering). The same
chain function is the rule for ``WindowSummary.chained_digest``.

A ``post`` message with ``exact_negation = true``, ``reverses`` set and
``lines = []`` means "reverse the predecessor's posting exactly; the producer
has no line projection of it" (accounting reverses the posted journal, ADR 0041
section 3). ``lines`` may be empty for ``post`` only in that case.

``source.fingerprint`` is the *producer's* fact digest (it is part of the
journal source identity). ``digest`` is this message's own digest; the intake
stores both, so the same identity re-sent with a different ``digest`` is an
integrity conflict, never a second posting.
"""

from __future__ import annotations

import enum
import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Final, Protocol, runtime_checkable
from uuid import UUID

from dotmac_accounting.contracts import AccountingError

if TYPE_CHECKING:
    from dotmac_kernel.cache import TenantScope
    from sqlalchemy.orm import Session

SCHEMA_ID_V1: Final = "accounting.posting.consequence.v1"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ROLE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_KEY_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_INSTANT = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$"
)
_DECIMAL = re.compile(r"^(0|[1-9][0-9]{0,19})(\.[0-9]{1,10})?$")

MAX_AMOUNT: Final = 2**53 - 1
#: The memo key every tax-phase line carries: the issue date (ISO YYYY-MM-DD) of
#: the document whose tax it is. It selects the output-VAT regime (section 5.8)
#: and is never an account-selecting key.
ISSUE_DATE_KEY: Final = "document_issued_on"
MAX_LINES: Final = 500
MAX_KEYS_PER_LINE: Final = 8
MAX_SEQUENCE_PARTS: Final = 8
MAX_TEXT: Final = 255


class ContractViolation(AccountingError):
    """A payload does not conform to ``accounting.posting.consequence.v1``.

    ``violations`` is a tuple of ``(json_path, code)`` pairs; no payload value
    is echoed back.
    """

    def __init__(self, violations: Sequence[tuple[str, str]]) -> None:
        self.violations = tuple(violations)
        super().__init__(
            "posting consequence violates "
            + SCHEMA_ID_V1
            + ": "
            + ", ".join(f"{path}:{code}" for path, code in self.violations)
        )


class Disposition(enum.StrEnum):
    POST = "post"
    NO_POSTING = "no_posting"
    OPENING = "opening"


class IntakeState(enum.StrEnum):
    """Intake row states (``ac_0005``). ``posted``, ``no_posting`` and
    ``refused`` are terminal."""

    RECEIVED = "received"
    POSTED = "posted"
    NO_POSTING = "no_posting"
    WAITING = "waiting"
    REFUSED = "refused"


class WaitingReason(enum.StrEnum):
    ACCOUNT_UNMAPPED = "account_unmapped"
    PERIOD_NOT_OPEN = "period_not_open"
    PREDECESSOR_PENDING = "predecessor_pending"
    SOURCE_WINDOW_OPEN = "source_window_open"
    FX_UNSUPPORTED = "fx_unsupported"  # design section 4 (functional currency only)
    OPENING_SEAL_PENDING = "opening_seal_pending"


class RefusalReason(enum.StrEnum):
    INTEGRITY_DIGEST_CONFLICT = "integrity_digest_conflict"
    UNBALANCED = "unbalanced"
    UNDECLARED_ROLE = "undeclared_role"
    OPENING_AFTER_SEAL = "opening_after_seal"
    PREDECESSOR_UNPOSTED = "predecessor_unposted"
    ROLE_KEY_MISMATCH = "role_key_mismatch"
    NEGATION_MISMATCH = "negation_mismatch"
    CURRENCY_INCONSISTENT = "currency_inconsistent"


class WindowState(enum.StrEnum):
    OPEN = "open"
    RECONCILED = "reconciled"
    MISMATCH = "mismatch"


TERMINAL_STATES: Final = frozenset(
    {IntakeState.POSTED, IntakeState.NO_POSTING, IntakeState.REFUSED}
)


# --------------------------------------------------------------------------
# Typed message
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConsequenceSource:
    """The producer's identity for the fact; equals the journal ``SourceIdentity``."""

    owner: str
    document_kind: str
    document_id: str
    version: str
    fingerprint: str

    def to_payload(self) -> dict[str, str]:
        return {
            "owner": self.owner,
            "document_kind": self.document_kind,
            "document_id": self.document_id,
            "version": self.version,
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class ConsequenceLine:
    """One role line. ``amount`` is signed, debit-positive, in integer minor units."""

    role: str
    keys: tuple[tuple[str, str], ...]
    amount: int
    memo_code: str | None = None

    def key_map(self) -> dict[str, str]:
        return dict(self.keys)


class OpeningAdmission(enum.StrEnum):
    PRE_SEAL = "pre_seal"
    POST_SEAL = "post_seal"
    HELD_RELEASE = "held_release"


@dataclass(frozen=True, slots=True)
class OpeningInfo:
    window_ref: str
    admission: OpeningAdmission


@dataclass(frozen=True, slots=True)
class PostingConsequenceV1:
    source: ConsequenceSource
    partition_key: str
    sequence: tuple[str, ...]
    occurred_at: datetime
    committed_at: datetime
    currency: str
    minor_units: int
    exchange_rate: Decimal
    disposition: Disposition
    reason_code: str | None
    lines: tuple[ConsequenceLine, ...]
    reverses: ConsequenceSource | None = None
    exact_negation: bool = False
    opening: OpeningInfo | None = None
    digest: str = field(default="")
    schema: str = SCHEMA_ID_V1

    # ---- serialisation ----------------------------------------------------

    def to_payload(self, *, include_digest: bool = True) -> dict[str, Any]:
        """The wire form. ``digest`` is recomputed, never trusted from ``self``."""
        payload = _canonical_document(self)
        if include_digest:
            payload["digest"] = digest_of_document(payload)
        return payload

    def compute_digest(self) -> str:
        return digest_of_document(_canonical_document(self))

    def with_digest(self) -> PostingConsequenceV1:
        return PostingConsequenceV1(
            **{**_fields(self), "digest": self.compute_digest()}
        )

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> PostingConsequenceV1:
        """Strictly parse a wire payload; raises ``ContractViolation``.

        Unknown fields are refused, every instant must carry an offset, the
        supplied ``digest`` must equal the recomputed one, and the structural
        rules of the schema are enforced. Whether the lines *balance*, whether
        each role is *declared* and whether the opening is before the seal are
        intake decisions (recorded as refused rows by A2), not wire-shape
        faults; use ``unbalanced_by`` and the role catalogue for those.
        """
        violations = validate_payload(payload)
        if violations:
            raise ContractViolation(violations)
        message = _build(payload)
        if message.compute_digest() != payload["digest"]:
            raise ContractViolation([("$.digest", "digest_mismatch")])
        return message

    # ---- integrity helpers (intake rules; no I/O) ---------------------------

    def unbalanced_by(self) -> int:
        """Signed sum of the line amounts; ``0`` means the lines balance."""
        return sum(line.amount for line in self.lines)

    def business_date_in(self, timezone: Any) -> date:
        """``occurred_at`` as a calendar date in ``timezone`` (a ``tzinfo``)."""
        return self.occurred_at.astimezone(timezone).date()


def _fields(message: PostingConsequenceV1) -> dict[str, Any]:
    return {name: getattr(message, name) for name in message.__dataclass_fields__}


# --------------------------------------------------------------------------
# Canonicalisation and digest
# --------------------------------------------------------------------------


def canonical_instant(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ContractViolation([("$", "naive_instant")])
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def canonical_decimal(value: Decimal) -> str:
    if not value.is_finite():
        raise ContractViolation([("$", "non_finite_decimal")])
    if value.is_zero():
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _canonical_source(source: ConsequenceSource) -> dict[str, str]:
    return source.to_payload()


def _canonical_document(message: PostingConsequenceV1) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema": message.schema,
        "source": _canonical_source(message.source),
        "partition_key": message.partition_key,
        "sequence": list(message.sequence),
        "occurred_at": canonical_instant(message.occurred_at),
        "committed_at": canonical_instant(message.committed_at),
        "currency": message.currency,
        "minor_units": message.minor_units,
        "exchange_rate": canonical_decimal(message.exchange_rate),
        "disposition": message.disposition.value,
        "reason_code": message.reason_code,
        "lines": [
            {
                "role": line.role,
                "keys": [[name, value] for name, value in sorted(line.keys)],
                "amount": line.amount,
                "memo_code": line.memo_code,
            }
            for line in message.lines
        ],
        "reverses": (
            None if message.reverses is None else _canonical_source(message.reverses)
        ),
        "exact_negation": message.exact_negation,
        "opening": (
            None
            if message.opening is None
            else {
                "window_ref": message.opening.window_ref,
                "admission": message.opening.admission.value,
            }
        ),
    }
    return document


def canonical_json_bytes(document: object) -> bytes:
    return json.dumps(
        document,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def digest_of_document(document: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of ``document`` without its ``digest``."""
    body = {k: v for k, v in document.items() if k != "digest"}
    return hashlib.sha256(canonical_json_bytes(body)).hexdigest()


# --------------------------------------------------------------------------
# Validation of the wire form (stdlib only; mirrors the published schema)
# --------------------------------------------------------------------------

_TOP_FIELDS: Final = (
    "schema",
    "source",
    "partition_key",
    "sequence",
    "occurred_at",
    "committed_at",
    "currency",
    "minor_units",
    "exchange_rate",
    "disposition",
    "reason_code",
    "lines",
    "reverses",
    "exact_negation",
    "opening",
    "digest",
)
_SOURCE_FIELDS: Final = (
    "owner",
    "document_kind",
    "document_id",
    "version",
    "fingerprint",
)
_LINE_FIELDS: Final = ("role", "keys", "amount", "memo_code")
_OPENING_FIELDS: Final = ("window_ref", "admission")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text_ok(value: object, *, maximum: int = MAX_TEXT) -> bool:
    if not (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and value == value.strip()
        and "\x00" not in value
    ):
        return False
    try:
        value.encode("utf-8")  # a lone surrogate cannot be digested
    except UnicodeEncodeError:
        return False
    return True


def _instant_ok(value: object) -> bool:
    if not isinstance(value, str) or _INSTANT.fullmatch(value) is None:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        parsed.astimezone(UTC)  # year 1 with a positive offset overflows
    except (ValueError, OverflowError):
        return False
    return True


def _check_source(
    value: object, path: str, out: list[tuple[str, str]], *, allow_null: bool
) -> None:
    if value is None and allow_null:
        return
    if not isinstance(value, Mapping):
        out.append((path, "not_an_object"))
        return
    _fields_exact(value, _SOURCE_FIELDS, path, out)
    for name in ("owner", "document_kind", "document_id", "version"):
        if name in value and not _text_ok(
            value[name], maximum=255 if name == "document_id" else 120
        ):
            out.append((f"{path}.{name}", "invalid_text"))
    fingerprint = value.get("fingerprint")
    if "fingerprint" in value and (
        not isinstance(fingerprint, str) or _HEX64.fullmatch(fingerprint) is None
    ):
        out.append((f"{path}.fingerprint", "invalid_sha256"))


def _fields_exact(
    value: Mapping[str, Any],
    allowed: Sequence[str],
    path: str,
    out: list[tuple[str, str]],
) -> None:
    for name in value:
        if name not in allowed:
            # Never echo a caller-chosen field name.
            out.append((f"{path}.<unknown>", "unknown_field"))
    for name in allowed:
        if name not in value:
            out.append((f"{path}.{name}", "missing_field"))


def validate_payload(payload: object) -> list[tuple[str, str]]:
    """Structural violations of the wire form, as ``(path, code)`` pairs.

    Never raises and never echoes a value. An empty list means the payload is
    well-formed (the digest is checked separately by ``from_payload``).
    """
    try:
        return _validate_payload(payload)
    except Exception:
        return [("$", "invalid_payload")]


def _validate_payload(payload: object) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not isinstance(payload, Mapping):
        return [("$", "not_an_object")]
    _fields_exact(payload, _TOP_FIELDS, "$", out)
    if out and any(code == "missing_field" for _, code in out):
        # Do not cascade type checks over absent fields.
        pass
    if "schema" in payload and payload["schema"] != SCHEMA_ID_V1:
        out.append(("$.schema", "unsupported_schema"))
    if "source" in payload:
        _check_source(payload["source"], "$.source", out, allow_null=False)
    if "reverses" in payload:
        _check_source(payload["reverses"], "$.reverses", out, allow_null=True)
    if "partition_key" in payload and not _text_ok(payload["partition_key"]):
        out.append(("$.partition_key", "invalid_text"))
    if "sequence" in payload:
        sequence = payload["sequence"]
        if (
            not isinstance(sequence, list)
            or not 1 <= len(sequence) <= MAX_SEQUENCE_PARTS
            or not all(_text_ok(part) for part in sequence)
        ):
            out.append(("$.sequence", "invalid_sequence"))
    for name in ("occurred_at", "committed_at"):
        if name in payload and not _instant_ok(payload[name]):
            out.append((f"$.{name}", "invalid_instant"))
    if "currency" in payload and (
        not isinstance(payload["currency"], str)
        or _CURRENCY.fullmatch(payload["currency"]) is None
    ):
        out.append(("$.currency", "invalid_currency"))
    if "minor_units" in payload and not (
        _is_int(payload["minor_units"]) and 0 <= payload["minor_units"] <= 6
    ):
        out.append(("$.minor_units", "invalid_minor_units"))
    if "exchange_rate" in payload and (
        not isinstance(payload["exchange_rate"], str)
        or _DECIMAL.fullmatch(payload["exchange_rate"]) is None
        or Decimal(payload["exchange_rate"]) <= 0
    ):
        out.append(("$.exchange_rate", "invalid_exchange_rate"))
    disposition = payload.get("disposition")
    if "disposition" in payload and (
        not isinstance(disposition, str)
        or disposition not in {d.value for d in Disposition}
    ):
        out.append(("$.disposition", "invalid_disposition"))
        disposition = None
    reason = payload.get("reason_code")
    if "reason_code" in payload:
        if reason is not None and (
            not isinstance(reason, str) or _CODE.fullmatch(reason) is None
        ):
            out.append(("$.reason_code", "invalid_reason_code"))
        if disposition == "no_posting" and reason is None:
            out.append(("$.reason_code", "reason_required"))
        if disposition in {"post", "opening"} and reason is not None:
            out.append(("$.reason_code", "reason_forbidden"))
    if "lines" in payload:
        _check_lines(payload["lines"], out)
        lines = payload["lines"]
        if isinstance(lines, list):
            if not lines and (
                disposition == "opening"
                or (disposition == "post" and payload.get("exact_negation") is not True)
            ):
                out.append(("$.lines", "lines_required"))
            if disposition == "no_posting" and lines:
                out.append(("$.lines", "lines_forbidden"))
    if "exact_negation" in payload:
        if not isinstance(payload["exact_negation"], bool):
            out.append(("$.exact_negation", "not_a_boolean"))
        elif payload["exact_negation"] and payload.get("reverses") is None:
            out.append(("$.exact_negation", "requires_reverses"))
    if "opening" in payload:
        opening = payload["opening"]
        if opening is not None:
            if not isinstance(opening, Mapping):
                out.append(("$.opening", "not_an_object"))
            else:
                _fields_exact(opening, _OPENING_FIELDS, "$.opening", out)
                if "window_ref" in opening and not _text_ok(opening["window_ref"]):
                    out.append(("$.opening.window_ref", "invalid_text"))
                if "admission" in opening and (
                    not isinstance(opening["admission"], str)
                    or opening["admission"] not in {a.value for a in OpeningAdmission}
                ):
                    out.append(("$.opening.admission", "invalid_admission"))
        if disposition == "opening" and opening is None:
            out.append(("$.opening", "requires_opening"))
        if disposition in {"post", "no_posting"} and opening is not None:
            out.append(("$.opening", "opening_forbidden"))
    if "digest" in payload and (
        not isinstance(payload["digest"], str)
        or _HEX64.fullmatch(payload["digest"]) is None
    ):
        out.append(("$.digest", "invalid_sha256"))
    return out


def _check_lines(lines: object, out: list[tuple[str, str]]) -> None:
    if not isinstance(lines, list) or len(lines) > MAX_LINES:
        out.append(("$.lines", "invalid_lines"))
        return
    for index, line in enumerate(lines):
        path = f"$.lines[{index}]"
        if not isinstance(line, Mapping):
            out.append((path, "not_an_object"))
            continue
        _fields_exact(line, _LINE_FIELDS, path, out)
        role = line.get("role")
        if "role" in line and (
            not isinstance(role, str) or _ROLE.fullmatch(role) is None
        ):
            out.append((f"{path}.role", "invalid_role"))
        if "amount" in line:
            amount = line["amount"]
            if not _is_int(amount) or abs(amount) > MAX_AMOUNT:
                out.append((f"{path}.amount", "amount_not_integer_minor_units"))
            elif amount == 0:
                out.append((f"{path}.amount", "amount_zero"))
        memo = line.get("memo_code")
        if (
            "memo_code" in line
            and memo is not None
            and (not isinstance(memo, str) or _CODE.fullmatch(memo) is None)
        ):
            out.append((f"{path}.memo_code", "invalid_memo_code"))
        keys = line.get("keys")
        if "keys" in line:
            if not isinstance(keys, list) or len(keys) > MAX_KEYS_PER_LINE:
                out.append((f"{path}.keys", "invalid_keys"))
                continue
            names: set[str] = set()
            for k, pair in enumerate(keys):
                kp = f"{path}.keys[{k}]"
                if (
                    not isinstance(pair, list)
                    or len(pair) != 2
                    or not isinstance(pair[0], str)
                    or _KEY_NAME.fullmatch(pair[0]) is None
                    or not _text_ok(pair[1])
                ):
                    out.append((kp, "invalid_key_pair"))
                    continue
                if pair[0] in names:
                    out.append((kp, "duplicate_key_name"))
                names.add(pair[0])


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _source(value: Mapping[str, Any]) -> ConsequenceSource:
    return ConsequenceSource(
        owner=value["owner"],
        document_kind=value["document_kind"],
        document_id=value["document_id"],
        version=value["version"],
        fingerprint=value["fingerprint"],
    )


def _build(payload: Mapping[str, Any]) -> PostingConsequenceV1:
    try:
        rate = Decimal(payload["exchange_rate"])
    except InvalidOperation as exc:  # pragma: no cover - validate_payload guards
        raise ContractViolation([("$.exchange_rate", "invalid_exchange_rate")]) from exc
    opening = payload["opening"]
    reverses = payload["reverses"]
    return PostingConsequenceV1(
        schema=payload["schema"],
        source=_source(payload["source"]),
        partition_key=payload["partition_key"],
        sequence=tuple(payload["sequence"]),
        occurred_at=_instant(payload["occurred_at"]),
        committed_at=_instant(payload["committed_at"]),
        currency=payload["currency"],
        minor_units=payload["minor_units"],
        exchange_rate=rate,
        disposition=Disposition(payload["disposition"]),
        reason_code=payload["reason_code"],
        lines=tuple(
            ConsequenceLine(
                role=line["role"],
                keys=tuple(sorted((k[0], k[1]) for k in line["keys"])),
                amount=line["amount"],
                memo_code=line["memo_code"],
            )
            for line in payload["lines"]
        ),
        reverses=None if reverses is None else _source(reverses),
        exact_negation=payload["exact_negation"],
        opening=(
            None
            if opening is None
            else OpeningInfo(
                window_ref=opening["window_ref"],
                admission=OpeningAdmission(opening["admission"]),
            )
        ),
        digest=payload["digest"],
    )


def seal_payload(logical: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a digest-less logical payload and return its canonical wire form
    with the computed ``digest`` (test and conformance-kit helper)."""
    probe = {**logical, "digest": "0" * 64}
    violations = validate_payload(probe)
    if violations:
        raise ContractViolation(violations)
    return _build(probe).to_payload()


# --------------------------------------------------------------------------
# Published JSON schema and its pinned digest
# --------------------------------------------------------------------------


def _source_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(_SOURCE_FIELDS),
        "properties": {
            "owner": {"type": "string", "minLength": 1, "maxLength": 120},
            "document_kind": {"type": "string", "minLength": 1, "maxLength": 120},
            "document_id": {"type": "string", "minLength": 1, "maxLength": 255},
            "version": {"type": "string", "minLength": 1, "maxLength": 120},
            "fingerprint": {"type": "string", "pattern": _HEX64.pattern},
        },
    }


def consequence_schema_v1() -> dict[str, Any]:
    """The published JSON Schema (draft 2020-12) of ``PostingConsequenceV1``.

    The schema states the wire *shape*. The digest rule is stated in this
    module's docstring and proved by the conformance vectors; JSON Schema cannot
    express it.
    """
    text = {"type": "string", "minLength": 1, "maxLength": MAX_TEXT}
    instant = {"type": "string", "pattern": _INSTANT.pattern}
    code = {"type": "string", "pattern": _CODE.pattern}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID_V1,
        "title": "PostingConsequenceV1",
        "type": "object",
        "additionalProperties": False,
        "required": list(_TOP_FIELDS),
        "properties": {
            "schema": {"const": SCHEMA_ID_V1},
            "source": _source_schema(),
            "partition_key": text,
            "sequence": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_SEQUENCE_PARTS,
                "items": text,
            },
            "occurred_at": instant,
            "committed_at": instant,
            "currency": {"type": "string", "pattern": _CURRENCY.pattern},
            "minor_units": {"type": "integer", "minimum": 0, "maximum": 6},
            "exchange_rate": {"type": "string", "pattern": _DECIMAL.pattern},
            "disposition": {"enum": [d.value for d in Disposition]},
            "reason_code": {"oneOf": [{"type": "null"}, code]},
            "lines": {
                "type": "array",
                "maxItems": MAX_LINES,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(_LINE_FIELDS),
                    "properties": {
                        "role": {"type": "string", "pattern": _ROLE.pattern},
                        "keys": {
                            "description": (
                                "[name, value] pairs; names must be unique "
                                "(not expressible in JSON Schema; the wire "
                                "validator and the digest rule enforce it)"
                            ),
                            "type": "array",
                            "maxItems": MAX_KEYS_PER_LINE,
                            "items": {
                                "type": "array",
                                "minItems": 2,
                                "maxItems": 2,
                                "prefixItems": [
                                    {"type": "string", "pattern": _KEY_NAME.pattern},
                                    text,
                                ],
                            },
                        },
                        "amount": {
                            "type": "integer",
                            "minimum": -MAX_AMOUNT,
                            "maximum": MAX_AMOUNT,
                            "not": {"const": 0},
                        },
                        "memo_code": {"oneOf": [{"type": "null"}, code]},
                    },
                },
            },
            "reverses": {"oneOf": [{"type": "null"}, _source_schema()]},
            "exact_negation": {"type": "boolean"},
            "opening": {
                "oneOf": [
                    {"type": "null"},
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": list(_OPENING_FIELDS),
                        "properties": {
                            "window_ref": text,
                            "admission": {"enum": [a.value for a in OpeningAdmission]},
                        },
                    },
                ]
            },
            "digest": {"type": "string", "pattern": _HEX64.pattern},
        },
        "allOf": [
            {
                "if": {"properties": {"disposition": {"const": "post"}}},
                "then": {
                    "properties": {
                        "reason_code": {"type": "null"},
                        "opening": {"type": "null"},
                    }
                },
            },
            {
                "if": {
                    "properties": {
                        "disposition": {"const": "post"},
                        "exact_negation": {"const": False},
                    }
                },
                "then": {"properties": {"lines": {"minItems": 1}}},
            },
            {
                "if": {"properties": {"disposition": {"const": "no_posting"}}},
                "then": {
                    "properties": {
                        "reason_code": {"type": "string"},
                        "lines": {"maxItems": 0},
                        "opening": {"type": "null"},
                    }
                },
            },
            {
                "if": {"properties": {"disposition": {"const": "opening"}}},
                "then": {
                    "properties": {
                        "reason_code": {"type": "null"},
                        "lines": {"minItems": 1},
                        "opening": {"type": "object"},
                    }
                },
            },
            {
                "if": {"properties": {"exact_negation": {"const": True}}},
                "then": {"properties": {"reverses": {"type": "object"}}},
            },
        ],
    }


def schema_digest(schema: Mapping[str, Any] | None = None) -> str:
    """SHA-256 (hex) of the canonical JSON of the published schema."""
    document = consequence_schema_v1() if schema is None else schema
    return hashlib.sha256(canonical_json_bytes(document)).hexdigest()


#: The pinned digest of ``consequence_schema_v1()``. A producer pins THIS value
#: in its own repository and its conformance test fails when accounting's
#: published schema no longer hashes to it. A change to the schema is a new
#: schema version (``.v2``), never an edit of this constant.
SCHEMA_DIGEST_V1: Final = (
    "7b7c31ba7752db9a68fac59fed618a58d2efda1cbbea89d426189d5b556fdcf0"
)


# --------------------------------------------------------------------------
# Summary chain (window and opening-seal summaries)
# --------------------------------------------------------------------------

CHAIN_SEED: Final = "0" * 64


def summary_chain_digest(items: Iterable[tuple[str, str, str]]) -> str:
    """The chained digest of a producer summary (stdlib only).

    ``items`` are ``(document_id, version, fingerprint)`` in the caller's order,
    which MUST be the consequences' ``sequence`` order (use ``sequence_ordered``).
    ``h = "0" * 64`` and, for each item, ``h = sha256(canonical_json_bytes([h,
    document_id, version, fingerprint])).hexdigest()``; the final ``h`` is the
    digest (the seed for an empty set). Order is significant. The JSON array
    keeps the encoding unambiguous even when a value contains a separator.
    """
    h = CHAIN_SEED
    for document_id, version, fingerprint in items:
        h = hashlib.sha256(
            canonical_json_bytes([h, document_id, version, fingerprint])
        ).hexdigest()
    return h


def sequence_ordered(
    rows: Iterable[tuple[Sequence[str], str, str, str]],
) -> list[tuple[str, str, str]]:
    """``(sequence, document_id, version, fingerprint)`` rows as chain items,
    ordered by ``sequence`` element by element by code point."""
    return [
        (document_id, version, fingerprint)
        for _sequence, document_id, version, fingerprint in sorted(
            rows, key=lambda row: list(row[0])
        )
    ]


# --------------------------------------------------------------------------
# Intake surface (Protocol only; A2 implements it)
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntakeResult:
    """What ``receive`` reports: the row state after this call, never an error
    for a *waiting* or *refused* consequence (those are recorded states)."""

    state: IntakeState
    owner: str
    document_kind: str
    document_id: str
    version: str
    consequence_digest: str
    journal_id: UUID | None = None
    waiting_reason: WaitingReason | None = None
    refusal_reason: RefusalReason | None = None
    replay: bool = False


@dataclass(frozen=True, slots=True)
class PreviewLine:
    account_id: UUID | None
    account_code: str | None
    debit: Decimal
    credit: Decimal
    role: str
    keys: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class PreviewJournal:
    """A journal that *would* be posted. No row is written to produce it."""

    state: IntakeState
    entry_date: date | None
    posting_date: date | None
    lines: tuple[PreviewLine, ...]
    waiting_reason: WaitingReason | None = None
    refusal_reason: RefusalReason | None = None
    approval_reference: str | None = None
    transfer_suppressed: int = 0


@dataclass(frozen=True, slots=True)
class IntakeStatus:
    owner: str
    counts_by_state: Mapping[str, int]
    oldest_non_terminal_business_date: date | None


@dataclass(frozen=True, slots=True)
class WindowSummary:
    """The producer's summary of one UTC day: count plus chained digest of
    (fact id, version, digest), by ``summary_chain_digest``."""

    window_date: date
    count: int
    chained_digest: str


@dataclass(frozen=True, slots=True)
class OpeningSealSummary:
    """The producer's statement that an opening window is sealed: the real seal
    instant (informational) plus the count and chained digest of the window's
    ``pre_seal`` consequences, by ``summary_chain_digest``. The producer states
    every field: the seal row, which of its stored consequences were ``pre_seal``
    for the window, and their count and chain are producer knowledge, so accounting
    never derives the summary from its own rows (it checks it against them)."""

    window_ref: str
    sealed_at: datetime
    pre_seal_count: int
    chained_digest: str
    #: Partition keys (ascending, unique) the seal listed as held; a
    #: ``held_release`` consequence is covered by the seal only if its
    #: ``partition_key`` is in this tuple.
    held_partition_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        keys = tuple(self.held_partition_keys)
        if list(keys) != sorted(set(keys)):
            raise ValueError("held_partition_keys must be ascending and unique")
        object.__setattr__(self, "held_partition_keys", keys)


@runtime_checkable
class OpeningSealSummaryLike(Protocol):
    """What the intake needs from a seal summary; any frozen value with these
    read-only attributes satisfies it (``OpeningSealSummary`` is accounting's
    own concrete one). Satisfying the shape is not trusted: the intake validates."""

    @property
    def window_ref(self) -> str: ...

    @property
    def sealed_at(self) -> datetime: ...  # aware

    @property
    def pre_seal_count(self) -> int: ...

    @property
    def chained_digest(self) -> str: ...  # 64 lowercase hex

    @property
    def held_partition_keys(self) -> tuple[str, ...]: ...  # ascending, unique


@runtime_checkable
class OpeningSealSource(Protocol):
    """Per-owner read port the composition registers (the producer's own
    ``summarize_opening_seal``). ``None`` while the window is unsealed or is not
    the producer's window. A plain function with this signature satisfies it."""

    def __call__(
        self, db: Session, scope: TenantScope, *, window_ref: str
    ) -> OpeningSealSummaryLike | None: ...


@runtime_checkable
class PostingIntake(Protocol):
    """The accounting public intake surface (implemented by A2)."""

    def receive(
        self, db: Session, scope: TenantScope, payload: Mapping[str, Any]
    ) -> IntakeResult: ...

    def retry_due(self, db: Session, scope: TenantScope) -> int: ...

    def preview(
        self, db: Session, scope: TenantScope, payload: Mapping[str, Any]
    ) -> PreviewJournal: ...

    def intake_status(
        self, db: Session, scope: TenantScope, *, owner: str
    ) -> IntakeStatus: ...

    def reconcile_window(
        self, db: Session, scope: TenantScope, *, owner: str, summary: WindowSummary
    ) -> WindowState: ...

    def record_opening_seal(
        self,
        db: Session,
        scope: TenantScope,
        *,
        owner: str,
        seal: OpeningSealSummaryLike,
    ) -> WindowState: ...


__all__ = [
    "CHAIN_SEED",
    "ISSUE_DATE_KEY",
    "MAX_AMOUNT",
    "MAX_KEYS_PER_LINE",
    "MAX_LINES",
    "SCHEMA_DIGEST_V1",
    "SCHEMA_ID_V1",
    "TERMINAL_STATES",
    "ConsequenceLine",
    "ConsequenceSource",
    "ContractViolation",
    "Disposition",
    "IntakeResult",
    "IntakeState",
    "IntakeStatus",
    "OpeningAdmission",
    "OpeningInfo",
    "OpeningSealSource",
    "OpeningSealSummary",
    "OpeningSealSummaryLike",
    "PostingConsequenceV1",
    "PostingIntake",
    "PreviewJournal",
    "PreviewLine",
    "RefusalReason",
    "WaitingReason",
    "WindowState",
    "WindowSummary",
    "canonical_decimal",
    "canonical_instant",
    "canonical_json_bytes",
    "consequence_schema_v1",
    "digest_of_document",
    "schema_digest",
    "seal_payload",
    "sequence_ordered",
    "summary_chain_digest",
    "validate_payload",
]

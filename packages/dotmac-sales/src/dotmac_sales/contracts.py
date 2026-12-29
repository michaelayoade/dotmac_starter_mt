"""Product-neutral contracts for sales through accepted Quote handoff."""

from __future__ import annotations

import enum
import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from decimal import Decimal
from itertools import pairwise
from types import MappingProxyType
from typing import Final, Protocol
from uuid import UUID

ACCEPTED_QUOTE_DIGEST_DOMAIN_V2: Final = "dotmac.sales.accepted-quote.v2"

# Every reason InvalidAcceptedQuotePayload can carry. A fixed, public vocabulary
# so a consumer can map each reason to a disposition and compare it across the
# wire. Values are the stable machine-readable tokens; never rename one.
REASON_INVALID_PAYLOAD_SHAPE: Final = "invalid_payload_shape"
REASON_EXPECTED_STRING: Final = "expected_string"
REASON_UNSUPPORTED_SCHEMA_VERSION: Final = "unsupported_schema_version"
REASON_INVALID_ACCEPTED_AT: Final = "invalid_accepted_at"
REASON_NONCANONICAL_ACCEPTED_AT: Final = "noncanonical_accepted_at"
REASON_INVALID_LINES: Final = "invalid_lines"
REASON_INVALID_LINE_POSITION: Final = "invalid_line_position"
REASON_AMBIGUOUS_LINE_IDENTITY_OR_ORDER: Final = "ambiguous_line_identity_or_order"
REASON_INVALID_SNAPSHOT_DIGEST: Final = "invalid_snapshot_digest"
REASON_DIGEST_MISMATCH: Final = "accepted_quote_digest_mismatch"
REASON_INVALID_UUID: Final = "invalid_uuid"
REASON_NONCANONICAL_UUID: Final = "noncanonical_uuid"
REASON_INVALID_DECIMAL_STRING: Final = "invalid_decimal_string"
REASON_INVALID_CURRENCY: Final = "invalid_currency"
REASON_NON_CONTIGUOUS_LINE_POSITIONS: Final = "non_contiguous_line_positions"
REASON_INVALID_MONEY_SCALE: Final = "invalid_money_scale"
REASON_NEGATIVE_AMOUNT: Final = "negative_amount"
REASON_INVALID_QUANTITY: Final = "invalid_quantity"
REASON_SUBTOTAL_MISMATCH: Final = "subtotal_mismatch"
REASON_DISCOUNT_TOTAL_MISMATCH: Final = "discount_total_mismatch"
REASON_TAX_TOTAL_MISMATCH: Final = "tax_total_mismatch"
REASON_LINE_AMOUNT_MISMATCH: Final = "line_amount_mismatch"
REASON_LINE_TOTAL_MISMATCH: Final = "line_total_mismatch"

ACCEPTED_QUOTE_PAYLOAD_REASONS: Final[frozenset[str]] = frozenset(
    {
        REASON_INVALID_PAYLOAD_SHAPE,
        REASON_EXPECTED_STRING,
        REASON_UNSUPPORTED_SCHEMA_VERSION,
        REASON_INVALID_ACCEPTED_AT,
        REASON_NONCANONICAL_ACCEPTED_AT,
        REASON_INVALID_LINES,
        REASON_INVALID_LINE_POSITION,
        REASON_AMBIGUOUS_LINE_IDENTITY_OR_ORDER,
        REASON_INVALID_SNAPSHOT_DIGEST,
        REASON_DIGEST_MISMATCH,
        REASON_INVALID_UUID,
        REASON_NONCANONICAL_UUID,
        REASON_INVALID_DECIMAL_STRING,
        REASON_INVALID_CURRENCY,
        REASON_NON_CONTIGUOUS_LINE_POSITIONS,
        REASON_INVALID_MONEY_SCALE,
        REASON_NEGATIVE_AMOUNT,
        REASON_INVALID_QUANTITY,
        REASON_SUBTOTAL_MISMATCH,
        REASON_DISCOUNT_TOTAL_MISMATCH,
        REASON_TAX_TOTAL_MISMATCH,
        REASON_LINE_AMOUNT_MISMATCH,
        REASON_LINE_TOTAL_MISMATCH,
    }
)

_MONEY_SCALE: Final = re.compile(r"-?[0-9]+\.[0-9]{2}")


class LeadStatus(enum.StrEnum):
    NEW = "new"
    CONTACTED = "contacted"
    QUALIFIED = "qualified"
    PROPOSAL = "proposal"
    NEGOTIATION = "negotiation"
    WON = "won"
    LOST = "lost"


class LineKind(enum.StrEnum):
    INSTALLATION = "installation"
    RUNNING_SERVICE = "running_service"
    ADD_ON = "add_on"
    #: A charge with nothing to deliver.
    FEE = "fee"
    OTHER = "other"


class HowAgreed(enum.StrEnum):
    PHONE = "phone"
    EMAIL = "email"
    SIGNED_PAPER = "signed_paper"
    IN_PERSON = "in_person"
    #: By the customer themselves, in the portal.
    ONLINE = "online"


class ChoiceOutcome(enum.StrEnum):
    """What became of a visitor's choice of a plan."""

    WAITING = "waiting"
    ORDERED = "ordered"
    PERSON = "person"
    REFUSED = "refused"


class QuoteStatus(enum.StrEnum):
    DRAFT = "draft"
    SENT = "sent"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    EXPIRED = "expired"


class DiscountType(enum.StrEnum):
    PERCENTAGE = "percentage"
    FIXED_AMOUNT = "fixed_amount"


class DiscountAction(enum.StrEnum):
    CREATED = "created"
    CHANGED = "changed"
    REMOVED = "removed"


class SalesError(Exception):
    """Base for typed refusals made by the sales owner."""

    code = "sales.error"


class SalesNotFound(SalesError):
    code = "sales.not_found"


class InvalidSalesTransition(SalesError):
    code = "sales.invalid_transition"


class AcceptedQuoteImmutable(SalesError):
    code = "sales.accepted_quote_immutable"


class SalesConflict(SalesError):
    code = "sales.conflict"


class AcceptedQuoteInvariantViolation(SalesConflict):
    """accept_quote refused: the stored Quote emits a payload the parser refuses."""

    code = "sales.accepted_quote_invariant_violation"

    def __init__(self, quote_id: object, reason: str, advice: str) -> None:
        super().__init__(f"Quote {quote_id} cannot be accepted ({reason}); {advice}")
        self.reason = reason


class AcceptedQuoteWithoutEvent(SalesConflict):
    """Accepted Quote with no stored accept_quote event/digest (imported history).

    Never synthesised or overwritten: only events emitted by accept_quote exist.
    """

    code = "sales.accepted_quote_without_event"
    reason = "accepted_quote_without_event"

    def __init__(self, quote_id: object) -> None:
        super().__init__(f"{self.reason}: Quote {quote_id}")


class InvalidAcceptedQuotePayload(SalesError, ValueError):
    """Malformed or changed accepted snapshot; no consumer effect is allowed."""

    code = "sales.accepted_quote_payload_invalid"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        # Stable machine-readable token; identical to str(exc).
        self.reason = reason


@dataclass(frozen=True, slots=True)
class SalesActorRef:
    kind: str
    opaque_id: str


@dataclass(frozen=True, slots=True)
class SalesActorSnapshot:
    ref: SalesActorRef
    label: str


@dataclass(frozen=True, slots=True)
class SalesSubjectRef:
    kind: str
    opaque_id: str
    version: str | None = None


@dataclass(frozen=True, slots=True)
class SalesSubjectSnapshot:
    ref: SalesSubjectRef
    label: str


class ActorPort(Protocol):
    def require_actor(
        self, *, tenant_id: UUID, actor: SalesActorRef
    ) -> SalesActorSnapshot: ...


class SubjectPort(Protocol):
    def require_subject(
        self, *, tenant_id: UUID, subject: SalesSubjectRef
    ) -> SalesSubjectSnapshot: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class OwnerOutputPort(Protocol):
    """Stage an owner-output event in the caller's transaction."""

    def stage(
        self,
        db: object,
        *,
        tenant_id: UUID,
        event_type: str,
        event_id: UUID,
        payload: Mapping[str, object],
        correlation_id: str | None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class CreatePipelineCommand:
    tenant_id: UUID
    name: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class CreateStageCommand:
    tenant_id: UUID
    pipeline_id: UUID
    name: str
    order_index: int
    default_probability: int = 0


@dataclass(frozen=True, slots=True)
class CreateLeadCommand:
    tenant_id: UUID
    subject: SalesSubjectRef
    title: str
    pipeline_id: UUID
    stage_id: UUID
    currency: str
    estimated_value: Decimal | None = None
    probability: int | None = None
    expected_close_date: datetime | None = None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class CaptureLeadOriginCommand:
    tenant_id: UUID
    lead_id: UUID
    capture_method: str
    source_kind: str
    source_ref: str
    source_interaction_id: str | None
    captured_at: datetime
    evidence: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class QuoteLineDraft:
    description: str
    quantity: Decimal
    unit_price: Decimal
    catalogue_ref: str | None = None
    pricing_snapshot_ref: str | None = None
    #: A ``LineKind``; empty on a line that was never given one.
    line_kind: str | None = None


@dataclass(frozen=True, slots=True)
class DiscountInput:
    discount_type: DiscountType
    value: Decimal
    reason: str


@dataclass(frozen=True, slots=True)
class AuthorQuoteCommand:
    tenant_id: UUID
    command_id: UUID
    quote_id: UUID
    actor: SalesActorRef
    #: One of ``lead_id`` and ``customer_id``.
    lead_id: UUID | None
    status: QuoteStatus
    currency: str
    lines: tuple[QuoteLineDraft, ...]
    discount: DiscountInput | None = None
    tax_rate: Decimal = Decimal("0")
    expires_at: datetime | None = None
    notes: str | None = None
    #: A quote for an existing customer, without a lead.
    customer_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ChangeQuoteDiscountCommand:
    tenant_id: UUID
    command_id: UUID
    quote_id: UUID
    actor: SalesActorRef
    expected_revision: int
    discount: DiscountInput | None


@dataclass(frozen=True, slots=True)
class AcceptQuoteCommand:
    tenant_id: UUID
    command_id: UUID
    quote_id: UUID
    actor: SalesActorRef
    correlation_id: str | None = None


@dataclass(frozen=True, slots=True)
class ChangeQuoteDiscountOutcome:
    quote_id: UUID
    revision: int
    discount_amount: Decimal
    total: Decimal


@dataclass(frozen=True, slots=True)
class AcceptedQuoteLineV1:
    line_id: UUID
    position: int
    description: str
    quantity: str
    unit_price: str
    gross_amount: str
    discount_amount: str
    tax_amount: str
    amount: str
    catalogue_ref: str | None
    pricing_snapshot_ref: str | None


@dataclass(frozen=True, slots=True)
class AcceptedQuoteHandoffV2:
    schema_version: int
    event_id: UUID
    tenant_id: UUID
    quote_id: UUID
    #: Empty for a quote made for an existing customer.
    lead_id: UUID | None
    accepted_at: datetime
    accepted_by: Mapping[str, str]
    sales_subject: Mapping[str, str | None]
    sales_subject_label: str
    currency: str
    subtotal: str
    discount_amount: str
    tax_total: str
    total: str
    lines: tuple[AcceptedQuoteLineV1, ...]
    accepted_snapshot_sha256: str

    def as_payload(self) -> dict[str, object]:
        # Preserve the field order/encodings while permitting immutable parsed
        # identity maps (dataclasses.asdict cannot deepcopy MappingProxyType).
        value = _json_value(
            {
                field.name: (
                    [asdict(line) for line in self.lines]
                    if field.name == "lines"
                    else getattr(self, field.name)
                )
                for field in fields(self)
            }
        )
        if not isinstance(value, dict):  # pragma: no cover - asdict is a mapping
            raise TypeError("AcceptedQuoteHandoffV2 did not encode as an object")
        return value

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> AcceptedQuoteHandoffV2:
        """Verify and decode the exact v2 owner output for either adopter.

        Decimal strings and opaque references are preserved, never rerated or
        normalized. The digest is integrity evidence, NOT sender authorization
        or tenant authorization; transport and consumer isolation still apply.
        Reject unknown/missing keys rather than accidentally digesting fields
        that the typed result discards. No unsafe verification bypass exists.
        """
        data = _payload_shape(payload, frozenset(field.name for field in fields(cls)))
        if type(data["schema_version"]) is not int or data["schema_version"] != 2:
            raise InvalidAcceptedQuotePayload(REASON_UNSUPPORTED_SCHEMA_VERSION)
        accepted_at_raw = _payload_string(data["accepted_at"])
        try:
            accepted_at = datetime.fromisoformat(accepted_at_raw)
        except ValueError as exc:
            raise InvalidAcceptedQuotePayload(REASON_INVALID_ACCEPTED_AT) from exc
        if (
            accepted_at.tzinfo is None
            or accepted_at.utcoffset() is None
            or str(accepted_at) != accepted_at_raw
        ):
            raise InvalidAcceptedQuotePayload(REASON_NONCANONICAL_ACCEPTED_AT)
        actor = _payload_shape(data["accepted_by"], frozenset({"kind", "opaque_id"}))
        subject = _payload_shape(
            data["sales_subject"], frozenset({"kind", "opaque_id", "version"})
        )
        accepted_by = MappingProxyType(
            {key: _payload_string(value) for key, value in actor.items()}
        )
        sales_subject = MappingProxyType(
            {
                "kind": _payload_string(subject["kind"]),
                "opaque_id": _payload_string(subject["opaque_id"]),
                "version": _payload_optional_string(subject["version"]),
            }
        )
        raw_lines = data["lines"]
        if not isinstance(raw_lines, list) or not raw_lines:
            raise InvalidAcceptedQuotePayload(REASON_INVALID_LINES)
        lines = []
        for raw in raw_lines:
            item = _payload_shape(
                raw, frozenset(field.name for field in fields(AcceptedQuoteLineV1))
            )
            position = item["position"]
            if type(position) is not int or position < 1:
                raise InvalidAcceptedQuotePayload(REASON_INVALID_LINE_POSITION)
            lines.append(
                AcceptedQuoteLineV1(
                    line_id=_payload_uuid(item["line_id"]),
                    position=position,
                    description=_payload_string(item["description"]),
                    quantity=_payload_decimal(item["quantity"]),
                    unit_price=_payload_decimal(item["unit_price"]),
                    gross_amount=_payload_decimal(item["gross_amount"]),
                    discount_amount=_payload_decimal(item["discount_amount"]),
                    tax_amount=_payload_decimal(item["tax_amount"]),
                    amount=_payload_decimal(item["amount"]),
                    catalogue_ref=_payload_optional_string(item["catalogue_ref"]),
                    pricing_snapshot_ref=_payload_optional_string(
                        item["pricing_snapshot_ref"]
                    ),
                )
            )
        if len({line.line_id for line in lines}) != len(lines) or any(
            a.position >= b.position for a, b in pairwise(lines)
        ):
            raise InvalidAcceptedQuotePayload(REASON_AMBIGUOUS_LINE_IDENTITY_OR_ORDER)
        digest = _payload_string(data["accepted_snapshot_sha256"])
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise InvalidAcceptedQuotePayload(REASON_INVALID_SNAPSHOT_DIGEST)
        handoff = cls(
            schema_version=2,
            event_id=_payload_uuid(data["event_id"]),
            tenant_id=_payload_uuid(data["tenant_id"]),
            quote_id=_payload_uuid(data["quote_id"]),
            lead_id=None if data["lead_id"] is None else _payload_uuid(data["lead_id"]),
            accepted_at=accepted_at,
            accepted_by=accepted_by,
            sales_subject=sales_subject,
            sales_subject_label=_payload_string(data["sales_subject_label"]),
            currency=_payload_string(data["currency"]),
            subtotal=_payload_decimal(data["subtotal"]),
            discount_amount=_payload_decimal(data["discount_amount"]),
            tax_total=_payload_decimal(data["tax_total"]),
            total=_payload_decimal(data["total"]),
            lines=tuple(lines),
            accepted_snapshot_sha256=digest,
        )
        # Re-encode the detached, typed snapshot; every accepted input has the
        # same wire spelling as its producer. Hashing this exact data prevents
        # mutable caller mappings from changing the verified object afterward.
        unsigned = handoff.as_payload()
        unsigned.pop("accepted_snapshot_sha256")
        expected = canonical_digest(unsigned, domain=ACCEPTED_QUOTE_DIGEST_DOMAIN_V2)
        if not hmac.compare_digest(digest, expected):
            raise InvalidAcceptedQuotePayload(REASON_DIGEST_MISMATCH)
        # Semantic invariants run only on a digest-verified snapshot, so a
        # tampered payload is always reported as a digest mismatch. These are
        # checks of the producer's own output; nothing is rerated or repaired.
        _verify_semantics(handoff)
        return handoff


@dataclass(frozen=True, slots=True)
class QuoteAcceptanceOutcome:
    quote_id: UUID
    event_id: UUID
    accepted_at: datetime
    accepted_snapshot_sha256: str
    replayed: bool


def _verify_semantics(handoff: AcceptedQuoteHandoffV2) -> None:
    if re.fullmatch(r"[A-Z]{3}", handoff.currency) is None:
        raise InvalidAcceptedQuotePayload(REASON_INVALID_CURRENCY)
    if [line.position for line in handoff.lines] != list(
        range(1, len(handoff.lines) + 1)
    ):
        raise InvalidAcceptedQuotePayload(REASON_NON_CONTIGUOUS_LINE_POSITIONS)
    root_money = (
        handoff.subtotal,
        handoff.discount_amount,
        handoff.tax_total,
        handoff.total,
    )
    line_money = [
        value
        for line in handoff.lines
        for value in (
            line.gross_amount,
            line.discount_amount,
            line.tax_amount,
            line.amount,
        )
    ]
    # Money fields carry exactly two decimals, as the producer emits them.
    # quantity and unit_price are not money amounts and keep any scale.
    if any(
        _MONEY_SCALE.fullmatch(value) is None for value in (*root_money, *line_money)
    ):
        raise InvalidAcceptedQuotePayload(REASON_INVALID_MONEY_SCALE)
    zero = Decimal("0")
    if (
        any(Decimal(value) < zero for value in root_money[:3])
        or any(Decimal(value) < zero for value in line_money)
        or any(Decimal(line.unit_price) < zero for line in handoff.lines)
    ):
        raise InvalidAcceptedQuotePayload(REASON_NEGATIVE_AMOUNT)
    if any(Decimal(line.quantity) <= zero for line in handoff.lines):
        raise InvalidAcceptedQuotePayload(REASON_INVALID_QUANTITY)
    gross = sum((Decimal(line.gross_amount) for line in handoff.lines), zero)
    discount = sum((Decimal(line.discount_amount) for line in handoff.lines), zero)
    tax = sum((Decimal(line.tax_amount) for line in handoff.lines), zero)
    amounts = sum((Decimal(line.amount) for line in handoff.lines), zero)
    if Decimal(handoff.subtotal) != gross:
        raise InvalidAcceptedQuotePayload(REASON_SUBTOTAL_MISMATCH)
    if Decimal(handoff.discount_amount) != discount:
        raise InvalidAcceptedQuotePayload(REASON_DISCOUNT_TOTAL_MISMATCH)
    if Decimal(handoff.tax_total) != tax:
        raise InvalidAcceptedQuotePayload(REASON_TAX_TOTAL_MISMATCH)
    for line in handoff.lines:
        expected = (
            Decimal(line.gross_amount)
            - Decimal(line.discount_amount)
            + Decimal(line.tax_amount)
        )
        if Decimal(line.amount) != expected:
            raise InvalidAcceptedQuotePayload(REASON_LINE_AMOUNT_MISMATCH)
    total = Decimal(handoff.total)
    root_total = gross - discount + tax
    if amounts != total or root_total != total:
        raise InvalidAcceptedQuotePayload(REASON_LINE_TOTAL_MISMATCH)


def _payload_shape(value: object, expected: frozenset[str]) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) != expected:
        raise InvalidAcceptedQuotePayload(REASON_INVALID_PAYLOAD_SHAPE)
    return dict(value)


def _payload_string(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidAcceptedQuotePayload(REASON_EXPECTED_STRING)
    return value


def _payload_optional_string(value: object) -> str | None:
    return None if value is None else _payload_string(value)


def _payload_uuid(value: object) -> UUID:
    raw = _payload_string(value)
    try:
        parsed = UUID(raw)
    except ValueError as exc:
        raise InvalidAcceptedQuotePayload(REASON_INVALID_UUID) from exc
    if str(parsed) != raw:
        raise InvalidAcceptedQuotePayload(REASON_NONCANONICAL_UUID)
    return parsed


def _payload_decimal(value: object) -> str:
    raw = _payload_string(value)
    # Existing producer uses format(value, "f"), never JSON numbers or
    # exponents. Keep scale and sign exactly; arithmetic belongs to Sales.
    if re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", raw) is None:
        raise InvalidAcceptedQuotePayload(REASON_INVALID_DECIMAL_STRING)
    return raw


def canonical_digest(value: object, *, domain: str) -> str:
    encoded = json.dumps(
        _json_value(value), sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(domain.encode() + b"\x00" + encoded).hexdigest()


def _json_value(value: object) -> object:
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, UUID | Decimal | datetime):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [_json_value(item) for item in value]
    return value


__all__ = [
    "ACCEPTED_QUOTE_DIGEST_DOMAIN_V2",
    "ACCEPTED_QUOTE_PAYLOAD_REASONS",
    "AcceptQuoteCommand",
    "AcceptedQuoteHandoffV2",
    "AcceptedQuoteImmutable",
    "AcceptedQuoteInvariantViolation",
    "AcceptedQuoteWithoutEvent",
    "AcceptedQuoteLineV1",
    "ActorPort",
    "AuthorQuoteCommand",
    "CaptureLeadOriginCommand",
    "ChangeQuoteDiscountCommand",
    "ChangeQuoteDiscountOutcome",
    "Clock",
    "CreateLeadCommand",
    "CreatePipelineCommand",
    "CreateStageCommand",
    "DiscountAction",
    "DiscountInput",
    "DiscountType",
    "HowAgreed",
    "InvalidAcceptedQuotePayload",
    "InvalidSalesTransition",
    "LeadStatus",
    "LineKind",
    "OwnerOutputPort",
    "QuoteAcceptanceOutcome",
    "QuoteLineDraft",
    "QuoteStatus",
    "SalesActorRef",
    "SalesActorSnapshot",
    "SalesConflict",
    "SalesError",
    "SalesNotFound",
    "SalesSubjectRef",
    "SalesSubjectSnapshot",
    "SubjectPort",
    "canonical_digest",
]

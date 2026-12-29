"""Sales lifecycle through the immutable accepted-Quote boundary."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol, cast
from uuid import UUID, uuid4, uuid5

import sqlalchemy as sa
from dotmac_customers import AddressUse, party_of
from dotmac_kernel.audit_record import acting
from dotmac_kernel.display import company_day
from dotmac_kernel.record_numbers import give_numbers
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales.contracts import (
    ACCEPTED_QUOTE_DIGEST_DOMAIN_V2,
    REASON_DISCOUNT_TOTAL_MISMATCH,
    REASON_EXPECTED_STRING,
    REASON_INVALID_ACCEPTED_AT,
    REASON_LINE_AMOUNT_MISMATCH,
    REASON_LINE_TOTAL_MISMATCH,
    REASON_NEGATIVE_AMOUNT,
    REASON_NONCANONICAL_ACCEPTED_AT,
    REASON_SUBTOTAL_MISMATCH,
    REASON_TAX_TOTAL_MISMATCH,
    AcceptedQuoteHandoffV2,
    AcceptedQuoteImmutable,
    AcceptedQuoteInvariantViolation,
    AcceptedQuoteLineV1,
    AcceptedQuoteWithoutEvent,
    AcceptQuoteCommand,
    ActorPort,
    AuthorQuoteCommand,
    CaptureLeadOriginCommand,
    ChangeQuoteDiscountCommand,
    ChangeQuoteDiscountOutcome,
    Clock,
    CreateLeadCommand,
    CreatePipelineCommand,
    CreateStageCommand,
    DiscountAction,
    DiscountInput,
    DiscountType,
    InvalidAcceptedQuotePayload,
    InvalidSalesTransition,
    LeadStatus,
    LineKind,
    OwnerOutputPort,
    QuoteAcceptanceOutcome,
    QuoteLineDraft,
    QuoteStatus,
    SalesActorSnapshot,
    SalesConflict,
    SalesNotFound,
    SalesSubjectRef,
    SalesSubjectSnapshot,
    SubjectPort,
    canonical_digest,
)
from dotmac_sales.handover import LINE_SOLD_EVENT, net, release_lines
from dotmac_sales.models import (
    Lead,
    LeadOrigin,
    Pipeline,
    PipelineStage,
    Quote,
    QuoteDiscountRevision,
    QuoteLine,
    SalesOrder,
    SalesOrderLine,
)
from dotmac_sales.settings import ORDER_TAX_CATEGORY
from dotmac_sales.stands import note_cancelled

logger = logging.getLogger(__name__)
#: What the address a lead gave is for, on the customer.
SERVICE_ADDRESS = AddressUse("service", "Service address")

MONEY = Decimal("0.01")
_QUOTES = cast(sa.Table, Quote.__table__)
_ORDERS = cast(sa.Table, SalesOrder.__table__)

# Parser refusals a discount change can repair (stored line splits).
_RECALCULABLE_REASONS = frozenset(
    {
        REASON_NEGATIVE_AMOUNT,
        REASON_SUBTOTAL_MISMATCH,
        REASON_DISCOUNT_TOTAL_MISMATCH,
        REASON_TAX_TOTAL_MISMATCH,
        REASON_LINE_AMOUNT_MISMATCH,
        REASON_LINE_TOTAL_MISMATCH,
    }
)
# Refusals caused by what the injected clock or ports returned.
_PORT_OUTPUT_REASONS = frozenset(
    {
        REASON_INVALID_ACCEPTED_AT,
        REASON_NONCANONICAL_ACCEPTED_AT,
        REASON_EXPECTED_STRING,
    }
)
ACCEPTED_QUOTE_EVENT_V2 = "sales.accepted-quote.v2"
ACCEPT_QUOTE_SCOPE_V1 = "sales.accept-quote.v1"

_LEAD_TRANSITIONS = {
    LeadStatus.NEW: frozenset(
        {LeadStatus.CONTACTED, LeadStatus.QUALIFIED, LeadStatus.LOST}
    ),
    LeadStatus.CONTACTED: frozenset({LeadStatus.QUALIFIED, LeadStatus.LOST}),
    LeadStatus.QUALIFIED: frozenset({LeadStatus.PROPOSAL, LeadStatus.LOST}),
    LeadStatus.PROPOSAL: frozenset(
        {LeadStatus.NEGOTIATION, LeadStatus.WON, LeadStatus.LOST}
    ),
    LeadStatus.NEGOTIATION: frozenset({LeadStatus.WON, LeadStatus.LOST}),
    LeadStatus.WON: frozenset(),
    LeadStatus.LOST: frozenset(),
}
_QUOTE_TRANSITIONS = {
    # only a sent quote expires: the step `expire` starts there
    QuoteStatus.DRAFT: frozenset({QuoteStatus.SENT, QuoteStatus.REJECTED}),
    QuoteStatus.SENT: frozenset(
        {QuoteStatus.DRAFT, QuoteStatus.REJECTED, QuoteStatus.EXPIRED}
    ),
    QuoteStatus.ACCEPTED: frozenset(),
    QuoteStatus.REJECTED: frozenset(),
    QuoteStatus.EXPIRED: frozenset(),
}
#: The declared step that reaches each status the table above allows.
_QUOTE_STEPS = {
    QuoteStatus.SENT: "send",
    QuoteStatus.DRAFT: "back_to_draft",
    QuoteStatus.REJECTED: "reject",
    QuoteStatus.EXPIRED: "expire",
}


class KernelOutboxOutput:
    """Default delivery adapter over the kernel transactional outbox."""

    def stage(
        self,
        db: object,
        *,
        tenant_id: UUID,
        event_type: str,
        event_id: UUID,
        payload: Mapping[str, object],
        correlation_id: str | None,
    ) -> None:
        # Importing the messaging package initializes its inbox adapter, which
        # imports the database-bound idempotency service.  Output delivery is the
        # only path that needs these models, so preserve DB-free package import.
        from dotmac_kernel.messaging.models import OutboxEvent, OutboxStatus

        if not isinstance(db, Session):
            raise TypeError("KernelOutboxOutput requires a SQLAlchemy Session")
        db.add(
            OutboxEvent(
                id=event_id,
                tenant_id=tenant_id,
                event_type=event_type,
                payload=dict(payload),
                status=OutboxStatus.PENDING.value,
                attempts=0,
                correlation_id=correlation_id,
            )
        )
        db.flush()


#: ``(db, order) -> UUID | None``: the billing account the order's charges use.
#: Offered by the composition with billing.
SOLD_ACCOUNT: list[Callable[[Session, SalesOrder], UUID | None]] = []


def create_pipeline(db: Session, command: CreatePipelineCommand) -> Pipeline:
    pipeline = Pipeline(
        tenant_id=command.tenant_id,
        name=_required(command.name, "pipeline name"),
        description=_optional_text(command.description),
        is_active=True,
    )
    db.add(pipeline)
    db.flush()
    return pipeline


def create_stage(db: Session, command: CreateStageCommand) -> PipelineStage:
    _pipeline(db, tenant_id=command.tenant_id, pipeline_id=command.pipeline_id)
    _probability(command.default_probability)
    if command.order_index < 0:
        raise ValueError("stage order_index cannot be negative")
    stage = PipelineStage(
        tenant_id=command.tenant_id,
        pipeline_id=command.pipeline_id,
        name=_required(command.name, "stage name"),
        order_index=command.order_index,
        default_probability=command.default_probability,
        is_active=True,
    )
    db.add(stage)
    db.flush()
    return stage


def create_lead(
    db: Session, command: CreateLeadCommand, *, subject_port: SubjectPort
) -> Lead:
    _pipeline(db, tenant_id=command.tenant_id, pipeline_id=command.pipeline_id)
    stage = _stage(
        db,
        tenant_id=command.tenant_id,
        pipeline_id=command.pipeline_id,
        stage_id=command.stage_id,
    )
    subject = subject_port.require_subject(
        tenant_id=command.tenant_id, subject=command.subject
    )
    probability = (
        stage.default_probability
        if command.probability is None
        else command.probability
    )
    _probability(probability)
    estimated = (
        None if command.estimated_value is None else _money(command.estimated_value)
    )
    if estimated is not None and estimated < 0:
        raise ValueError("estimated value cannot be negative")
    lead = Lead(
        tenant_id=command.tenant_id,
        subject_kind=subject.ref.kind,
        subject_opaque_id=subject.ref.opaque_id,
        subject_version=subject.ref.version,
        subject_label=subject.label,
        title=_required(command.title, "lead title"),
        pipeline_id=command.pipeline_id,
        stage_id=command.stage_id,
        status=LeadStatus.NEW.value,
        probability=probability,
        currency=_currency(command.currency),
        estimated_value=estimated,
        expected_close_at=command.expected_close_date,
        notes=_optional_text(command.notes),
    )
    db.add(lead)
    db.flush()
    return lead


def transition_lead(
    db: Session, *, tenant_id: UUID, lead_id: UUID, to_status: LeadStatus, clock: Clock
) -> Lead:
    lead = _lead(db, tenant_id=tenant_id, lead_id=lead_id, lock=True)
    current = LeadStatus(lead.status)
    if to_status == current:
        return lead
    if to_status not in _LEAD_TRANSITIONS[current]:
        raise InvalidSalesTransition(
            f"lead cannot transition from {current.value} to {to_status.value}"
        )
    lead.status = to_status.value
    if to_status is LeadStatus.WON:
        lead.won_at = clock.now()
    elif to_status is LeadStatus.LOST:
        lead.lost_at = clock.now()
    db.flush()
    return lead


def capture_lead_origin(db: Session, command: CaptureLeadOriginCommand) -> LeadOrigin:
    _lead(db, tenant_id=command.tenant_id, lead_id=command.lead_id)
    existing = db.execute(
        select(LeadOrigin).where(
            LeadOrigin.tenant_id == command.tenant_id,
            LeadOrigin.lead_id == command.lead_id,
            LeadOrigin.capture_method == command.capture_method,
            LeadOrigin.source_kind == command.source_kind,
            LeadOrigin.source_ref == command.source_ref,
        )
    ).scalar_one_or_none()
    if existing is not None:
        if (
            existing.source_interaction_id != command.source_interaction_id
            or _comparable(existing.captured_at) != _comparable(command.captured_at)
            or existing.evidence != dict(command.evidence)
        ):
            raise SalesConflict("lead origin identity was reused with new evidence")
        return existing
    origin = LeadOrigin(
        tenant_id=command.tenant_id,
        lead_id=command.lead_id,
        capture_method=_required(command.capture_method, "capture method"),
        source_kind=_required(command.source_kind, "source kind"),
        source_ref=_required(command.source_ref, "source ref"),
        source_interaction_id=_optional_text(command.source_interaction_id),
        captured_at=command.captured_at,
        evidence=dict(command.evidence),
    )
    db.add(origin)
    db.flush()
    return origin


def author_quote(
    db: Session,
    command: AuthorQuoteCommand,
    *,
    actor_port: ActorPort,
    subject_port: SubjectPort,
    clock: Clock,
) -> Quote:
    if command.status not in {QuoteStatus.DRAFT, QuoteStatus.SENT}:
        raise InvalidSalesTransition("a Quote can only be authored as draft or sent")
    if not command.lines:
        raise ValueError("a Quote requires at least one line")
    if (command.lead_id is None) == (command.customer_id is None):
        raise ValueError("a Quote is for a lead or for a customer")
    lead = (
        None
        if command.lead_id is None
        else _lead(db, tenant_id=command.tenant_id, lead_id=command.lead_id)
    )
    subject_port.require_subject(
        tenant_id=command.tenant_id,
        subject=_subject(db, command.tenant_id, lead, command.customer_id),
    )
    actor = actor_port.require_actor(tenant_id=command.tenant_id, actor=command.actor)
    duplicate = db.execute(
        select(Quote.id).where(
            Quote.tenant_id == command.tenant_id, Quote.id == command.quote_id
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise SalesConflict(f"Quote {command.quote_id} already exists")
    quote = Quote(
        id=command.quote_id,
        tenant_id=command.tenant_id,
        lead_id=command.lead_id,
        customer_id=command.customer_id,
        status=command.status.value,
        currency=_currency(command.currency),
        subtotal=Decimal("0.00"),
        discount_type=None,
        discount_value=None,
        discount_amount=Decimal("0.00"),
        discount_revision=0,
        tax_rate=_rate(command.tax_rate, "tax rate"),
        tax_total=Decimal("0.00"),
        total=Decimal("0.00"),
        expires_at=command.expires_at,
        owner_id=None if lead is None else lead.owner_id,
        notes=_optional_text(command.notes),
        authored_by_kind=actor.ref.kind,
        authored_by_opaque_id=actor.ref.opaque_id,
        authored_by_label=actor.label,
        sent_at=clock.now() if command.status is QuoteStatus.SENT else None,
    )
    quote.lines = [
        _new_line(command.tenant_id, command.quote_id, position, draft)
        for position, draft in enumerate(command.lines, start=1)
    ]
    db.add(quote)
    quote.number = give_numbers(db, command.tenant_id, _QUOTES, quote.id)["number"]
    _apply_discount(quote, command.discount)
    _recalculate(quote)
    if command.discount is not None:
        quote.discount_revision = 1
        quote.discount_revisions.append(
            _discount_revision(
                quote,
                command_id=command.command_id,
                revision=1,
                action=DiscountAction.CREATED,
                discount=command.discount,
                actor=actor,
                changed_at=clock.now(),
            )
        )
    db.flush()
    return quote


def change_quote_discount(
    db: Session,
    command: ChangeQuoteDiscountCommand,
    *,
    actor_port: ActorPort,
    clock: Clock,
) -> ChangeQuoteDiscountOutcome:
    quote = _quote(
        db, tenant_id=command.tenant_id, quote_id=command.quote_id, lock=True
    )
    _mutable(quote)
    prior = db.execute(
        select(QuoteDiscountRevision).where(
            QuoteDiscountRevision.tenant_id == command.tenant_id,
            QuoteDiscountRevision.quote_id == command.quote_id,
            QuoteDiscountRevision.command_id == command.command_id,
        )
    ).scalar_one_or_none()
    if prior is not None:
        return ChangeQuoteDiscountOutcome(
            quote.id, prior.revision, prior.discount_amount, quote.total
        )
    if quote.discount_revision != command.expected_revision:
        raise SalesConflict(
            "discount revision is "
            f"{quote.discount_revision}, expected {command.expected_revision}"
        )
    actor = actor_port.require_actor(tenant_id=command.tenant_id, actor=command.actor)
    _apply_discount(quote, command.discount)
    _recalculate(quote)
    revision = quote.discount_revision + 1
    quote.discount_revision = revision
    quote.discount_revisions.append(
        _discount_revision(
            quote,
            command_id=command.command_id,
            revision=revision,
            action=DiscountAction.REMOVED
            if command.discount is None
            else DiscountAction.CHANGED,
            discount=command.discount,
            actor=actor,
            changed_at=clock.now(),
        )
    )
    db.flush()
    return ChangeQuoteDiscountOutcome(
        quote.id, revision, quote.discount_amount, quote.total
    )


def transition_quote(
    db: Session,
    *,
    tenant_id: UUID,
    quote_id: UUID,
    to_status: QuoteStatus,
    clock: Clock,
) -> Quote:
    quote = _quote(db, tenant_id=tenant_id, quote_id=quote_id, lock=True)
    _mutable(quote)
    if to_status is QuoteStatus.ACCEPTED:
        raise InvalidSalesTransition("Quote acceptance requires accept_quote")
    current = QuoteStatus(quote.status)
    if to_status == current:
        return quote
    if to_status not in _QUOTE_TRANSITIONS[current]:
        raise InvalidSalesTransition(
            f"Quote cannot transition from {current.value} to {to_status.value}"
        )
    # imported here: the manifest stands on the services
    from dotmac_sales.manifest import module

    with acting(db, module, Quote, _QUOTE_STEPS[to_status]):
        quote.status = to_status.value
        now = clock.now()
        if to_status is QuoteStatus.SENT:
            quote.sent_at = now
            if quote.lead_id is not None:
                lead = db.get(Lead, quote.lead_id)
                if lead is not None and lead.tenant_id == tenant_id:
                    lead.open_quote_id = quote.id
        elif to_status is QuoteStatus.REJECTED:
            quote.rejected_at = now
    return quote


def update_quote(
    db: Session, *, tenant_id: UUID, quote_id: UUID, notes: str | None
) -> Quote:
    quote = _quote(db, tenant_id=tenant_id, quote_id=quote_id, lock=True)
    _mutable(quote)
    quote.notes = _optional_text(notes)
    db.flush()
    return quote


def accept_quote(
    db: Session,
    command: AcceptQuoteCommand,
    *,
    actor_port: ActorPort,
    subject_port: SubjectPort,
    output: OwnerOutputPort | None = None,
    customers: CustomerPort | None = None,
    clock: Clock,
    from_draft: bool = False,
) -> QuoteAcceptanceOutcome:
    # The idempotency engine imports the kernel transaction adapter.  Keep that
    # import on the execution path so consumers can import the module, inspect
    # its manifest and register its migration lineage without DATABASE_URL.
    from dotmac_kernel.idempotency import execute_once

    owner_output = output or KernelOutboxOutput()
    customer_port = customers or KernelCustomers()

    def operation(session: Session) -> dict[str, object]:
        quote = _quote(
            session, tenant_id=command.tenant_id, quote_id=command.quote_id, lock=True
        )
        if quote.status == QuoteStatus.ACCEPTED.value:
            return _stored_acceptance(quote, quote_replayed=True)
        # a draft only where the caller's action says so: it was shown to
        # the customer as it stands, and no command moves it to sent and on
        unsent = from_draft and quote.status == QuoteStatus.DRAFT.value
        if quote.status != QuoteStatus.SENT.value and not unsent:
            raise InvalidSalesTransition(
                f"Quote in {quote.status!r} state cannot be accepted"
            )
        now = clock.now()
        if quote.expires_at is not None and _comparable(quote.expires_at) < _comparable(
            now
        ):
            raise InvalidSalesTransition("expired Quote cannot be accepted")
        if not quote.lines:
            raise InvalidSalesTransition("Quote without lines cannot be accepted")
        actor = actor_port.require_actor(
            tenant_id=command.tenant_id, actor=command.actor
        )
        subject = subject_port.require_subject(
            tenant_id=command.tenant_id,
            subject=_quote_subject(session, quote),
        )
        event_id = uuid4()
        unsigned = _handoff(
            quote,
            event_id=event_id,
            accepted_at=now,
            actor=actor,
            subject=subject,
            digest="",
        )
        digest_payload = unsigned.as_payload()
        digest_payload.pop("accepted_snapshot_sha256")
        digest = canonical_digest(
            digest_payload, domain=ACCEPTED_QUOTE_DIGEST_DOMAIN_V2
        )
        handoff = _handoff(
            quote,
            event_id=event_id,
            accepted_at=now,
            actor=actor,
            subject=subject,
            digest=digest,
        )
        payload = handoff.as_payload()
        try:
            # The producer must never emit what the shared parser refuses, so
            # run the exact wire payload through the full parser (shape, digest
            # and semantics). A draft authored under an earlier allocation keeps
            # its stored splits until a discount change recalculates it.
            AcceptedQuoteHandoffV2.from_payload(payload)
        except InvalidAcceptedQuotePayload as exc:
            if exc.reason in _RECALCULABLE_REASONS:
                advice = "change its discount to recalculate line amounts"
            elif exc.reason in _PORT_OUTPUT_REASONS:
                advice = "correct the clock or port output; the Quote is unchanged"
            else:
                advice = "re-author the Quote; its stored data cannot be recalculated"
            raise AcceptedQuoteInvariantViolation(quote.id, exc.reason, advice) from exc
        # asked before the Quote is changed: once accepted it is frozen
        customer_ref = _customer_of(
            session, quote, actor=actor, customers=customer_port
        )
        quote.customer_id = customer_ref
        if unsent:
            quote.sent_at = now
        # imported here: the manifest stands on the services
        from dotmac_sales.manifest import module

        step = "accept_choice" if unsent else "accept"
        with acting(session, module, Quote, step):
            quote.status = QuoteStatus.ACCEPTED.value
            quote.accepted_at = now
            quote.accepted_by_kind = actor.ref.kind
            quote.accepted_by_opaque_id = actor.ref.opaque_id
            quote.accepted_by_label = actor.label
            quote.accepted_event_id = event_id
            quote.accepted_snapshot_sha256 = digest
            quote.accepted_handoff = payload
        _win_and_order(session, quote, customer_ref=customer_ref)
        by = _uuid(actor.ref.opaque_id)
        if customer_ref is not None and by is not None:
            carry_address(session, quote.lead, customer_ref, by)
        owner_output.stage(
            session,
            tenant_id=command.tenant_id,
            event_type=ACCEPTED_QUOTE_EVENT_V2,
            event_id=event_id,
            payload=payload,
            correlation_id=command.correlation_id,
        )
        # what was sold goes to whoever delivers it once it is paid (`paid`)
        session.flush()
        return _stored_acceptance(quote, quote_replayed=False)

    outcome = execute_once(
        db,
        tenant_id=command.tenant_id,
        scope=ACCEPT_QUOTE_SCOPE_V1,
        key=str(command.command_id),
        fingerprint=canonical_digest(
            asdict(command), domain="dotmac.sales.accept-quote-command.v1"
        ),
        operation=operation,
        operation_name="accept_quote",
        correlation_id=command.correlation_id,
    )
    result = outcome.result
    return QuoteAcceptanceOutcome(
        quote_id=UUID(str(result["quote_id"])),
        event_id=UUID(str(result["event_id"])),
        accepted_at=datetime.fromisoformat(str(result["accepted_at"])),
        accepted_snapshot_sha256=str(result["accepted_snapshot_sha256"]),
        replayed=outcome.replayed or bool(result.get("quote_replayed", False)),
    )


class CustomerPort(Protocol):
    def customer_for(
        self, db: Session, *, tenant_id: UUID, party_id: UUID, actor: UUID
    ) -> UUID:
        """The customer account of a person or company, opened if there is none."""
        ...


class KernelCustomers:
    """Default: the Customers module's one road."""

    def customer_for(
        self, db: Session, *, tenant_id: UUID, party_id: UUID, actor: UUID
    ) -> UUID:
        from dotmac_customers import customer_for_party
        from dotmac_kernel.cache import TenantScope

        return customer_for_party(
            db, scope=TenantScope(tenant_id), actor_party_id=actor, party_id=party_id
        )


def _uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def lead_party(lead: Any) -> UUID | None:
    """Whose lead it is now. Putting two people together moves ``party_id``; the
    subject text keeps whom the lead was opened for, and is asked only where
    there is no ``party_id``."""
    if lead is None:
        return None
    if getattr(lead, "party_id", None) is not None:
        return lead.party_id
    return _uuid(lead.subject_opaque_id) if lead.subject_kind == "party" else None


def _customer_of(
    db: Session, quote: Quote, *, actor: SalesActorSnapshot, customers: CustomerPort
) -> UUID | None:
    """The customer a Quote is for: the one it names, else the customer of the
    lead's person or company, opened if there is none."""
    if quote.customer_id is not None or quote.lead is None:
        return quote.customer_id
    party_id = lead_party(quote.lead)
    if party_id is None:
        return None
    by = _uuid(actor.ref.opaque_id)
    if by is None:
        raise InvalidSalesTransition("the person accepting is not known")
    return customers.customer_for(
        db, tenant_id=quote.tenant_id, party_id=party_id, actor=by
    )


def keep_source(db: Session, lead: Any, account_id: UUID, actor_id: Any) -> None:
    """The chosen source stays with the customer; the first one stands."""
    if lead is None or not lead.source_id or not lead.source:
        return
    from dotmac_customers import keep_came_by

    keep_came_by(db, lead.tenant_id, account_id, lead.source)


def carry_address(db: Session, lead: Any, account_id: UUID, actor_id: Any) -> None:
    """The address the lead gave becomes the customer's service address, so
    nobody types it twice for the service or the visit. Kept once: the same
    street in the same area is not added again."""
    if lead is None or not lead.installation_place_id:
        return
    street = (lead.installation_place or "").strip()
    if not street:
        return
    from dotmac_customers import addresses, addresses_seen
    from dotmac_kernel.cache import TenantScope

    seen = addresses_seen(lead.tenant_id)
    column = seen.selected_columns
    held = db.execute(
        seen.where(
            column.account_id == account_id,
            column.area_id == lead.installation_place_id,
            column.in_use.is_(True),
        )
    )
    if street.casefold() in {str(one.street).casefold() for one in held}:
        return
    scope = TenantScope(lead.tenant_id)
    try:
        with db.begin_nested():
            row = addresses.add_address(
                db,
                scope=scope,
                actor=actor_id,
                account_id=account_id,
                use_code=SERVICE_ADDRESS.code,
                values=addresses.AddressValues(
                    area_id=lead.installation_place_id, street=street
                ),
            )
            if lead.installation_latitude is not None:
                addresses.set_pin(
                    db,
                    scope=scope,
                    actor=actor_id,
                    address_id=row.id,
                    latitude=lead.installation_latitude,
                    longitude=lead.installation_longitude,
                )
    except Exception:  # the sale stands; the address is typed by hand
        logger.exception("address not carried to the customer: lead %s", lead.id)


def stage_lines_sold(
    db: Session,
    order: SalesOrder,
    quote: Quote,
    output: OwnerOutputPort,
    *,
    now: datetime,
    correlation_id: UUID | None,
) -> None:
    """What was sold goes to whoever delivers it, once for each line: at the
    acceptance, or when staff say who the customer is."""
    order.lines_pending = False
    for line in (one for one in order.lines if one.status != "cancelled"):
        output.stage(
            db,
            tenant_id=order.tenant_id,
            event_type=LINE_SOLD_EVENT,
            event_id=uuid5(line.id, LINE_SOLD_EVENT),
            payload=sold_payload(db, order, quote, line, now=now),
            correlation_id=correlation_id,
        )


def sold_payload(
    db: Session,
    order: SalesOrder,
    quote: Quote,
    line: Any,
    *,
    now: datetime,
) -> dict[str, object]:
    """What is said of one sold line."""
    account = next(
        (found for ask in SOLD_ACCOUNT if (found := ask(db, order)) is not None), None
    )
    return {
        "order_id": str(order.id),
        "line_id": str(line.id),
        # the one the order was paid or agreed on
        "billing_account_id": None if account is None else str(account),
        "customer_id": None if order.customer_ref is None else str(order.customer_ref),
        "catalogue_ref": line.catalogue_ref,
        "line_kind": line.line_kind,
        "description": line.description,
        "quantity": str(line.quantity),
        # as agreed: after the line's share of the discount, no VAT
        "currency": order.currency,
        "amount": str(net(line)),
        "discount": str(line.discount_amount),
        "discount_periods": quote.discount_periods,
        "tax_amount": str(line.tax_amount),
        # what the order's invoice would be billed under
        "tax_category": str(
            resolve(db, ORDER_TAX_CATEGORY, tenant_id=order.tenant_id) or ""
        ),
        "agreed_on": company_day(db, order.tenant_id, now).isoformat(),
        # the published price the line was agreed at, where it names one
        "pricing_snapshot_ref": next(
            (
                said.pricing_snapshot_ref
                for said in quote.lines
                if said.position == line.position
            ),
            None,
        ),
    }


#: ``(db, order) -> bool``: asked again when lines are about to be handed over,
#: maybe long after the sale; True after saying so to a person. Nothing is
#: cancelled and the price stands.
NOT_DELIVERABLE: list[Callable[[Session, SalesOrder], bool]] = []


def deliver(
    db: Session,
    order: SalesOrder,
    quote: Quote,
    *,
    now: datetime,
    overruled: bool = False,
) -> None:
    """A confirmed order goes to whoever delivers it: lines still to be told are
    told once (without a customer they wait for staff to say who it is); what
    was held for money goes on."""
    if order.held_by is not None and not order.lines_pending:
        release_lines(db, order)
    elif order.lines_pending and order.customer_ref is not None:
        if not overruled and any(no(db, order) for no in NOT_DELIVERABLE):
            return
        stage_lines_sold(
            db, order, quote, KernelOutboxOutput(), now=now, correlation_id=None
        )


def _win_and_order(
    db: Session, quote: Quote, *, customer_ref: UUID | None
) -> SalesOrder:
    """In the transaction of the acceptance: the lead, where there is one, is
    won and the frozen quote becomes its one order. Nothing is typed again and
    no amount becomes owed."""
    lead = quote.lead
    if lead is not None and lead.status != LeadStatus.WON.value:
        lead.status = LeadStatus.WON.value
        lead.won_at = quote.accepted_at
        lead.lost_at = None
    order_id = uuid4()
    order = SalesOrder(
        id=order_id,
        number=give_numbers(db, quote.tenant_id, _ORDERS, order_id)["number"],
        tenant_id=quote.tenant_id,
        quote_id=quote.id,
        lead_id=quote.lead_id,
        customer_ref=customer_ref,
        sold_by_id=quote.owner_id or (None if lead is None else lead.owner_id),
        status="waiting_payment",
        lines_pending=True,
        currency=quote.currency,
        subtotal=quote.subtotal,
        discount_amount=quote.discount_amount,
        tax_total=quote.tax_total,
        total=quote.total,
    )
    order.lines = [
        SalesOrderLine(
            id=uuid4(),
            tenant_id=quote.tenant_id,
            position=line.position,
            description=line.description,
            quantity=line.quantity,
            unit_price=line.unit_price,
            discount_amount=line.discount_amount,
            tax_amount=line.tax_amount,
            amount=line.amount,
            catalogue_ref=line.catalogue_ref,
            line_kind=line.line_kind,
            for_line=line.for_line,
        )
        for line in quote.lines
    ]
    db.add(order)
    # an order that stands takes back what an earlier cancelled one left on the lead
    note_cancelled(db, order)
    return order


def orders_of_customers(
    db: Session, *, tenant_id: UUID, customer_refs: frozenset[UUID]
) -> list[SalesOrder]:
    """The orders of exactly these customers, oldest first."""
    if not customer_refs:
        return []
    return list(
        db.scalars(
            select(SalesOrder)
            .where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.customer_ref.in_(customer_refs),
            )
            .order_by(SalesOrder.created_at, SalesOrder.id)
        )
    )


def order_of_quote(db: Session, *, tenant_id: UUID, quote_id: UUID) -> SalesOrder:
    value = db.execute(
        select(SalesOrder).where(
            SalesOrder.tenant_id == tenant_id, SalesOrder.quote_id == quote_id
        )
    ).scalar_one_or_none()
    if value is None:
        raise SalesNotFound("sales order not found")
    return value


def _pipeline(db: Session, *, tenant_id: UUID, pipeline_id: UUID) -> Pipeline:
    value = db.execute(
        select(Pipeline).where(
            Pipeline.tenant_id == tenant_id, Pipeline.id == pipeline_id
        )
    ).scalar_one_or_none()
    if value is None:
        raise SalesNotFound("pipeline not found")
    return value


def _stage(
    db: Session, *, tenant_id: UUID, pipeline_id: UUID, stage_id: UUID
) -> PipelineStage:
    value = db.execute(
        select(PipelineStage).where(
            PipelineStage.tenant_id == tenant_id,
            PipelineStage.pipeline_id == pipeline_id,
            PipelineStage.id == stage_id,
        )
    ).scalar_one_or_none()
    if value is None:
        raise SalesNotFound("pipeline stage not found")
    return value


def _lead(db: Session, *, tenant_id: UUID, lead_id: UUID, lock: bool = False) -> Lead:
    statement = select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id)
    value = db.execute(
        statement.with_for_update() if lock else statement
    ).scalar_one_or_none()
    if value is None:
        raise SalesNotFound("lead not found")
    return value


def _quote(
    db: Session, *, tenant_id: UUID, quote_id: UUID, lock: bool = False
) -> Quote:
    statement = select(Quote).where(Quote.tenant_id == tenant_id, Quote.id == quote_id)
    value = db.execute(
        statement.with_for_update() if lock else statement
    ).scalar_one_or_none()
    if value is None:
        raise SalesNotFound("Quote not found")
    return value


def _subject_ref(lead: Lead) -> SalesSubjectRef:
    return SalesSubjectRef(
        lead.subject_kind, lead.subject_opaque_id, lead.subject_version
    )


def _subject(
    db: Session, tenant_id: UUID, lead: Lead | None, customer_id: UUID | None
) -> SalesSubjectRef:
    if lead is not None:
        return _subject_ref(lead)
    party_id = None if customer_id is None else party_of(db, tenant_id, customer_id)
    if party_id is None:
        raise SalesNotFound("customer not found")
    return SalesSubjectRef("party", str(party_id), None)


def _quote_subject(db: Session, quote: Quote) -> SalesSubjectRef:
    return _subject(db, quote.tenant_id, quote.lead, quote.customer_id)


def _new_line(
    tenant_id: UUID, quote_id: UUID, position: int, draft: QuoteLineDraft
) -> QuoteLine:
    if draft.quantity <= 0:
        raise ValueError("Quote line quantity must be positive")
    if draft.unit_price < 0:
        raise ValueError("Quote line unit price cannot be negative")
    gross = _money(draft.quantity * draft.unit_price)
    return QuoteLine(
        tenant_id=tenant_id,
        quote_id=quote_id,
        position=position,
        description=_required(draft.description, "line description"),
        quantity=draft.quantity,
        unit_price=draft.unit_price,
        gross_amount=gross,
        discount_amount=Decimal("0.00"),
        tax_amount=Decimal("0.00"),
        amount=gross,
        catalogue_ref=_optional_text(draft.catalogue_ref),
        pricing_snapshot_ref=_optional_text(draft.pricing_snapshot_ref),
        line_kind=None if draft.line_kind is None else LineKind(draft.line_kind).value,
    )


def _apply_discount(quote: Quote, discount: DiscountInput | None) -> None:
    if discount is None:
        quote.discount_type = None
        quote.discount_value = None
        return
    if discount.value < 0:
        raise ValueError("discount value cannot be negative")
    if discount.discount_type is DiscountType.PERCENTAGE and discount.value > 100:
        raise ValueError("percentage discount cannot exceed 100")
    quote.discount_type = discount.discount_type.value
    quote.discount_value = discount.value


def _recalculate(quote: Quote) -> None:
    gross = [_money(line.quantity * line.unit_price) for line in quote.lines]
    subtotal = _money(sum(gross, Decimal("0")))
    if quote.discount_type is None or quote.discount_value is None:
        discount_total = Decimal("0.00")
    elif quote.discount_type == DiscountType.PERCENTAGE.value:
        discount_total = _money(subtotal * quote.discount_value / Decimal("100"))
    else:
        discount_total = _money(quote.discount_value)
    if discount_total > subtotal:
        raise ValueError("discount cannot exceed Quote subtotal")
    discounts = _allocate(discount_total, gross)
    taxable = [
        _money(value - reduction)
        for value, reduction in zip(gross, discounts, strict=False)
    ]
    if quote.tax_by_hand:
        # typed where no tax module works it out; shared over the lines
        tax_total = _money(quote.tax_total or Decimal("0"))
        if tax_total < 0:
            raise ValueError("VAT cannot be negative")
    else:
        tax_total = _money(sum(taxable, Decimal("0")) * quote.tax_rate / Decimal("100"))
    taxes = _allocate(tax_total, taxable)
    for line, line_gross, line_discount, line_tax in zip(
        quote.lines, gross, discounts, taxes, strict=False
    ):
        line.gross_amount = line_gross
        line.discount_amount = line_discount
        line.tax_amount = line_tax
        line.amount = _money(line_gross - line_discount + line_tax)
    quote.subtotal = subtotal
    quote.discount_amount = discount_total
    quote.tax_total = tax_total
    quote.total = _money(subtotal - discount_total + tax_total)


def _allocate(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split ``total`` pro rata; no share is negative or above its weight.

    Each share is the HALF_UP-rounded proportion, capped at what remains. The
    remainder goes to the last line with a positive weight, so a zero-weight
    line (for example a zero-price last line) never absorbs a rounding residue.
    Precondition: ``0 <= total <= sum(weights)``; otherwise the excess cannot be
    placed and ValueError is raised rather than returning a wrong split.
    """
    if not weights:
        return []
    weight_total = sum(weights, Decimal("0"))
    if total > weight_total:
        raise ValueError("allocation total exceeds the sum of weights")
    positive = [index for index, weight in enumerate(weights) if weight > 0]
    if total == 0 or weight_total == 0 or not positive:
        return [Decimal("0.00") for _ in weights]
    last = positive[-1]
    values: list[Decimal] = []
    running = Decimal("0.00")
    for index, weight in enumerate(weights):
        if index == last:
            share = total - running
        elif weight <= 0:
            share = Decimal("0.00")
        else:
            share = min(_money(total * weight / weight_total), total - running)
        values.append(share)
        running += share
    # A share never exceeds its own weight: push any excess on the last positive
    # line back into earlier lines' headroom. It always fits (total <= weights).
    excess = values[last] - weights[last]
    if excess > 0:
        values[last] = weights[last]
        for index in range(last - 1, -1, -1):
            take = min(max(weights[index] - values[index], Decimal("0.00")), excess)
            values[index] += take
            excess -= take
            if excess == 0:
                break
        if excess != 0:
            raise ValueError("allocation total exceeds the sum of weights")
    return values


def _discount_revision(
    quote: Quote,
    *,
    command_id: UUID,
    revision: int,
    action: DiscountAction,
    discount: DiscountInput | None,
    actor: SalesActorSnapshot,
    changed_at: datetime,
) -> QuoteDiscountRevision:
    reason = (
        "discount removed"
        if discount is None
        else _required(discount.reason, "discount reason")
    )
    fingerprint = canonical_digest(
        {
            "quote_id": quote.id,
            "revision": revision,
            "action": action,
            "discount_type": None if discount is None else discount.discount_type,
            "discount_value": None if discount is None else discount.value,
            "discount_amount": quote.discount_amount,
            "reason": reason,
            "actor": asdict(actor.ref),
        },
        domain="dotmac.sales.quote-discount-revision.v1",
    )
    return QuoteDiscountRevision(
        tenant_id=quote.tenant_id,
        quote_id=quote.id,
        command_id=command_id,
        revision=revision,
        action=action.value,
        discount_type=None if discount is None else discount.discount_type.value,
        discount_value=None if discount is None else discount.value,
        discount_amount=quote.discount_amount,
        reason=reason,
        actor_kind=actor.ref.kind,
        actor_opaque_id=actor.ref.opaque_id,
        actor_label=actor.label,
        changed_at=changed_at,
        fingerprint_sha256=fingerprint,
    )


def _handoff(
    quote: Quote,
    *,
    event_id: UUID,
    accepted_at: datetime,
    actor: SalesActorSnapshot,
    subject: SalesSubjectSnapshot,
    digest: str,
) -> AcceptedQuoteHandoffV2:
    return AcceptedQuoteHandoffV2(
        schema_version=2,
        event_id=event_id,
        tenant_id=quote.tenant_id,
        quote_id=quote.id,
        lead_id=quote.lead_id,
        accepted_at=accepted_at,
        accepted_by={"kind": actor.ref.kind, "opaque_id": actor.ref.opaque_id},
        sales_subject={
            "kind": subject.ref.kind,
            "opaque_id": subject.ref.opaque_id,
            "version": subject.ref.version,
        },
        sales_subject_label=subject.label,
        currency=quote.currency,
        subtotal=_money_string(quote.subtotal),
        discount_amount=_money_string(quote.discount_amount),
        tax_total=_money_string(quote.tax_total),
        total=_money_string(quote.total),
        lines=tuple(
            AcceptedQuoteLineV1(
                line.id,
                line.position,
                line.description,
                format(line.quantity, "f"),
                format(line.unit_price, "f"),
                _money_string(line.gross_amount),
                _money_string(line.discount_amount),
                _money_string(line.tax_amount),
                _money_string(line.amount),
                line.catalogue_ref,
                line.pricing_snapshot_ref,
            )
            for line in quote.lines
        ),
        accepted_snapshot_sha256=digest,
    )


def _stored_acceptance(quote: Quote, *, quote_replayed: bool) -> dict[str, object]:
    if (
        quote.accepted_event_id is None
        or quote.accepted_at is None
        or quote.accepted_snapshot_sha256 is None
        or quote.accepted_handoff is None
    ):
        # Imported or legacy history: no accept_quote event exists, and none is
        # ever synthesised from stored rows.
        raise AcceptedQuoteWithoutEvent(quote.id)
    return {
        "quote_id": str(quote.id),
        "event_id": str(quote.accepted_event_id),
        "accepted_at": quote.accepted_at.isoformat(),
        "accepted_snapshot_sha256": quote.accepted_snapshot_sha256,
        "quote_replayed": quote_replayed,
    }


def _mutable(quote: Quote) -> None:
    if quote.status == QuoteStatus.ACCEPTED.value:
        raise AcceptedQuoteImmutable(f"accepted Quote {quote.id} is immutable")


def _money(value: Decimal) -> Decimal:
    return value.quantize(MONEY, rounding=ROUND_HALF_UP)


def _money_string(value: Decimal) -> str:
    return format(_money(value), ".2f")


def _rate(value: Decimal, label: str) -> Decimal:
    if value < 0 or value > 100:
        raise ValueError(f"{label} must be between 0 and 100")
    return value


def _probability(value: int) -> None:
    if value < 0 or value > 100:
        raise ValueError("probability must be between 0 and 100")


def _currency(value: str) -> str:
    normalized = value.strip().upper()
    if re.fullmatch(r"[A-Z]{3}", normalized) is None:
        raise ValueError("currency must be a three-letter code")
    return normalized


def _required(value: str, label: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{label} cannot be blank")
    return normalized


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip() or None


def _comparable(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


__all__ = [
    "ACCEPTED_QUOTE_EVENT_V2",
    "ACCEPT_QUOTE_SCOPE_V1",
    "CustomerPort",
    "KernelCustomers",
    "KernelOutboxOutput",
    "accept_quote",
    "author_quote",
    "capture_lead_origin",
    "change_quote_discount",
    "create_lead",
    "create_pipeline",
    "create_stage",
    "order_of_quote",
    "transition_lead",
    "transition_quote",
    "update_quote",
]

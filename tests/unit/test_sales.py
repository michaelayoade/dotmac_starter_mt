"""Product-first sales behavior through immutable Quote acceptance."""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, cast

import pytest
from dotmac_kernel import record_numbers
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_sales import InvalidSalesTransition, SalesNotFound
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from dotmac_sales import (
        AcceptedQuoteImmutable,
        AcceptQuoteCommand,
        AuthorQuoteCommand,
        CaptureLeadOriginCommand,
        ChangeQuoteDiscountCommand,
        CreateLeadCommand,
        CreatePipelineCommand,
        CreateStageCommand,
        DiscountInput,
        DiscountType,
        InvalidSalesTransition,
        LeadStatus,
        QuoteLineDraft,
        QuoteStatus,
        SalesActorRef,
        SalesActorSnapshot,
        SalesSubjectRef,
        SalesSubjectSnapshot,
        accept_quote,
        author_quote,
        capture_lead_origin,
        change_quote_discount,
        create_lead,
        create_pipeline,
        create_stage,
        order_of_quote,
        service,
        transition_lead,
        transition_quote,
        update_quote,
    )
    from dotmac_sales.models import (
        Lead,
        LeadOrigin,
        LeadSource,
        Pipeline,
        PipelineStage,
        Quote,
        QuoteDiscountRevision,
        QuoteLine,
        SalesOrder,
        SalesOrderLine,
    )


@pytest.fixture(autouse=True)
def numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stands in for the composed numbering: a number per asked record."""
    monkeypatch.setattr(
        record_numbers, "_giver", [lambda db, tenant, column, rule, record: str(record)]
    )


TENANT = uuid.uuid4()
OTHER_TENANT = uuid.uuid4()
ACTOR = cast("SalesActorRef", None)
SUBJECT = cast("SalesSubjectRef", None)


@pytest.fixture(scope="module", autouse=True)
def _load_sales_after_reference_engine(unit_engine: object) -> Iterator[None]:
    """Importing an optional package is not composing it into Starter.

    The shared fixture still uses the released kernel harness, which discovers
    the ten module schemas present when it is built.  Load this candidate only
    after that fixture exists so the sales tests cannot make unrelated Starter
    tests pretend they compose an eleventh package.  The active Timer workstream
    owns the generic explicit-composition harness change.
    """
    del unit_engine
    from dotmac_kernel.models import Base

    baseline_tables = set(Base.metadata.tables)
    import dotmac_sales as sales
    from dotmac_sales import models

    public_names = (
        "AcceptedQuoteImmutable",
        "AcceptQuoteCommand",
        "AuthorQuoteCommand",
        "CaptureLeadOriginCommand",
        "ChangeQuoteDiscountCommand",
        "CreateLeadCommand",
        "CreatePipelineCommand",
        "CreateStageCommand",
        "DiscountInput",
        "DiscountType",
        "LeadStatus",
        "QuoteLineDraft",
        "QuoteStatus",
        "SalesActorRef",
        "order_of_quote",
        "SalesActorSnapshot",
        "SalesSubjectRef",
        "SalesSubjectSnapshot",
        "accept_quote",
        "author_quote",
        "capture_lead_origin",
        "change_quote_discount",
        "create_lead",
        "create_pipeline",
        "create_stage",
        "transition_lead",
        "transition_quote",
        "update_quote",
    )
    model_names = (
        "Lead",
        "LeadOrigin",
        "LeadSource",
        "Pipeline",
        "PipelineStage",
        "Quote",
        "QuoteDiscountRevision",
        "QuoteLine",
        "SalesOrder",
        "SalesOrderLine",
    )
    globals().update({name: getattr(sales, name) for name in public_names})
    globals().update({name: getattr(models, name) for name in model_names})
    globals()["ACTOR"] = sales.SalesActorRef("staff", "staff-7")
    globals()["SUBJECT"] = sales.SalesSubjectRef("party", "party-9", "3")
    sales_tables = {
        key
        for key, table in Base.metadata.tables.items()
        if table.schema == "mod_sales"
    }
    assert sales_tables == {
        f"mod_sales.{name}"
        for name in (
            "lead_sources",
            "pipelines",
            "pipeline_stages",
            "leads",
            "lead_origins",
            "quotes",
            "quote_lines",
            "quote_discount_revisions",
            "sales_orders",
            "sales_order_lines",
            "order_payments",
            "lead_enquiries",
            "lead_moments",
        )
    }
    try:
        yield
    finally:
        # The candidate is tested with its own engine below. Restore global
        # kernel metadata so later legacy harness tests do not infer that the
        # reference assembly composes this optional module. The Timer-owned
        # explicit-composition harness will remove the need for this isolation.
        for key in sales_tables - baseline_tables:
            Base.metadata.remove(Base.metadata.tables[key])


class FixedClock:
    instant = datetime(2026, 8, 18, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.instant


class ActorPort:
    def require_actor(
        self, *, tenant_id: uuid.UUID, actor: SalesActorRef
    ) -> SalesActorSnapshot:
        if tenant_id != TENANT or actor != ACTOR:
            raise ValueError("unknown actor")
        return SalesActorSnapshot(actor, "Ada")


class SubjectPort:
    def require_subject(
        self, *, tenant_id: uuid.UUID, subject: SalesSubjectRef
    ) -> SalesSubjectSnapshot:
        if tenant_id != TENANT or subject != SUBJECT:
            raise ValueError("unknown subject")
        return SalesSubjectSnapshot(subject, "Prospect")


class RecordingOutput:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.events: list[tuple[uuid.UUID, str, Mapping[str, object]]] = []

    def stage(
        self,
        db: object,
        *,
        tenant_id: uuid.UUID,
        event_type: str,
        event_id: uuid.UUID,
        payload: Mapping[str, object],
        correlation_id: str | None,
    ) -> None:
        del db, correlation_id
        if self.fail:
            raise RuntimeError("output unavailable")
        assert tenant_id == TENANT
        self.events.append((event_id, event_type, dict(payload)))


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_sales": None, "mod_customers": None}
        },
    )
    for model in (
        LeadSource,
        Pipeline,
        PipelineStage,
        Lead,
        LeadOrigin,
        Quote,
        QuoteLine,
        QuoteDiscountRevision,
        SalesOrder,
        SalesOrderLine,
        IdempotencyRecord,
    ):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture(autouse=True)
def _as_commands() -> Iterator[None]:
    """The service tests run as inside the actions' own commands: the steps of
    these tables are open, as `commands` opens them for its `writes`."""
    from dotmac_kernel.audit_record import _steps_by_action

    tables = [m.__table__ for m in (Lead, Quote, SalesOrder, SalesOrderLine)]
    with _steps_by_action(tables, tables):
        yield


def test_a_quote_is_sent_by_its_action_and_no_other_way(db: Session) -> None:
    from dotmac_kernel.audit_record import StatusByAction, _steps_by_action, acting
    from dotmac_sales.manifest import module

    quote = _author(db, status=QuoteStatus.DRAFT)
    db.commit()
    send = {"tenant_id": TENANT, "quote_id": quote.id, "to_status": QuoteStatus.SENT}
    with _steps_by_action((), ()):
        with pytest.raises(StatusByAction):
            transition_quote(db, **send, clock=FixedClock())
    db.rollback()
    # a command is running that has opened none of the quote's statuses
    with _steps_by_action([IdempotencyRecord.__table__], ()):
        with acting(db, module, Quote, "send"):
            transition_quote(db, **send, clock=FixedClock())
    assert db.get(Quote, quote.id).status == QuoteStatus.SENT.value


def _lead(db: Session) -> Lead:
    pipeline = create_pipeline(db, CreatePipelineCommand(TENANT, "Direct Sales"))
    stage = create_stage(
        db, CreateStageCommand(TENANT, pipeline.id, "Qualified", 20, 70)
    )
    return create_lead(
        db,
        CreateLeadCommand(
            TENANT,
            SUBJECT,
            "Abuja branch",
            pipeline.id,
            stage.id,
            "NGN",
            Decimal("125000.00"),
        ),
        subject_port=SubjectPort(),
    )


def _author(
    db: Session,
    *,
    expires_at: datetime | None = None,
    status: QuoteStatus = QuoteStatus.SENT,
) -> Quote:
    lead = _lead(db)
    return author_quote(
        db,
        AuthorQuoteCommand(
            tenant_id=TENANT,
            command_id=uuid.uuid4(),
            quote_id=uuid.uuid4(),
            actor=ACTOR,
            lead_id=lead.id,
            status=status,
            currency="ngn",
            expires_at=expires_at,
            lines=(
                QuoteLineDraft(
                    "Dedicated internet",
                    Decimal("2"),
                    Decimal("100.005"),
                    "offer:dia:v4",
                    "price:dia:2026-08-18",
                ),
                QuoteLineDraft("Installation", Decimal("1"), Decimal("50")),
            ),
            discount=DiscountInput(
                DiscountType.PERCENTAGE, Decimal("10"), "launch offer"
            ),
            tax_rate=Decimal("7.5"),
        ),
        actor_port=ActorPort(),
        subject_port=SubjectPort(),
        clock=FixedClock(),
    )


def test_pipeline_stage_and_lead_preserve_sub_lifecycle(db: Session) -> None:
    lead = _lead(db)
    assert (lead.status, lead.probability) == (LeadStatus.NEW.value, 70)
    transition_lead(
        db,
        tenant_id=TENANT,
        lead_id=lead.id,
        to_status=LeadStatus.QUALIFIED,
        clock=FixedClock(),
    )
    assert lead.status == LeadStatus.QUALIFIED.value


def test_origin_is_append_only_and_exact_source_identity_replays(db: Session) -> None:
    lead = _lead(db)
    command = CaptureLeadOriginCommand(
        TENANT,
        lead.id,
        "reviewed_import",
        "legacy.sales-import",
        "batch-18:row-7",
        "row-7",
        FixedClock().now(),
        {"source_revision": "f64946f"},
    )
    assert capture_lead_origin(db, command).id == capture_lead_origin(db, command).id
    assert len(db.scalars(select(LeadOrigin)).all()) == 1


def test_quote_authoring_has_exact_money_and_ordered_lines(db: Session) -> None:
    quote = _author(db)
    assert (quote.currency, quote.subtotal) == ("NGN", Decimal("250.01"))
    assert (quote.discount_amount, quote.tax_total, quote.total) == (
        Decimal("25.00"),
        Decimal("16.88"),
        Decimal("241.89"),
    )
    assert [(line.position, line.description) for line in quote.lines] == [
        (1, "Dedicated internet"),
        (2, "Installation"),
    ]
    assert sum((line.amount for line in quote.lines), Decimal("0")) == quote.total


def test_discount_changes_append_a_revision(db: Session) -> None:
    quote = _author(db)
    outcome = change_quote_discount(
        db,
        ChangeQuoteDiscountCommand(
            TENANT,
            uuid.uuid4(),
            quote.id,
            ACTOR,
            quote.discount_revision,
            DiscountInput(DiscountType.FIXED_AMOUNT, Decimal("20"), "exception"),
        ),
        actor_port=ActorPort(),
        clock=FixedClock(),
    )
    assert outcome.revision == 2
    assert quote.discount_amount == Decimal("20.00")
    assert len(db.scalars(select(QuoteDiscountRevision)).all()) == 2


def test_acceptance_emits_one_product_neutral_handoff_and_replays(db: Session) -> None:
    quote = _author(db)
    output = RecordingOutput()
    command = AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR, "sales-1")
    first = accept_quote(
        db,
        command,
        actor_port=ActorPort(),
        subject_port=SubjectPort(),
        output=output,
        clock=FixedClock(),
    )
    second = accept_quote(
        db,
        command,
        actor_port=ActorPort(),
        subject_port=SubjectPort(),
        output=output,
        clock=FixedClock(),
    )
    assert first.event_id == second.event_id
    assert second.replayed
    assert [kind for _, kind, _ in output.events].count("sales.accepted-quote.v2") == 1
    payload = output.events[0][2]
    assert payload["schema_version"] == 1
    assert payload["accepted_snapshot_sha256"] == first.accepted_snapshot_sha256
    assert payload["sales_subject"] == {
        "kind": "party",
        "opaque_id": "party-9",
        "version": "3",
    }
    assert {
        "sales_order_id",
        "project_id",
        "work_order_id",
        "invoice_id",
        "subscription_id",
        "subscriber_id",
    }.isdisjoint(payload)


def test_second_accept_command_converges_on_same_output(db: Session) -> None:
    quote = _author(db)
    output = RecordingOutput()
    first = accept_quote(
        db,
        AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
        actor_port=ActorPort(),
        subject_port=SubjectPort(),
        output=output,
        clock=FixedClock(),
    )
    second = accept_quote(
        db,
        AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
        actor_port=ActorPort(),
        subject_port=SubjectPort(),
        output=output,
        clock=FixedClock(),
    )
    assert second.event_id == first.event_id
    assert second.replayed
    assert [kind for _, kind, _ in output.events].count("sales.accepted-quote.v2") == 1


def test_accepted_quote_refuses_every_service_mutation(db: Session) -> None:
    quote = _author(db)
    accept_quote(
        db,
        AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
        actor_port=ActorPort(),
        subject_port=SubjectPort(),
        output=RecordingOutput(),
        clock=FixedClock(),
    )
    with pytest.raises(AcceptedQuoteImmutable) as error:
        update_quote(db, tenant_id=TENANT, quote_id=quote.id, notes="changed")
    assert error.value.code == "sales.accepted_quote_immutable"


def test_expired_quote_is_refused_before_output(db: Session) -> None:
    quote = _author(db, expires_at=FixedClock().now() - timedelta(seconds=1))
    output = RecordingOutput()
    with pytest.raises(InvalidSalesTransition, match="expired"):
        accept_quote(
            db,
            AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
            actor_port=ActorPort(),
            subject_port=SubjectPort(),
            output=output,
            clock=FixedClock(),
        )
    assert output.events == []


def test_output_failure_rolls_back_with_callers_transaction(db: Session) -> None:
    quote = _author(db)
    db.commit()
    with pytest.raises(RuntimeError, match="output unavailable"):
        accept_quote(
            db,
            AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
            actor_port=ActorPort(),
            subject_port=SubjectPort(),
            output=RecordingOutput(fail=True),
            clock=FixedClock(),
        )
    db.rollback()
    db.expire_all()
    persisted = db.get(Quote, quote.id)
    assert persisted is not None
    assert persisted.status == QuoteStatus.SENT.value
    assert persisted.accepted_event_id is None


def test_cross_tenant_ids_are_indistinguishable_from_missing(db: Session) -> None:
    quote = _author(db)
    with pytest.raises(SalesNotFound, match="not found"):
        transition_quote(
            db,
            tenant_id=OTHER_TENANT,
            quote_id=quote.id,
            to_status=QuoteStatus.SENT,
            clock=FixedClock(),
        )


# Shared, product-neutral consumer helpers. Producer output is the fixture;
# neither ERP nor Sub needs a local serializer or pricing recomputation.
def _wire_line(payload: dict[str, object], position: int) -> dict[str, object]:
    return cast(list[dict[str, object]], payload["lines"])[position]


def _wire_identity(payload: dict[str, object], field: str) -> dict[str, object]:
    return cast(dict[str, object], payload[field])


def _consumer_handoff_payload(db: Session) -> dict[str, object]:
    quote = _author(db)
    output = RecordingOutput()
    accept_quote(
        db,
        AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR, "consumer-proof"),
        actor_port=ActorPort(),
        subject_port=SubjectPort(),
        output=output,
        clock=FixedClock(),
    )
    return dict(output.events[0][2])


def test_shared_consumer_parser_roundtrips_real_producer_without_wire_changes(
    db: Session,
) -> None:
    import json
    from dataclasses import asdict, replace

    from dotmac_sales import ACCEPTED_QUOTE_DIGEST_DOMAIN_V2, AcceptedQuoteHandoffV2
    from dotmac_sales.contracts import canonical_digest

    payload = _consumer_handoff_payload(db)
    before = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    parsed = AcceptedQuoteHandoffV2.from_payload(payload)
    assert parsed.as_payload() == payload
    # Historical v1 serialized asdict through str(UUID/datetime/Decimal).
    # Compare unsorted JSON too, so root/line key order cannot drift silently.
    plain = replace(
        parsed,
        accepted_by=dict(parsed.accepted_by),
        sales_subject=dict(parsed.sales_subject),
    )
    legacy_payload = json.loads(json.dumps(asdict(plain), default=str))
    assert json.dumps(parsed.as_payload()) == json.dumps(legacy_payload)
    assert (
        json.dumps(parsed.as_payload(), sort_keys=True, separators=(",", ":")) == before
    )
    assert parsed.total == "241.89" and parsed.subtotal == "250.01"
    assert parsed.lines[0].unit_price == "100.005"
    assert parsed.lines[0].catalogue_ref == "offer:dia:v4"
    assert parsed.lines[1].catalogue_ref is None
    assert parsed.sales_subject == {
        "kind": "party",
        "opaque_id": "party-9",
        "version": "3",
    }
    unsigned = dict(payload)
    unsigned.pop("accepted_snapshot_sha256")
    assert ACCEPTED_QUOTE_DIGEST_DOMAIN_V2 == "dotmac.sales.accepted-quote.v2"
    assert (
        canonical_digest(unsigned, domain=ACCEPTED_QUOTE_DIGEST_DOMAIN_V2)
        == parsed.accepted_snapshot_sha256
    )
    assert len(payload) == 16 and len(_wire_line(payload, 0)) == 11
    # Parsing copies nested identity data: mutation of a decoded JSON object
    # after verification cannot mutate the verified handoff.
    _wire_identity(payload, "accepted_by")["opaque_id"] = "changed"
    assert parsed.accepted_by["opaque_id"] != "changed"


@pytest.mark.parametrize(
    "field", ["total", "tenant_id", "quote_id", "event_id", "sales_subject_label"]
)
def test_shared_parser_refuses_tampered_producer_payload(
    db: Session, field: str
) -> None:
    from dotmac_sales import AcceptedQuoteHandoffV2, InvalidAcceptedQuotePayload

    payload = _consumer_handoff_payload(db)
    payload[field] = str(uuid.uuid4()) if field.endswith("_id") else "999.99"
    with pytest.raises(InvalidAcceptedQuotePayload, match="digest_mismatch"):
        AcceptedQuoteHandoffV2.from_payload(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", True),
        ("schema_version", 2),
        ("event_id", "not-a-uuid"),
        ("event_id", uuid.UUID(int=1)),
        ("accepted_at", "2026-08-18 12:00:00"),
        ("accepted_at", "2026-08-18T12:00:00Z"),
        ("total", 241.89),
        ("total", Decimal("241.89")),
        ("total", "NaN"),
        ("total", "Infinity"),
        ("total", "2.4189E+2"),
        ("total", " 241.89"),
        ("total", "+241.89"),
        ("accepted_by", {"kind": "party", "opaque_id": "a", "extra": "x"}),
        ("sales_subject", {"kind": "party", "opaque_id": "s"}),
        ("sales_subject", {"kind": "party", "opaque_id": "s", "version": 1}),
        ("lines", []),
        ("lines", "not-an-array"),
    ],
)
def test_shared_parser_validates_shape_even_with_recomputed_digest(
    db: Session, field: str, value: object
) -> None:
    from dotmac_sales import (
        ACCEPTED_QUOTE_DIGEST_DOMAIN_V2,
        AcceptedQuoteHandoffV2,
        InvalidAcceptedQuotePayload,
    )
    from dotmac_sales.contracts import canonical_digest

    payload = _consumer_handoff_payload(db)
    payload[field] = value
    unsigned = dict(payload)
    unsigned.pop("accepted_snapshot_sha256")
    payload["accepted_snapshot_sha256"] = canonical_digest(
        unsigned, domain=ACCEPTED_QUOTE_DIGEST_DOMAIN_V2
    )
    with pytest.raises(InvalidAcceptedQuotePayload):
        AcceptedQuoteHandoffV2.from_payload(payload)


@pytest.mark.parametrize(
    "change",
    [
        "extra",
        "missing",
        "nested_extra",
        "duplicate_id",
        "duplicate_position",
        "float_quantity",
    ],
)
def test_shared_parser_refuses_ambiguous_shape_and_lines(
    db: Session, change: str
) -> None:
    import copy

    from dotmac_sales import (
        ACCEPTED_QUOTE_DIGEST_DOMAIN_V2,
        AcceptedQuoteHandoffV2,
        InvalidAcceptedQuotePayload,
    )
    from dotmac_sales.contracts import canonical_digest

    payload = copy.deepcopy(_consumer_handoff_payload(db))
    if change == "extra":
        payload["subscription_id"] = str(uuid.uuid4())
    elif change == "missing":
        payload.pop("currency")
    elif change == "nested_extra":
        _wire_line(payload, 0)["service_id"] = str(uuid.uuid4())
    elif change == "duplicate_id":
        _wire_line(payload, 1)["line_id"] = _wire_line(payload, 0)["line_id"]
    elif change == "duplicate_position":
        _wire_line(payload, 1)["position"] = _wire_line(payload, 0)["position"]
    else:
        _wire_line(payload, 0)["quantity"] = 2.0
    unsigned = dict(payload)
    unsigned.pop("accepted_snapshot_sha256")
    payload["accepted_snapshot_sha256"] = canonical_digest(
        unsigned, domain=ACCEPTED_QUOTE_DIGEST_DOMAIN_V2
    )
    with pytest.raises(InvalidAcceptedQuotePayload):
        AcceptedQuoteHandoffV2.from_payload(payload)


def test_shared_parser_preserves_decimal_scale_and_opaque_references(
    db: Session,
) -> None:
    from dotmac_sales import ACCEPTED_QUOTE_DIGEST_DOMAIN_V2, AcceptedQuoteHandoffV2
    from dotmac_sales.contracts import canonical_digest

    payload = _consumer_handoff_payload(db)
    _wire_line(payload, 0)["quantity"] = "2.0000"
    _wire_line(payload, 0)["catalogue_ref"] = "opaque:vendor/value?version=7#item"
    _wire_identity(payload, "sales_subject")["opaque_id"] = "opaque:customer/one"
    unsigned = dict(payload)
    unsigned.pop("accepted_snapshot_sha256")
    payload["accepted_snapshot_sha256"] = canonical_digest(
        unsigned, domain=ACCEPTED_QUOTE_DIGEST_DOMAIN_V2
    )
    parsed = AcceptedQuoteHandoffV2.from_payload(payload)
    assert parsed.as_payload() == payload
    assert parsed.lines[0].quantity == "2.0000"
    assert parsed.lines[0].catalogue_ref == "opaque:vendor/value?version=7#item"


@pytest.mark.parametrize("section", ["line", "actor", "subject"])
def test_shared_parser_detects_nested_content_tampering(
    db: Session, section: str
) -> None:
    from dotmac_sales import AcceptedQuoteHandoffV2, InvalidAcceptedQuotePayload

    payload = _consumer_handoff_payload(db)
    if section == "line":
        _wire_line(payload, 0)["amount"] = "193.52"
    elif section == "actor":
        _wire_identity(payload, "accepted_by")["opaque_id"] = "other-actor"
    else:
        _wire_identity(payload, "sales_subject")["opaque_id"] = "other-customer"
    with pytest.raises(InvalidAcceptedQuotePayload, match="digest_mismatch"):
        AcceptedQuoteHandoffV2.from_payload(payload)


def test_parsed_identity_maps_and_payload_copies_cannot_change_verified_snapshot(
    db: Session,
) -> None:
    from dotmac_sales import AcceptedQuoteHandoffV2

    payload = _consumer_handoff_payload(db)
    parsed = AcceptedQuoteHandoffV2.from_payload(payload)
    original = parsed.as_payload()
    with pytest.raises(TypeError):
        cast(dict[str, str], parsed.accepted_by)["opaque_id"] = "forged"
    with pytest.raises(TypeError):
        cast(dict[str, str | None], parsed.sales_subject)["opaque_id"] = "forged"
    copy = parsed.as_payload()
    _wire_line(copy, 0)["amount"] = "999.99"
    _wire_identity(copy, "sales_subject")["opaque_id"] = "forged"
    assert parsed.as_payload() == original


def _resign(payload: dict[str, object]) -> dict[str, object]:
    from dotmac_sales import ACCEPTED_QUOTE_DIGEST_DOMAIN_V2
    from dotmac_sales.contracts import canonical_digest

    unsigned = dict(payload)
    unsigned.pop("accepted_snapshot_sha256")
    payload["accepted_snapshot_sha256"] = canonical_digest(
        unsigned, domain=ACCEPTED_QUOTE_DIGEST_DOMAIN_V2
    )
    return payload


def test_known_answer_digest_is_hashlib_over_literal_bytes() -> None:
    # Deliberately imports no Sales serialisation code: only the data constants.
    import hashlib

    from dotmac_sales.testing.accepted_quote_vectors import (
        ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES,
        ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256,
    )

    computed = hashlib.sha256(
        b"dotmac.sales.accepted-quote.v2\x00" + ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES
    ).hexdigest()
    assert (
        computed == ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256
    ), f"set ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256 to {computed}"


def test_sales_serialisation_agrees_with_the_literal_vector() -> None:
    import json

    from dotmac_sales import ACCEPTED_QUOTE_DIGEST_DOMAIN_V2, AcceptedQuoteHandoffV2
    from dotmac_sales.contracts import canonical_digest
    from dotmac_sales.testing import accepted_quote_vectors as vectors

    assert vectors.DIGEST_DOMAIN_V2 == ACCEPTED_QUOTE_DIGEST_DOMAIN_V2
    unsigned = vectors.valid_payload()
    unsigned.pop("accepted_snapshot_sha256")
    assert (
        json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()
        == vectors.ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES
    )
    # Typed parse and re-encode (UUID/datetime via str) yields the same bytes.
    typed = _resign(vectors.valid_payload())
    reencoded = AcceptedQuoteHandoffV2.from_payload(typed).as_payload()
    reencoded.pop("accepted_snapshot_sha256")
    assert json.loads(vectors.ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES) == reencoded
    assert (
        canonical_digest(unsigned, domain=ACCEPTED_QUOTE_DIGEST_DOMAIN_V2)
        == vectors.ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256
    )


def test_known_answer_vector_parses_and_variants_are_refused() -> None:
    from dotmac_sales import AcceptedQuoteHandoffV2, InvalidAcceptedQuotePayload
    from dotmac_sales.testing import accepted_quote_vectors as vectors

    parsed = AcceptedQuoteHandoffV2.from_payload(vectors.valid_payload())
    assert parsed.as_payload() == vectors.valid_payload()
    assert (parsed.currency, parsed.total) == ("NGN", "241.89")
    assert str(parsed.event_id) == vectors.ACCEPTED_QUOTE_VECTOR_EVENT_ID
    for variant in (vectors.changed_content_payload, vectors.bad_digest_payload):
        with pytest.raises(InvalidAcceptedQuotePayload, match="digest_mismatch"):
            AcceptedQuoteHandoffV2.from_payload(variant())


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        ("currency_lower", "invalid_currency"),
        ("currency_long", "invalid_currency"),
        ("positions_gap", "non_contiguous_line_positions"),
        ("positions_from_two", "non_contiguous_line_positions"),
        ("negative_line_amount", "negative_amount"),
        ("negative_line_discount", "negative_amount"),
        ("negative_root_discount", "negative_amount"),
        ("total_mismatch", "line_total_mismatch"),
    ],
)
def test_parser_semantic_checks_run_on_verified_snapshots(
    mutate: str, reason: str
) -> None:
    from dotmac_sales import AcceptedQuoteHandoffV2, InvalidAcceptedQuotePayload
    from dotmac_sales.testing import accepted_quote_vectors as vectors

    payload = vectors.valid_payload()
    first, second = (
        _wire_line(payload, 0),
        _wire_line(payload, 1),
    )
    if mutate == "currency_lower":
        payload["currency"] = "ngn"
    elif mutate == "currency_long":
        payload["currency"] = "NGNN"
    elif mutate == "positions_gap":
        second["position"] = 3
    elif mutate == "positions_from_two":
        first["position"], second["position"] = 2, 3
    elif mutate == "negative_line_amount":
        first["amount"] = "-193.51"
    elif mutate == "negative_line_discount":
        first["discount_amount"] = "-20.00"
    elif mutate == "negative_root_discount":
        payload["discount_amount"] = "-25.00"
    else:
        payload["total"] = "241.90"
    with pytest.raises(InvalidAcceptedQuotePayload) as caught:
        AcceptedQuoteHandoffV2.from_payload(_resign(payload))
    assert caught.value.reason == reason == str(caught.value)


def test_parser_reason_attribute_matches_message_for_shape_refusals() -> None:
    from dotmac_sales import AcceptedQuoteHandoffV2, InvalidAcceptedQuotePayload

    with pytest.raises(InvalidAcceptedQuotePayload) as caught:
        AcceptedQuoteHandoffV2.from_payload({})
    assert caught.value.reason == "invalid_payload_shape" == str(caught.value)


def test_allocation_never_yields_a_negative_share() -> None:
    from dotmac_sales.service import _allocate

    one = Decimal("1.00")
    zero = Decimal("0.00")
    cent = Decimal("0.01")
    # Zero-price last line must not absorb a residue (previously -0.01).
    assert _allocate(cent, [one, one, zero]) == [cent, zero, zero]
    # Rounding up on early lines must not drive the last share negative.
    shares = _allocate(Decimal("0.03"), [one] * 5)
    assert all(share >= zero for share in shares)
    assert sum(shares, zero) == Decimal("0.03")
    # Ordinary proportional split keeps total and HALF_UP semantics.
    assert _allocate(Decimal("25.00"), [Decimal("200.01"), Decimal("50.00")]) == [
        Decimal("20.00"),
        Decimal("5.00"),
    ]


def test_allocation_caps_each_share_at_its_weight_and_spills_backwards() -> None:
    from dotmac_sales.service import _allocate

    weights = [Decimal("0.03")] * 10 + [Decimal("0.01")]
    shares = _allocate(Decimal("0.15"), weights)
    assert shares == [Decimal("0.01")] * 8 + [
        Decimal("0.03"),
        Decimal("0.03"),
        Decimal("0.01"),
    ]
    assert sum(shares, Decimal("0")) == Decimal("0.15")


def test_allocation_grid_shares_are_within_bounds_and_sum_exactly() -> None:
    from itertools import product

    from dotmac_sales.service import _allocate

    zero = Decimal("0.00")
    values = [Decimal(v) for v in ("0.00", "0.01", "0.03", "1.00", "7.31")]
    for weights in product(values, repeat=4):
        weight_total = sum(weights, zero)
        for cents in range(0, int(weight_total * 100) + 1, 31):
            total = Decimal(cents) / 100
            if total > 0 and weight_total == 0:
                continue
            shares = _allocate(total, list(weights))
            assert sum(shares, zero) == total, (weights, total)
            assert all(zero <= s <= w for s, w in zip(shares, weights, strict=True)), (
                weights,
                total,
                shares,
            )


def test_producer_currency_is_ascii_only_like_the_parser() -> None:
    from dotmac_sales.service import _currency

    assert _currency(" ngn ") == "NGN"
    for bad in ("ñgn", "NG", "NGNN", "N1N"):
        with pytest.raises(ValueError):
            _currency(bad)


def test_accept_refuses_stored_splits_the_parser_would_refuse(db: Session) -> None:
    from dotmac_sales import SalesConflict

    quote = _author(db)
    quote.lines[0].discount_amount = Decimal("-1.00")
    db.flush()
    output = RecordingOutput()
    with pytest.raises(SalesConflict, match="negative_amount") as caught:
        accept_quote(
            db,
            AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
            actor_port=ActorPort(),
            subject_port=SubjectPort(),
            output=output,
            clock=FixedClock(),
        )
    assert getattr(caught.value, "reason", None) == "negative_amount"
    assert "change its discount" in str(caught.value)
    assert output.events == []


def test_accept_refuses_a_naive_clock_before_any_event(db: Session) -> None:
    from dotmac_sales import SalesConflict

    class NaiveClock:
        def now(self) -> datetime:
            return datetime(2026, 8, 18, 12, 0)

    quote = _author(db)
    output = RecordingOutput()
    with pytest.raises(SalesConflict, match="noncanonical_accepted_at") as caught:
        accept_quote(
            db,
            AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
            actor_port=ActorPort(),
            subject_port=SubjectPort(),
            output=output,
            clock=NaiveClock(),
        )
    assert getattr(caught.value, "reason", None) == "noncanonical_accepted_at"
    assert "clock or port output" in str(caught.value)
    assert output.events == []
    assert quote.status == QuoteStatus.SENT.value
    assert quote.accepted_event_id is None
    assert quote.accepted_handoff is None


def test_accept_refuses_a_non_string_subject_label_before_any_event(
    db: Session,
) -> None:
    from dotmac_sales import SalesConflict

    class NoLabelSubjects:
        def require_subject(
            self, *, tenant_id: uuid.UUID, subject: SalesSubjectRef
        ) -> SalesSubjectSnapshot:
            return SalesSubjectSnapshot(subject, cast(str, None))

    quote = _author(db)
    output = RecordingOutput()
    with pytest.raises(SalesConflict, match="expected_string") as caught:
        accept_quote(
            db,
            AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
            actor_port=ActorPort(),
            subject_port=NoLabelSubjects(),
            output=output,
            clock=FixedClock(),
        )
    assert getattr(caught.value, "reason", None) == "expected_string"
    assert output.events == []
    assert quote.status == QuoteStatus.SENT.value
    assert quote.accepted_event_id is None
    assert quote.accepted_handoff is None


def test_accept_refuses_a_non_string_actor_kind_before_any_event(
    db: Session,
) -> None:
    from dotmac_sales import SalesConflict

    class OddActors:
        def require_actor(
            self, *, tenant_id: uuid.UUID, actor: SalesActorRef
        ) -> SalesActorSnapshot:
            return SalesActorSnapshot(
                SalesActorRef(cast(str, None), actor.opaque_id), "Ada"
            )

    quote = _author(db)
    output = RecordingOutput()
    with pytest.raises(SalesConflict, match="expected_string"):
        accept_quote(
            db,
            AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
            actor_port=OddActors(),
            subject_port=SubjectPort(),
            output=output,
            clock=FixedClock(),
        )
    assert output.events == []
    assert quote.accepted_event_id is None


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        ("scale_line_amount", "invalid_money_scale"),
        ("scale_root_total", "invalid_money_scale"),
        ("scale_integer_subtotal", "invalid_money_scale"),
        ("negative_line_tax", "negative_amount"),
        ("negative_line_gross", "negative_amount"),
        ("negative_subtotal", "negative_amount"),
        ("negative_tax_total", "negative_amount"),
        ("zero_quantity", "invalid_quantity"),
        ("negative_quantity", "invalid_quantity"),
        ("negative_unit_price", "negative_amount"),
        ("subtotal_mismatch", "subtotal_mismatch"),
        ("discount_total_mismatch", "discount_total_mismatch"),
        ("tax_total_mismatch", "tax_total_mismatch"),
        ("line_amount_mismatch", "line_amount_mismatch"),
        ("total_identity_mismatch", "line_total_mismatch"),
    ],
)
def test_parser_money_invariants_hold_with_a_recomputed_digest(
    mutate: str, reason: str
) -> None:
    from dotmac_sales import AcceptedQuoteHandoffV2, InvalidAcceptedQuotePayload
    from dotmac_sales.testing import accepted_quote_vectors as vectors

    payload = vectors.valid_payload()
    first = _wire_line(payload, 0)
    if mutate == "scale_line_amount":
        first["amount"] = "193.5100"
    elif mutate == "scale_root_total":
        payload["total"] = "241.890"
    elif mutate == "scale_integer_subtotal":
        payload["subtotal"] = "250"
    elif mutate == "negative_line_tax":
        first["tax_amount"] = "-13.50"
    elif mutate == "negative_line_gross":
        first["gross_amount"] = "-200.01"
    elif mutate == "negative_subtotal":
        payload["subtotal"] = "-250.01"
    elif mutate == "negative_tax_total":
        payload["tax_total"] = "-16.88"
    elif mutate == "zero_quantity":
        first["quantity"] = "0.000000"
    elif mutate == "negative_quantity":
        first["quantity"] = "-1.000000"
    elif mutate == "negative_unit_price":
        first["unit_price"] = "-100.005000"
    elif mutate == "subtotal_mismatch":
        payload["subtotal"] = "250.02"
    elif mutate == "discount_total_mismatch":
        payload["discount_amount"] = "25.01"
    elif mutate == "tax_total_mismatch":
        payload["tax_total"] = "16.89"
    elif mutate == "line_amount_mismatch":
        first["amount"] = "193.52"
    else:
        payload["total"] = "241.88"
    with pytest.raises(InvalidAcceptedQuotePayload) as caught:
        AcceptedQuoteHandoffV2.from_payload(_resign(payload))
    assert caught.value.reason == reason == str(caught.value)


def test_every_raised_payload_reason_is_in_the_public_set() -> None:
    import ast
    import inspect

    from dotmac_sales import ACCEPTED_QUOTE_PAYLOAD_REASONS, contracts, service

    assert isinstance(ACCEPTED_QUOTE_PAYLOAD_REASONS, frozenset)
    named = {
        value for name, value in vars(contracts).items() if name.startswith("REASON_")
    }
    assert named == ACCEPTED_QUOTE_PAYLOAD_REASONS
    raised: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(contracts))):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "InvalidAcceptedQuotePayload"
        ):
            (arg,) = node.args
            # Always a named constant; a string literal here would be a new,
            # unenumerated reason.
            assert isinstance(arg, ast.Name), ast.dump(arg)
            raised.add(getattr(contracts, arg.id))
    assert raised == ACCEPTED_QUOTE_PAYLOAD_REASONS
    for node in ast.walk(ast.parse(inspect.getsource(service))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "InvalidAcceptedQuotePayload"


def test_accepted_quote_without_event_is_refused_never_synthesised(
    db: Session,
) -> None:
    from dotmac_sales import AcceptedQuoteWithoutEvent, SalesConflict

    quote = _author(db)
    # Imported history: status written directly, no accept_quote event row.
    quote.status = QuoteStatus.ACCEPTED.value
    db.flush()
    output = RecordingOutput()
    with pytest.raises(
        AcceptedQuoteWithoutEvent, match="accepted_quote_without_event"
    ) as caught:
        accept_quote(
            db,
            AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
            actor_port=ActorPort(),
            subject_port=SubjectPort(),
            output=output,
            clock=FixedClock(),
        )
    assert isinstance(caught.value, SalesConflict)
    assert caught.value.reason == "accepted_quote_without_event"
    assert output.events == []
    assert quote.accepted_event_id is None
    assert quote.accepted_handoff is None
    assert quote.accepted_snapshot_sha256 is None


def test_allocation_refuses_a_total_above_the_sum_of_weights() -> None:
    from dotmac_sales.service import _allocate

    with pytest.raises(ValueError, match="exceeds"):
        _allocate(Decimal("0.05"), [Decimal("0.03"), Decimal("0.01")])


def test_v2_known_answer_digest_is_hashlib_over_literal_bytes() -> None:
    # Imports only data constants; no Sales serialisation code.
    import hashlib

    from dotmac_sales.testing.accepted_quote_vectors import (
        ACCEPTED_QUOTE_VECTOR_SECOND_CANONICAL_BYTES,
        ACCEPTED_QUOTE_VECTOR_SECOND_SNAPSHOT_SHA256,
    )

    computed = hashlib.sha256(
        b"dotmac.sales.accepted-quote.v2\x00"
        + ACCEPTED_QUOTE_VECTOR_SECOND_CANONICAL_BYTES
    ).hexdigest()
    assert (
        computed == ACCEPTED_QUOTE_VECTOR_SECOND_SNAPSHOT_SHA256
    ), f"set ACCEPTED_QUOTE_VECTOR_SECOND_SNAPSHOT_SHA256 to {computed}"


def test_v2_producer_output_agrees_with_the_literal_vector(db: Session) -> None:
    import json

    from dotmac_sales import (
        AcceptedQuoteHandoffV2,
        CreateLeadCommand,
        SalesActorRef,
        SalesActorSnapshot,
        SalesSubjectRef,
        SalesSubjectSnapshot,
    )
    from dotmac_sales.testing import accepted_quote_vectors as vectors

    tenant = uuid.UUID(vectors.ACCEPTED_QUOTE_VECTOR_SECOND_TENANT_ID)
    quote_id = uuid.UUID(vectors.ACCEPTED_QUOTE_VECTOR_SECOND_QUOTE_ID)
    actor = SalesActorRef("user", "user-v2")
    subject = SalesSubjectRef(
        vectors.ACCEPTED_QUOTE_VECTOR_SECOND_SUBJECT_KIND,
        vectors.ACCEPTED_QUOTE_VECTOR_SECOND_SUBJECT_OPAQUE_ID,
        "1",
    )

    class V2Actors:
        def require_actor(
            self, *, tenant_id: uuid.UUID, actor: SalesActorRef
        ) -> SalesActorSnapshot:
            assert tenant_id == tenant
            return SalesActorSnapshot(actor, "Grace")

    class V2Subjects:
        def require_subject(
            self, *, tenant_id: uuid.UUID, subject: SalesSubjectRef
        ) -> SalesSubjectSnapshot:
            assert tenant_id == tenant
            return SalesSubjectSnapshot(subject, "Example Customer V2 Ltd")

    class V2Clock:
        def now(self) -> datetime:
            return datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

    class V2Output:
        def __init__(self) -> None:
            self.payloads: list[dict[str, object]] = []

        def stage(
            self,
            db: object,
            *,
            tenant_id: uuid.UUID,
            event_type: str,
            event_id: uuid.UUID,
            payload: Mapping[str, object],
            correlation_id: str | None,
        ) -> None:
            del db, tenant_id, event_type, event_id, correlation_id
            self.payloads.append(dict(payload))

    pipeline = create_pipeline(db, CreatePipelineCommand(tenant, "Direct Sales"))
    stage = create_stage(
        db, CreateStageCommand(tenant, pipeline.id, "Qualified", 20, 70)
    )
    lead = create_lead(
        db,
        CreateLeadCommand(
            tenant,
            subject,
            "Lagos branch",
            pipeline.id,
            stage.id,
            "NGN",
            Decimal("125000.00"),
        ),
        subject_port=V2Subjects(),
    )
    quote = author_quote(
        db,
        AuthorQuoteCommand(
            tenant_id=tenant,
            command_id=uuid.uuid4(),
            quote_id=quote_id,
            actor=actor,
            lead_id=lead.id,
            status=QuoteStatus.SENT,
            currency="NGN",
            lines=(
                QuoteLineDraft(
                    "Dedicated internet",
                    Decimal("2"),
                    Decimal("100.005"),
                    "offer:dia:v5",
                    "price:dia:2026-12-15",
                ),
                QuoteLineDraft(
                    "Installation",
                    Decimal("1"),
                    Decimal("50"),
                    "offer:install:v1",
                    "price:install:2026-12-15",
                ),
            ),
            discount=DiscountInput(
                DiscountType.PERCENTAGE, Decimal("10"), "launch offer"
            ),
            tax_rate=Decimal("7.5"),
        ),
        actor_port=V2Actors(),
        subject_port=V2Subjects(),
        clock=V2Clock(),
    )
    output = V2Output()
    accept_quote(
        db,
        AcceptQuoteCommand(tenant, uuid.uuid4(), quote.id, actor),
        actor_port=V2Actors(),
        subject_port=V2Subjects(),
        output=output,
        clock=V2Clock(),
    )
    produced = output.payloads[0]
    # The producer's own digest verifies over its own random ids.
    AcceptedQuoteHandoffV2.from_payload(produced)
    expected = vectors.second_valid_payload()
    expected.pop("accepted_snapshot_sha256")
    produced.pop("accepted_snapshot_sha256")
    # Producer-generated ids are random; substitute only those, and the
    # in-session decimal spelling of quantity/unit_price (a PostgreSQL reload
    # gives Numeric(18,6)), after checking they are numerically equal.
    produced["event_id"] = expected["event_id"]
    produced["lead_id"] = expected["lead_id"]
    produced_lines = cast(list[dict[str, object]], produced["lines"])
    expected_lines = cast(list[dict[str, object]], expected["lines"])
    for got, want in zip(produced_lines, expected_lines, strict=True):
        got["line_id"] = want["line_id"]
        for key in ("quantity", "unit_price"):
            assert Decimal(str(got[key])) == Decimal(str(want[key]))
            got[key] = want[key]
    assert (
        json.dumps(produced, sort_keys=True, separators=(",", ":")).encode()
        == vectors.ACCEPTED_QUOTE_VECTOR_SECOND_CANONICAL_BYTES
    )


def test_v2_parses_and_variants_behave_as_documented() -> None:
    from dotmac_sales import AcceptedQuoteHandoffV2, InvalidAcceptedQuotePayload
    from dotmac_sales.testing import accepted_quote_vectors as vectors

    parsed = AcceptedQuoteHandoffV2.from_payload(vectors.second_valid_payload())
    assert parsed.as_payload() == vectors.second_valid_payload()
    assert (parsed.currency, parsed.total) == ("NGN", "241.89")
    assert all(
        line.catalogue_ref and line.pricing_snapshot_ref for line in parsed.lines
    )
    assert all(Decimal(line.discount_amount) > 0 for line in parsed.lines)
    assert (
        parsed.sales_subject["kind"]
        == vectors.ACCEPTED_QUOTE_VECTOR_SECOND_SUBJECT_KIND
    )
    assert (
        parsed.sales_subject["opaque_id"]
        == vectors.ACCEPTED_QUOTE_VECTOR_SECOND_SUBJECT_OPAQUE_ID
    )
    # Stale digest: refused by the parser.
    with pytest.raises(InvalidAcceptedQuotePayload, match="digest_mismatch"):
        AcceptedQuoteHandoffV2.from_payload(
            vectors.second_changed_content_stale_digest_payload()
        )
    # Recomputed digest: the parser accepts; the receiver must refuse by ledger.
    changed = vectors.second_changed_content_recomputed_digest_payload()
    changed_parsed = AcceptedQuoteHandoffV2.from_payload(changed)
    assert changed_parsed.event_id == parsed.event_id
    assert changed_parsed.accepted_snapshot_sha256 != parsed.accepted_snapshot_sha256
    # Second event for the same quote: valid, different event id.
    other = AcceptedQuoteHandoffV2.from_payload(
        vectors.second_vector_other_event_same_quote_payload()
    )
    assert (other.tenant_id, other.quote_id) == (parsed.tenant_id, parsed.quote_id)
    assert str(other.event_id) == vectors.ACCEPTED_QUOTE_VECTOR_SECOND_OTHER_EVENT_ID
    assert other.event_id != parsed.event_id


def test_an_accepted_quote_becomes_one_order_and_the_customer_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lead for a person or company: nothing is typed again, the link stays."""
    party, account = uuid.uuid4(), uuid.uuid4()
    asked: list[uuid.UUID] = []

    class Customers:
        def customer_for(self, db, *, tenant_id, party_id, actor) -> uuid.UUID:
            asked.append(party_id)
            return account

    monkeypatch.setitem(globals(), "SUBJECT", SalesSubjectRef("party", str(party)))
    quote = _author(db)
    command = AcceptQuoteCommand(
        TENANT, uuid.uuid4(), quote.id, SalesActorRef("staff", str(uuid.uuid4()))
    )
    for _ in range(2):
        accept_quote(
            db,
            command,
            actor_port=ActorPort(),
            subject_port=SubjectPort(),
            output=RecordingOutput(),
            customers=Customers(),
            clock=FixedClock(),
        )
    order = order_of_quote(db, tenant_id=TENANT, quote_id=quote.id)
    assert asked == [party]
    assert order.customer_ref == account and order.total == quote.total
    assert quote.lead.status == "won"
    assert len(db.scalars(select(SalesOrder)).all()) == 1


def test_a_draft_quote_is_not_accepted_by_the_service_either(db: Session) -> None:
    quote = _author(db, status=QuoteStatus.DRAFT)
    output = RecordingOutput()
    with pytest.raises(InvalidSalesTransition):
        accept_quote(
            db,
            AcceptQuoteCommand(TENANT, uuid.uuid4(), quote.id, ACTOR),
            actor_port=ActorPort(),
            subject_port=SubjectPort(),
            output=output,
            clock=FixedClock(),
        )
    assert output.events == []


def test_vat_typed_by_hand_is_shared_over_the_lines(db: Session) -> None:
    quote = _author(db, status=QuoteStatus.DRAFT)
    quote.tax_by_hand = True
    quote.tax_total = Decimal("12.34")
    service._recalculate(quote)
    assert sum(line.tax_amount for line in quote.lines) == Decimal("12.34")
    assert quote.total == quote.subtotal - quote.discount_amount + Decimal("12.34")
    quote.tax_total = quote.subtotal * 2
    with pytest.raises(ValueError, match="allocation"):
        service._recalculate(quote)


def test_a_quote_is_for_a_lead_or_a_customer_not_both(db: Session) -> None:
    lead = _lead(db)
    for lead_id, customer_id in ((None, None), (lead.id, uuid.uuid4())):
        with pytest.raises(ValueError, match="lead or for a customer"):
            author_quote(
                db,
                AuthorQuoteCommand(
                    tenant_id=TENANT,
                    command_id=uuid.uuid4(),
                    quote_id=uuid.uuid4(),
                    actor=ACTOR,
                    lead_id=lead_id,
                    customer_id=customer_id,
                    status=QuoteStatus.DRAFT,
                    currency="NGN",
                    lines=(QuoteLineDraft("Internet", Decimal("1"), Decimal("1")),),
                ),
                actor_port=ActorPort(),
                subject_port=SubjectPort(),
                clock=FixedClock(),
            )


def test_typing_vat_is_a_right_nobody_has_until_given() -> None:
    from dotmac_sales.manifest import module

    rights = {
        item.code: item.default_roles
        for item in module.permissions
        if item.code in ("sales.quote.type_vat", "sales.quote.vat_from_lines")
    }
    assert rights == {code: (code,) for code in rights}
    assert len(rights) == 2

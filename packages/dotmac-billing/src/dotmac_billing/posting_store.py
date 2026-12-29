"""Persistence and emission of posting consequences (GAP-7 B1, tenant plane).

``emit_posting_consequence`` is called from the fact choke point
(``service._post_group``) right after the accounting fact is written. It builds a
``FactView`` from the typed fact and the rows just written, loads what the
decomposition needs (``_DbSource``), runs the pure ``project``, persists the
settled-tax movements and the consequence, and enqueues the outbox event
``billing.posting.consequence.v1`` -- all in the caller's transaction, so a fact
without its consequence cannot commit and a refused projection rolls the money
command back. Nothing here repairs, corrects or backfills anything.

The platform plane has no accounting intake binding (the intake scope is a
tenant): a platform-plane fact writes no consequence, by declaration
(``PLATFORM_PLANE_PROJECTED = False``) and a test.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotmac_kernel import command_guard
from dotmac_kernel.booking import has_books
from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_day
from dotmac_posting_contracts import (
    ASSET_SALE,
    DESTINATION,
    SOURCE,
    TAX_CODE_ID,
    TAX_EVIDENCE_MISMATCH,
    TREATMENT_CODE,
    UNKEYED_REASON,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing import posting_vat as vat
from dotmac_billing.asset_sales import ASSET_SALE_ACCOUNT_POINT
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.payment_banks import bank_of
from dotmac_billing.posting_contract import (
    NO_POSTING,
    OPENING,
    ConsequenceLine,
    OpeningInfo,
    PostingConsequence,
    PostingContractError,
    SourceIdentity,
    sequence_parts,
)
from dotmac_billing.posting_projection import (
    UNPROJECTED,
    AllocRow,
    DocPlan,
    FactView,
    LateItemView,
    NewPosition,
    NonCashView,
    Predecessor,
    ProjectionRefused,
    VarianceView,
    VatState,
    WithholdingView,
    carried_before,
    project,
)

if TYPE_CHECKING:
    pass

OUTBOX_EVENT_TYPE: Final = "billing.posting.consequence.v1"
PLATFORM_PLANE_PROJECTED: Final = False


@dataclass(frozen=True, slots=True)
class PayBackLine:
    """One step of paying credit back: "asked" or "paid". "owed" and "loss" are
    what a provider or a bank took although it had been paid back already: the
    customer's debt on "to be paid back", or our loss. Billing keeps each."""

    what: str
    amount: Decimal
    request_ref: str
    settlement_id: UUID
    cash_ref: str = ""
    asked_group_id: UUID | None = None
    #: "owed" and "loss": the entry of the return they belong to; None on the
    #: first of them where the return has no other entry.
    return_group_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ProjectionHint:
    """Structural ids the typed fact does not carry (never from ``source_ref``)."""

    document_id: UUID | None = None
    settlement_id: UUID | None = None
    #: Set only by the hold-admission path (the V5 import and its V6 variances in
    #: the same command): the held partition's account id. The consequence is then
    #: admitted ``held_release``; it must equal the fact's billing account.
    held_release_partition: UUID | None = None
    pay_back: PayBackLine | None = None


def _sv() -> Any:  # lazy: service imports this module
    from dotmac_billing import service

    return service


def booking_day(db: Session, tenant_id: UUID, occurred_at: datetime) -> date:
    """The day this posting is booked on, settled now and kept with it, so an
    order sent later carries the same day: the date on the document, else the
    company's day."""
    given: date | None = db.info.get(_sv().DOCUMENT_DATE)
    return given or company_day(db, tenant_id, occurred_at)


def _doc_date(instant: datetime, tz_name: str) -> date:
    try:
        zone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    return instant.astimezone(zone).date()


def _remaining_deferral(
    taxes: dict[vat.TaxKey, Decimal],
    grand_total: Decimal,
    open_amount: Decimal,
    minor_units: int,
) -> dict[vat.TaxKey, Decimal]:
    """The deferral an imported item still carries: tax pro rata to its open."""
    if grand_total <= 0 or open_amount <= 0 or not taxes:
        return {}
    wanted = vat.quantize(
        open_amount * sum(taxes.values(), Decimal(0)) / grand_total, minor_units
    )
    return vat.apportion(wanted, {k: v for k, v in taxes.items() if v > 0}, minor_units)


class _DbSource:
    def __init__(self, db: Session, scope: TenantScope) -> None:
        self.db = db
        self.scope = scope
        self.sv = _sv()
        self.plane = self.sv._models(scope)

    # ----------------------------------------------------------- documents
    def _rows(self, model: Any, *where: Any) -> list[Any]:
        stmt = self.sv._where_scope(select(model).where(*where), self.scope, model)
        return list(self.db.execute(stmt).scalars())

    def _obligation_taxes(
        self, obligation: Any
    ) -> dict[vat.TaxKey, tuple[Decimal, str | None]]:
        out: dict[vat.TaxKey, tuple[Decimal, str | None]] = {}
        sv = self.sv
        if obligation.tax_evidence is not None:
            money = sv._money(
                obligation.tax_amount, obligation.currency, obligation.minor_units
            )
            for item in sv._decode_tax_evidence(
                obligation.tax_evidence, scope=self.scope, tax_amount=money
            ):
                if item.purpose != "invoice_tax":
                    continue
                for component in item.determination.components:
                    key = vat.TaxKey(TAX_CODE_ID, str(component.tax_code_id))
                    amount, _ = out.get(key, (Decimal(0), None))
                    out[key] = (
                        amount + component.tax_amount.amount,
                        component.treatment_code,
                    )
            return out
        for row in self._rows(
            self.plane.tax, self.plane.tax.obligation_id == obligation.id
        ):
            key = vat.TaxKey(TREATMENT_CODE, row.treatment_code)
            amount, _ = out.get(key, (Decimal(0), None))
            out[key] = (amount + row.tax_amount, None)
        return out

    def document_plan(self, document_id: UUID, *, strict: bool = True) -> DocPlan:
        sv, plane = self.sv, self.plane
        document = sv._one(
            self.db, scope=self.scope, model=plane.document, row_id=document_id
        )
        if document.issued_at is None:
            raise ProjectionRefused(
                "posting_document_unresolved", "document is not issued"
            )
        issued_on = _doc_date(document.issued_at, document.timezone)
        taxes: dict[vat.TaxKey, tuple[Decimal, str | None]] = {}
        revenue: dict[str | None, list[Decimal]] = {}
        for row in self._rows(plane.tax, plane.tax.document_id == document.id):
            key = vat.TaxKey(TREATMENT_CODE, row.treatment_code)
            amount, _ = taxes.get(key, (Decimal(0), None))
            taxes[key] = (amount + row.tax_amount, None)
        if document.document_kind != "credit_note":
            lines = self._rows(plane.line, plane.line.document_id == document.id)
            for line in sorted(lines, key=lambda x: x.line_number):
                obligation_id = line.obligation_id or document.obligation_id
                if obligation_id is None:
                    # No obligation, so no charge component: state it structurally.
                    bucket = revenue.setdefault(None, [Decimal(0), Decimal(0)])
                    bucket[0] += line.pre_tax_amount
                    continue
                obligation = sv._one(
                    self.db,
                    scope=self.scope,
                    model=plane.obligation,
                    row_id=obligation_id,
                )
                discount = sum(
                    (d.amount.amount for d in sv._obligation_discounts(obligation)),
                    Decimal(0),
                )
                bucket = revenue.setdefault(
                    obligation.charge_component, [Decimal(0), Decimal(0)]
                )
                bucket[0] += line.pre_tax_amount
                bucket[1] += discount
                for key, (tax, treatment) in self._obligation_taxes(obligation).items():
                    amount, _ = taxes.get(key, (Decimal(0), None))
                    taxes[key] = (amount + tax, treatment)
            explained = sum((t for t, _ in taxes.values()), Decimal(0))
            if strict and explained != document.tax_total:
                # The keyed evidence disagrees with the header the receivable
                # states: the header is stated, under an explicit unkeyed code.
                taxes = {}
                if document.tax_total:
                    key = vat.TaxKey(UNKEYED_REASON, TAX_EVIDENCE_MISMATCH)
                    taxes[key] = (document.tax_total, None)
        corrects: dict[str, Any] = {}
        if document.document_kind == "credit_note" and document.credits_document_id:
            corrects = self._corrects(document)
        return DocPlan(
            document.id,
            document.document_kind,
            issued_on,
            document.grand_total,
            document.credits_document_id,
            tuple(
                (cls, v[0], v[1])
                for cls, v in sorted(
                    revenue.items(), key=lambda i: (i[0] is None, i[0] or "")
                )
            ),
            taxes,
            **corrects,
        )

    def _line_class(self, line_id: UUID, invoice: Any) -> str | None:
        plane = self.plane
        line = self.sv._one(self.db, scope=self.scope, model=plane.line, row_id=line_id)
        obligation_id = line.obligation_id or invoice.obligation_id
        if obligation_id is None:
            return None
        return str(
            self.sv._one(
                self.db,
                scope=self.scope,
                model=plane.obligation,
                row_id=obligation_id,
            ).charge_component
        )

    def _named_line(self, note: Any) -> UUID | None:
        """The invoice line a credit note corrects; None: the whole invoice."""
        for line in self._rows(self.plane.line, self.plane.line.document_id == note.id):
            if (named := getattr(line, "credits_line_id", None)) is not None:
                return UUID(str(named))
        return None

    def carried(
        self, invoice: Any, until: tuple[Any, bool, str] | None = None
    ) -> dict[str | None, Decimal]:
        """What each class of an issued invoice still carries after its credit
        notes and their voids, up to ``until``; without it, today."""
        plane = self.plane
        held = {
            cls: net
            for cls, net, _ in self.document_plan(invoice.id, strict=False).revenue
        }
        notes = {
            str(other.id): other
            for other in self._rows(
                plane.document, plane.document.credits_document_id == invoice.id
            )
            if other.document_kind == "credit_note" and other.issued_at is not None
        }
        # made and voided, in the order they happened
        events = [(other.created_at, False, key) for key, other in notes.items()]
        events += [
            (row.created_at, True, str(row.document_id))
            for row in self._rows(
                plane.event,
                (plane.event.event_kind == "voided")
                & plane.event.document_id.in_([other.id for other in notes.values()]),
            )
        ]
        happened = []
        for when, voided, key in sorted(events):
            if until is not None and (when, voided, key) >= until:
                break
            other = notes[key]
            line_id = self._named_line(other)
            first = set() if line_id is None else {self._line_class(line_id, invoice)}
            happened.append((key, voided, other.subtotal, first))
        return carried_before(held, happened, invoice.minor_units)

    def _corrects(self, note: Any) -> dict[str, Any]:
        """What a credit note takes back: one line's class, or (the whole
        invoice) what each class still carries after the notes before it."""
        invoice = self.sv._one(
            self.db,
            scope=self.scope,
            model=self.plane.document,
            row_id=note.credits_document_id,
        )
        carried = self.carried(invoice, (note.created_at, False, str(note.id)))
        line_id = self._named_line(note)
        return {
            "carried": tuple(carried.items()),
            "credits_line": line_id is not None,
            "credited_class": None
            if line_id is None
            else self._line_class(line_id, invoice),
        }

    # ------------------------------------------------------------- tax state
    def vat_state(
        self,
        document_id: UUID,
        *,
        open_amount: Decimal | None = None,
        settling: Decimal = Decimal(0),
    ) -> VatState:
        P, M = models.PostingTaxPosition, models.PostingTaxMovement
        positions = list(
            self.db.execute(
                select(P).where(
                    P.tenant_id == self.scope.tenant_id, P.document_id == document_id
                )
            ).scalars()
        )
        if positions:
            first = positions[0]
            doc = vat.DocVat(
                document_id,
                first.total,
                first.open_initial,
                {
                    vat.TaxKey(p.key_name, p.key_value): vat.Position(
                        vat.TaxKey(p.key_name, p.key_value),
                        p.deferred,
                        Decimal(0),
                        p.treatment_code,
                    )
                    for p in positions
                },
                first.basis,
                first.issued_on,
            )
            by_id = {p.id: vat.TaxKey(p.key_name, p.key_value) for p in positions}
            rows = self.db.execute(
                select(M)
                .where(
                    M.tenant_id == self.scope.tenant_id, M.position_id.in_(list(by_id))
                )
                .order_by(M.created_at, M.seq, M.id)
            ).scalars()
            for row in rows:
                vat.fold(
                    doc,
                    vat.Move(
                        by_id[row.position_id],
                        row.kind,
                        row.deferral_delta,
                        row.current_delta,
                        row.open_delta,
                        row.carrier,
                        row.allocation_ref,
                    ),
                )
            return VatState(doc)
        return self._opening_state(document_id, open_amount, settling)

    def _opening_state(
        self, document_id: UUID, open_amount: Decimal | None, settling: Decimal
    ) -> VatState:
        sv, plane = self.sv, self.plane
        document = sv._one(
            self.db, scope=self.scope, model=plane.document, row_id=document_id
        )
        if (
            document.authoring_mode not in ("imported_open_item", "opening_late_item")
            or not document.tax_total
        ):
            return VatState(None)
        if document.authoring_mode == "imported_open_item":
            basis = self.db.execute(
                select(models.OpeningReceivableBasis.initial_receivable).where(
                    models.OpeningReceivableBasis.tenant_id == self.scope.tenant_id,
                    models.OpeningReceivableBasis.document_id == document_id,
                )
            ).scalar_one_or_none()
            if basis is None:
                return VatState(None)
            # Only an item with no settlement history gets a position: its open
            # amount BEFORE this fact (billing's outstanding now, plus what this
            # fact settles) is the opening basis. An item paid, credited or
            # discharged before a17 has history billing never projected, so the
            # share state cannot be derived and none is stated (design 5.6).
            outstanding = sv._document_outstanding(
                self.db, scope=self.scope, document=document
            )
            if outstanding + settling != basis:
                return VatState(None)
            open_amount = basis
        if open_amount is None or open_amount <= 0:
            return VatState(None)
        from dotmac_billing.opening_late_items import get_open_item_tax_snapshots

        try:
            found = get_open_item_tax_snapshots(
                self.db, scope=self.scope, document_id=document_id
            )
        except BillingRuleViolation as exc:
            if exc.code != "billing.open_item_tax_snapshots_unavailable":
                raise
            # No source tax evidence: no deferral can be derived, so no settled-tax
            # share is stated for this item (nothing is guessed).
            return VatState(None)
        taxes: dict[vat.TaxKey, Decimal] = {}
        for snapshot in found.snapshots:
            key = vat.TaxKey(TREATMENT_CODE, snapshot.treatment_code)
            taxes[key] = taxes.get(key, Decimal(0)) + snapshot.tax_amount.amount
        deferred = _remaining_deferral(
            taxes, document.grand_total, open_amount, document.minor_units
        )
        issued_on = _doc_date(document.issued_at, document.timezone)
        doc, moves = vat.issue(
            document_id,
            document.grand_total,
            open_amount,
            open_amount,
            {k: (v, None) for k, v in deferred.items()},
            kind="opening",
        )
        if not doc.positions:
            return VatState(None)
        doc.issued_on = issued_on
        news = tuple(
            NewPosition(
                document_id,
                k,
                p.deferred,
                document.grand_total,
                open_amount,
                open_amount,
                issued_on,
                None,
            )
            for k, p in sorted(doc.positions.items())
        )
        return VatState(doc, moves, news)

    # ----------------------------------------------------------------- lookups
    def passed_on(self, settlement_id: UUID) -> bool:
        row = self.sv._one(
            self.db, scope=self.scope, model=self.plane.settlement, row_id=settlement_id
        )
        return getattr(row, "passed_from_settlement_id", None) is not None

    def source_of(self, settlement_id: UUID) -> str:
        return self.sv._one(
            self.db, scope=self.scope, model=self.plane.settlement, row_id=settlement_id
        ).source_system

    def cash_key(self, settlement_id: UUID | None) -> tuple[str, str]:
        if settlement_id is None:
            raise ProjectionRefused("settlement_unresolved")
        if ref := bank_of(self.db, self.scope.tenant_id, settlement_id):
            return (DESTINATION, ref)
        settlement = self.sv._one(
            self.db, scope=self.scope, model=self.plane.settlement, row_id=settlement_id
        )
        return (SOURCE, settlement.source_system)

    def predecessor(self, fact_id: UUID) -> Predecessor:
        C, P, M = (
            models.PostingConsequence,
            models.PostingTaxPosition,
            models.PostingTaxMovement,
        )
        row = self.db.execute(
            select(C).where(
                C.tenant_id == self.scope.tenant_id, C.accounting_fact_id == fact_id
            )
        ).scalar_one_or_none()
        if row is None:
            fact = self.db.execute(
                select(
                    models.AccountingFact.id,
                    models.AccountingFact.fact_version,
                    models.AccountingFact.fact_digest,
                ).where(
                    models.AccountingFact.tenant_id == self.scope.tenant_id,
                    models.AccountingFact.id == fact_id,
                )
            ).one_or_none()
            if fact is None:
                raise ProjectionRefused("posting_predecessor_unresolved")
            return Predecessor(
                SourceIdentity(str(fact.id), str(fact.fact_version), fact.fact_digest),
                UNPROJECTED,
                (),
                (),
            )
        payload: Any = row.payload
        lines = tuple(
            ConsequenceLine(
                x["role"],
                tuple((k[0], k[1]) for k in x["keys"]),
                x["amount"],
                x["memo_code"],
            )
            for x in payload["lines"]
        )
        src = payload["source"]
        moves = []
        found = self.db.execute(
            select(M, P)
            .join(P, (P.tenant_id == M.tenant_id) & (P.id == M.position_id))
            .where(
                M.tenant_id == self.scope.tenant_id,
                M.posting_group_id == row.posting_group_id,
            )
            .order_by(M.seq, M.id)
        )
        for movement, position in found:
            moves.append(
                (
                    position.document_id,
                    vat.Move(
                        vat.TaxKey(position.key_name, position.key_value),
                        movement.kind,
                        movement.deferral_delta,
                        movement.current_delta,
                        movement.open_delta,
                        movement.carrier,
                        movement.allocation_ref,
                    ),
                )
            )
        return Predecessor(
            SourceIdentity(src["document_id"], src["version"], src["fingerprint"]),
            row.disposition,
            lines,
            tuple(moves),
        )

    def withholding_tax_code(self, view: WithholdingView) -> str | None:
        comp = self.plane.wht_component
        found = self.db.execute(
            self.sv._where_scope(
                select(comp.tax_code_id).where(
                    comp.document_id == view.document_id,
                    comp.tax_source_owner == view.tax_source_owner,
                    comp.determination_ref == view.determination_ref,
                    comp.component_ref == view.component_ref,
                ),
                self.scope,
                comp,
            )
        ).scalar_one_or_none()
        return None if found is None else str(found)

    def non_cash_category(self, grant_id: UUID) -> str:
        grant = self.plane.non_cash_grant
        category = self.db.execute(
            self.sv._where_scope(
                select(grant.category).where(grant.id == grant_id), self.scope, grant
            )
        ).scalar_one_or_none()
        if category is None:
            raise ProjectionRefused("non_cash_category_unresolved")
        return str(category)


def _view(
    typed_fact: Any,
    *,
    effect_rows: list[Any],
    allocation_rows: list[Any],
    hint: ProjectionHint,
    minor_units: int,
) -> FactView:
    withholding = non_cash = variance = late = None
    version = typed_fact.fact_version
    if version == 2:
        d = typed_fact.withholding_discharges[0]
        e = d.tax_evidence
        withholding = WithholdingView(
            d.discharge_id,
            d.document_id,
            d.accepted_delta.amount,
            e.source_owner,
            e.determination_ref,
            e.component_ref,
        )
    non_cash = tuple(
        NonCashView(
            n.effect_id,
            n.grant_id,
            n.effect_kind,
            n.document_id,
            n.availability_delta.amount,
            n.original_application_id,
        )
        for n in (typed_fact.non_cash_credit_effects if version == 3 else ())
    )
    if version == 6:
        v = typed_fact.variance
        variance = VarianceView(
            v.lane,
            v.amount.amount,
            None
            if typed_fact.resolution is None
            else typed_fact.resolution.gl_target_class,
        )
    if version == 7:
        late = LateItemView(typed_fact.item.kind, typed_fact.item.document_id)
    return FactView(
        version=version,
        kind=typed_fact.effect_kind,
        fact_id=typed_fact.fact_id,
        minor_units=minor_units,
        effects=tuple((r.lane, r.amount_delta) for r in effect_rows),
        allocs=tuple(
            AllocRow(
                r.id,
                r.settlement_id,
                r.document_id,
                r.amount_delta,
                r.offsets_allocation_id,
                r.effect_kind,
            )
            for r in allocation_rows
        ),
        document_id=hint.document_id,
        settlement_id=hint.settlement_id,
        reverses_fact_id=getattr(typed_fact, "reverses_fact_id", None),
        withholding=withholding,
        non_cash=non_cash,
        variance=variance,
        late=late,
        pay_back=hint.pay_back,
    )


def emit_posting_consequence(
    db: Session,
    *,
    scope: Scope,
    typed_fact: Any,
    fact_digest: str,
    group: Any,
    source_version: int,
    currency: str,
    minor_units: int,
    effect_rows: list[Any],
    allocation_rows: list[Any],
    hint: ProjectionHint | None,
) -> dict[str, Any] | None:
    """Project and persist the consequence of the fact just written.

    Returns the wire message the caller enqueues as ``billing.posting.consequence.v1``
    (the caller owns every ``_emit``), or ``None`` on the platform plane.
    """
    if not isinstance(scope, TenantScope):
        return None  # PLATFORM_PLANE_PROJECTED is False: the intake scope is a tenant
    hint = hint or ProjectionHint()
    source = _DbSource(db, scope)
    view = _view(
        typed_fact,
        effect_rows=effect_rows,
        allocation_rows=allocation_rows,
        hint=hint,
        minor_units=minor_units,
    )
    try:
        projection = project(view, source)
        opening = None
        if projection.disposition == OPENING:
            from dotmac_billing.opening_window_queries import (
                get_opening_window,
                get_opening_window_seal,
            )

            window = get_opening_window(db, scope=scope)
            if window is None:
                # Fail closed: a window_ref no seal summary can ever match would
                # leave the row waiting forever (R B1 N1).
                raise ProjectionRefused(
                    "opening_window_unprovisioned",
                    "an opening fact needs the scope's provisioned opening window",
                )
            window_ref = str(window.window_id)
            if hint.held_release_partition is not None:
                if (
                    hint.held_release_partition != typed_fact.billing_account_id
                    or typed_fact.billing_account_id
                    not in _sv()._sealed_hold_list(db, scope=scope)
                ):
                    raise ProjectionRefused(
                        "opening_held_partition_mismatch",
                        "held partition is not the fact's account or not held",
                    )
                admission = "held_release"
            elif get_opening_window_seal(db, scope=scope) is None:
                admission = "pre_seal"
            else:
                admission = "post_seal"
            opening = OpeningInfo(window_ref, admission)
        message = PostingConsequence(
            source=SourceIdentity(
                str(typed_fact.fact_id), str(typed_fact.fact_version), fact_digest
            ),
            partition_key=str(typed_fact.billing_account_id),
            sequence=sequence_parts(
                typed_fact.occurred_at,
                str(typed_fact.billing_account_id),
                source_version,
                typed_fact.fact_version,
                str(typed_fact.fact_id),
            ),
            occurred_at=typed_fact.occurred_at,
            committed_at=typed_fact.committed_at,
            currency=currency,
            minor_units=minor_units,
            disposition=projection.disposition,
            reason_code=projection.reason
            if projection.disposition == NO_POSTING
            else None,
            lines=projection.lines,
            reverses=projection.reverses,
            exact_negation=projection.exact_negation,
            opening=opening,
        )
        wire = message.to_wire()
    except (ProjectionRefused, vat.ShareRefused) as exc:
        code = exc.code
        raise BillingRuleViolation(
            code, getattr(exc, "message", code), fact_kind=typed_fact.effect_kind
        ) from exc
    except PostingContractError as exc:
        raise BillingRuleViolation(
            "posting_projection_invalid", str(exc), fact_kind=typed_fact.effect_kind
        ) from exc
    sale_account = None
    if any(line.role == ASSET_SALE for line in projection.lines):
        sale_account = _posted_sale_account(db, scope.tenant_id, view, projection)
        if sale_account is None and has_books():
            raise BillingRuleViolation(
                "posting_sale_account_unset",
                "No account is set for asset sales.",
                fact_kind=typed_fact.effect_kind,
            )
    _persist_movements(db, scope, group, projection, currency, minor_units)
    db.add(
        models.PostingConsequence(
            id=uuid4(),
            tenant_id=scope.tenant_id,
            accounting_fact_id=typed_fact.fact_id,
            posting_group_id=group.id,
            billing_account_id=typed_fact.billing_account_id,
            fact_version=typed_fact.fact_version,
            effect_kind=typed_fact.effect_kind,
            disposition=projection.disposition,
            booking_day=booking_day(db, scope.tenant_id, typed_fact.occurred_at),
            reason_code=message.reason_code,
            consequence_digest=wire["digest"],
            payload=wire,
            asset_sale_account_id=sale_account,
        )
    )
    db.flush()
    return wire


def _sale_giver() -> Any:
    try:
        found = active_contributions(ASSET_SALE_ACCOUNT_POINT)
    except ContributionError:
        return None
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    return None


def carried_by_class(
    db: Session, tenant_id: UUID, invoice_id: UUID
) -> dict[str | None, Decimal]:
    """What each class of an issued invoice still carries, by the rule its
    credit notes are booked by. A void of the invoice itself is its caller's."""
    source = _DbSource(db, TenantScope(tenant_id))
    invoice = source.sv._one(
        db, scope=source.scope, model=source.plane.document, row_id=invoice_id
    )
    return source.carried(invoice)


def sale_account_now(db: Session, tenant_id: UUID) -> UUID | None:
    """The account the asset module names today, for a posting; None with
    nobody to name it."""
    giver = _sale_giver()
    return None if giver is None else giver.account(db, tenant_id)


def sale_account_shown(db: Session, tenant_id: UUID) -> UUID | None:
    """The same, asked while a page is read. An answer worked out again inside
    the save (`confirm_worked`) is the save's question."""
    if command_guard.command_module() is not None:
        return sale_account_now(db, tenant_id)
    giver = _sale_giver()
    return None if giver is None else giver.account_to_show(db, tenant_id)


def _posted_sale_account(
    db: Session, tenant_id: UUID, view: FactView, projection: Any
) -> UUID | None:
    """What takes a sale back takes it off the account it went to."""
    row, group = models.PostingConsequence, models.PostingGroup
    held = select(row.asset_sale_account_id).where(row.tenant_id == tenant_id)
    before = None
    if projection.reverses is not None:
        fact = UUID(projection.reverses.document_id)
        before = db.scalar(held.where(row.accounting_fact_id == fact))
    elif view.document_id is not None:
        document = models.BillingDocument
        credited = db.scalar(
            select(document.credits_document_id).where(
                document.tenant_id == tenant_id, document.id == view.document_id
            )
        )
        if credited is not None:
            before = db.scalar(
                held.join(
                    group,
                    (group.tenant_id == row.tenant_id)
                    & (group.id == row.posting_group_id),
                ).where(
                    group.source_ref == f"document:{credited}:issue",
                    group.group_kind == "invoice_issued",
                )
            )
    return before or sale_account_now(db, tenant_id)


def _persist_movements(
    db: Session,
    scope: TenantScope,
    group: Any,
    projection: Any,
    currency: str,
    minor_units: int,
) -> None:
    P, M = models.PostingTaxPosition, models.PostingTaxMovement
    if not projection.movements and not projection.new_positions:
        return
    for new in projection.new_positions:
        document = db.execute(
            select(models.BillingDocument.billing_account_id).where(
                models.BillingDocument.tenant_id == scope.tenant_id,
                models.BillingDocument.id == new.document_id,
            )
        ).scalar_one()
        db.add(
            P(
                id=uuid4(),
                tenant_id=scope.tenant_id,
                billing_account_id=document,
                document_id=new.document_id,
                key_name=new.key.name,
                key_value=new.key.value,
                treatment_code=new.treatment_code,
                issued_on=new.issued_on,
                deferred=new.deferred,
                total=new.total,
                basis=new.basis,
                open_initial=new.open_initial,
                currency=currency,
                minor_units=minor_units,
            )
        )
    db.flush()
    ids: dict[tuple[UUID, vat.TaxKey], UUID] = {}
    for position in db.execute(
        select(P).where(
            P.tenant_id == scope.tenant_id,
            P.document_id.in_(
                {d for d, _ in projection.movements}
                | {n.document_id for n in projection.new_positions}
            ),
        )
    ).scalars():
        ids[
            (position.document_id, vat.TaxKey(position.key_name, position.key_value))
        ] = position.id
    for seq, (document_id, move) in enumerate(projection.movements, 1):
        db.add(
            M(
                id=uuid4(),
                tenant_id=scope.tenant_id,
                position_id=ids[(document_id, move.key)],
                posting_group_id=group.id,
                seq=seq,
                kind=move.kind,
                deferral_delta=move.deferral_delta,
                current_delta=move.current_delta,
                open_delta=move.open_delta,
                carrier=move.carrier,
                allocation_ref=move.allocation_ref,
            )
        )
    db.flush()


def unprojected_fact_ids(db: Session, *, scope: TenantScope) -> list[UUID]:
    """Completeness read: the accounting facts that have no consequence row.

    Read-only. It reports every fact with no consequence, including every fact from
    before this release on an upgraded tenant (no projection floor yet; design 5.6
    assigns the floor to the intake's enable guard). A non-empty answer is an
    integrity alarm for the exceptions
    review; this module offers no way to "fill" it (billing freeze).
    """
    F, C = models.AccountingFact, models.PostingConsequence
    stmt = (
        select(F.id)
        .outerjoin(C, (C.tenant_id == F.tenant_id) & (C.accounting_fact_id == F.id))
        .where(F.tenant_id == scope.tenant_id, C.id.is_(None))
        .order_by(F.occurred_at, F.id)
    )
    return list(db.execute(stmt).scalars())


def count_posting_consequences(db: Session, *, scope: TenantScope) -> int:
    return int(
        db.execute(
            select(func.count())
            .select_from(models.PostingConsequence)
            .where(models.PostingConsequence.tenant_id == scope.tenant_id)
        ).scalar_one()
    )


__all__ = [
    "OUTBOX_EVENT_TYPE",
    "PLATFORM_PLANE_PROJECTED",
    "ProjectionHint",
    "count_posting_consequences",
    "emit_posting_consequence",
    "unprojected_fact_ids",
]

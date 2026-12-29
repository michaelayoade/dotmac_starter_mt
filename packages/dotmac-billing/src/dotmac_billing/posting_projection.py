"""The posting projection: one billing accounting fact -> one account-free consequence.

Pure: no database and no session. ``project`` takes a ``FactView`` (what the fact
stated, in billing's own units) and a ``ProjectionSource`` (read-only access to
the billing rows the decomposition needs) and returns a ``Projection``: the
disposition, signed integer-minor-unit role lines, the predecessor link for a
reversal and the settled-tax movements to persist. It re-homes the ERP v2
``billing_gl`` dispatch (``rules.py``), lane rule and document/VAT plans
(``vat_plan.py``) onto roles: no account is named here (design GAP-7 sections 4
and 6). Every fact kind is in ``DISPATCH``; an unknown (version, kind) is
refused so a new kind can never be silently dropped (design section 4, last row).

Sign convention: debit positive. Lane lines: ``receivable`` = +delta,
``customer_credit`` and ``prepaid_funding`` = -delta (a liability grows on a
credit). Output tax: ``output_tax_unsettled`` = -deferral_delta,
``output_tax_settled`` = -current_delta (billing always emits both; accounting
applies the output-tax timing setting, design 5.8).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_posting_contracts import (
    ASSET_SALE,
    CASH,
    CATEGORY,
    CUSTOMER_CREDIT,
    DESTINATION,
    GL_TARGET_CLASS,
    ISSUE_DATE_KEY,
    LANE,
    NO_REVENUE_CLASS,
    NON_CASH_CREDIT_COST,
    OPENING_CLEARING,
    OPENING_VARIANCE_SUSPENSE,
    OPENING_VARIANCE_TARGET,
    OUTPUT_TAX_SETTLED,
    OUTPUT_TAX_UNSETTLED,
    PASSED_ON,
    PREPAID_FUNDING,
    PROVIDER_LOSS,
    RECEIVABLE,
    REVENUE,
    REVENUE_CLASS,
    SALES_DISCOUNT,
    SOURCE,
    TAX_CODE_ID,
    TO_BE_PAID_BACK,
    UNKEYED_REASON,
    WITHHOLDING_RECEIVABLE,
)

from dotmac_billing import posting_vat as vat
from dotmac_billing.posting_contract import (
    NO_POSTING,
    OPENING,
    POST,
    ConsequenceLine,
    SourceIdentity,
)
from dotmac_billing.tax_back import _spread

UNPROJECTED = "unprojected"  # a predecessor fact that has no consequence


class ProjectionRefused(ValueError):
    """The fact cannot be projected; the money command is refused with it."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.message = message or code


# ------------------------------------------------------------------ inputs


@dataclass(frozen=True, slots=True)
class AllocRow:
    id: UUID
    settlement_id: UUID | None
    document_id: UUID | None
    delta: Decimal
    offsets_id: UUID | None
    effect_kind: str


@dataclass(frozen=True, slots=True)
class WithholdingView:
    effect_id: UUID
    document_id: UUID
    delta: Decimal
    tax_source_owner: str
    determination_ref: str
    component_ref: str


@dataclass(frozen=True, slots=True)
class NonCashView:
    effect_id: UUID
    grant_id: UUID
    kind: str  # grant | application | application_reversal | unused_reduction
    document_id: UUID | None
    delta: Decimal  # availability delta, signed
    original_application_id: UUID | None


@dataclass(frozen=True, slots=True)
class VarianceView:
    lane: str  # receivable | customer_credit | prepaid_funding
    amount: Decimal  # signed ledger-lane variance / resolution amount
    gl_target_class: str | None


@dataclass(frozen=True, slots=True)
class LateItemView:
    kind: str  # debit | credit | reversal
    document_id: UUID


@dataclass(frozen=True, slots=True)
class FactView:
    version: int
    kind: str
    fact_id: UUID
    minor_units: int
    effects: tuple[tuple[str, Decimal], ...]
    allocs: tuple[AllocRow, ...] = ()
    document_id: UUID | None = None  # the issued document (invoice / credit note)
    settlement_id: UUID | None = (
        None  # the settlement a settlement_accepted fact created
    )
    reverses_fact_id: UUID | None = None
    withholding: WithholdingView | None = None
    non_cash: tuple[NonCashView, ...] = ()
    variance: VarianceView | None = None
    late: LateItemView | None = None
    #: ``PayBackLine``: the fact is a step of paying credit back.
    pay_back: Any = None


@dataclass(frozen=True, slots=True)
class DocPlan:
    """An issued document as billing stores it."""

    document_id: UUID
    kind: str  # invoice | credit_note
    issued_on: date
    total: Decimal
    credits_document_id: UUID | None
    #: (revenue class, net of discount, discount) per class
    revenue: tuple[tuple[str | None, Decimal, Decimal], ...]
    #: tax per key, with the treatment code that names it when the key is a tax code id
    taxes: dict[vat.TaxKey, tuple[Decimal, str | None]]
    #: A credit note on one line, and that line's revenue class.
    credits_line: bool = False
    credited_class: str | None = None
    #: What each class of the credited invoice still carried when this note was
    #: made; empty: the invoice's own net amounts.
    carried: tuple[tuple[str | None, Decimal], ...] = ()


@dataclass(frozen=True, slots=True)
class NewPosition:
    document_id: UUID
    key: vat.TaxKey
    deferred: Decimal
    total: Decimal
    basis: Decimal
    open_initial: Decimal
    issued_on: date
    treatment_code: str | None


@dataclass(frozen=True, slots=True)
class VatState:
    doc: vat.DocVat | None
    opened: tuple[vat.Move, ...] = ()
    new_positions: tuple[NewPosition, ...] = ()


@dataclass(frozen=True, slots=True)
class Predecessor:
    identity: SourceIdentity
    disposition: str
    lines: tuple[ConsequenceLine, ...]
    movements: tuple[tuple[UUID, vat.Move], ...]


class ProjectionSource(Protocol):
    def document_plan(self, document_id: UUID, *, strict: bool = True) -> DocPlan: ...

    def vat_state(
        self,
        document_id: UUID,
        *,
        open_amount: Decimal | None = None,
        settling: Decimal = Decimal(0),
    ) -> VatState: ...

    def passed_on(self, settlement_id: UUID) -> bool:
        """The payment is a part passed on from another account's payment."""
        ...

    def cash_key(self, settlement_id: UUID | None) -> tuple[str, str]: ...

    def source_of(self, settlement_id: UUID) -> str:
        """Who the payment came through."""
        ...

    def predecessor(self, fact_id: UUID) -> Predecessor: ...

    def withholding_tax_code(self, view: WithholdingView) -> str | None: ...

    def non_cash_category(self, grant_id: UUID) -> str: ...


# ------------------------------------------------------------------ output


@dataclass(slots=True)
class Projection:
    disposition: str
    reason: str | None = None
    lines: tuple[ConsequenceLine, ...] = ()
    reverses: SourceIdentity | None = None
    exact_negation: bool = False
    movements: list[tuple[UUID, vat.Move]] = field(default_factory=list)
    new_positions: list[NewPosition] = field(default_factory=list)


class _Bag:
    """Accumulates role lines in integer minor units; nets and drops zeros."""

    def __init__(self, minor_units: int) -> None:
        self.minor_units = minor_units
        self._sum: dict[tuple[str, tuple[tuple[str, str], ...], str | None], int] = (
            defaultdict(int)
        )

    def add(
        self, role: str, keys: tuple[tuple[str, str], ...], amount: Decimal | int
    ) -> None:
        value = amount if isinstance(amount, int) else minor(amount, self.minor_units)
        # A placeholder line carries its reason as the memo too (visible to Finance).
        memo = next((v for n, v in keys if n == UNKEYED_REASON), None)
        self._sum[(role, tuple(sorted(keys)), memo)] += value

    def lines(self) -> tuple[ConsequenceLine, ...]:
        return tuple(
            ConsequenceLine(role, keys, amount, memo)
            for (role, keys, memo), amount in sorted(
                self._sum.items(), key=lambda item: (item[0][0], item[0][1])
            )
            if amount != 0
        )

    def balance(self) -> int:
        return sum(self._sum.values())


def minor(amount: Decimal, minor_units: int) -> int:
    scaled = amount.scaleb(minor_units)
    if scaled != scaled.to_integral_value():
        raise ProjectionRefused(
            "posting_amount_inexact", "amount is not exact minor units"
        )
    return int(scaled)


def _lane(bag: _Bag, effects: tuple[tuple[str, Decimal], ...]) -> None:
    for lane, delta in effects:
        if delta == 0:
            continue
        if lane == "receivable":
            bag.add(RECEIVABLE, (), delta)
        elif lane == "available_credit":
            bag.add(CUSTOMER_CREDIT, (), -delta)
        elif lane == "prepaid_funding":
            bag.add(PREPAID_FUNDING, (), -delta)
        else:
            raise ProjectionRefused("posting_unknown_lane")


def _tax_lines(bag: _Bag, doc: vat.DocVat, moves: tuple[vat.Move, ...]) -> None:
    issued = "" if doc.issued_on is None else str(doc.issued_on)
    if not issued:
        raise ProjectionRefused("posting_issue_date_missing")
    for move in moves:
        keys = ((move.key.name, move.key.value), (ISSUE_DATE_KEY, issued))
        if move.deferral_delta:
            bag.add(OUTPUT_TAX_UNSETTLED, keys, -move.deferral_delta)
        if move.current_delta:
            bag.add(OUTPUT_TAX_SETTLED, keys, -move.current_delta)


def _finish(bag: _Bag, proj: Projection, *, disposition: str = POST) -> Projection:
    if bag.balance() != 0:
        raise ProjectionRefused(
            "posting_projection_unbalanced", "role lines do not balance"
        )
    lines = bag.lines()
    if not lines:
        proj.disposition, proj.reason, proj.lines = NO_POSTING, "lane_neutral", ()
    else:
        proj.disposition, proj.lines = disposition, lines
    return proj


def _guard(call: Callable[[], tuple[vat.Move, ...]]) -> tuple[vat.Move, ...]:
    try:
        return call()
    except vat.ShareRefused as exc:
        raise ProjectionRefused(exc.code) from exc


# ---------------------------------------------------------------- handlers


def _revenue_key(cls: str | None) -> tuple[str, str]:
    """The revenue key: the class, or (no class) the placeholder under its own name."""
    if cls is None:
        return (UNKEYED_REASON, NO_REVENUE_CLASS)
    return (REVENUE_CLASS, cls)


def _invoice(view: FactView, src: ProjectionSource) -> Projection:
    if view.document_id is None:
        raise ProjectionRefused("posting_document_unresolved")
    plan = src.document_plan(view.document_id)
    total = sum((d for lane, d in view.effects if lane == "receivable"), Decimal(0))
    if plan.total != total:
        raise ProjectionRefused("posting_document_total_mismatch")
    bag = _Bag(view.minor_units)
    proj = Projection(POST)
    _lane(bag, view.effects)
    for cls, net, discount in plan.revenue:
        if cls == ASSET_SALE:  # one account, the discount already off
            bag.add(ASSET_SALE, (), -net)
            continue
        keys = (_revenue_key(cls),)
        bag.add(REVENUE, keys, -(net + discount))
        if discount:
            bag.add(SALES_DISCOUNT, keys, discount)
    if (
        sum((t for t, _ in plan.taxes.values()), Decimal(0))
        + sum((n for _, n, _d in plan.revenue), Decimal(0))
        != plan.total
    ):
        raise ProjectionRefused("posting_document_lines_mismatch")
    if plan.taxes:
        doc, moves = vat.issue(
            plan.document_id,
            plan.total,
            plan.total,
            plan.total,
            plan.taxes,
            kind="defer",
        )
        doc.issued_on = plan.issued_on
        _tax_lines(bag, doc, moves)
        proj.movements += [(plan.document_id, m) for m in moves]
        proj.new_positions += [
            NewPosition(
                plan.document_id,
                k,
                tax,
                plan.total,
                plan.total,
                plan.total,
                plan.issued_on,
                tr,
            )
            for k, (tax, tr) in sorted(plan.taxes.items())
            if tax != 0
        ]
    return _finish(bag, proj)


def carried_before(
    held: dict[str | None, Decimal],
    happened: list[tuple[str, bool, Decimal, set[str | None]]],
    minor_units: int,
) -> dict[str | None, Decimal]:
    """What each class still carries after ``happened``, in its order: (credit
    note, taken back by a void, its amount without tax, the named line's class).
    A void gives back exactly what its note took."""
    taken: dict[str, dict[str | None, Decimal]] = {}
    for note, voided, pre_tax, first in happened:
        if voided:
            for cls, part in taken.pop(note, {}).items():
                held[cls] += part
            continue
        taken[note] = _spread(pre_tax, held, first, minor_units)
        for cls, part in taken[note].items():
            held[cls] -= part
    return held


def _credit_note(view: FactView, src: ProjectionSource) -> Projection:
    if view.document_id is None:
        raise ProjectionRefused("posting_document_unresolved")
    plan = src.document_plan(view.document_id)
    if plan.credits_document_id is None:
        raise ProjectionRefused("posting_document_unresolved")
    total = -sum((d for lane, d in view.effects if lane == "receivable"), Decimal(0))
    if plan.total != total:
        raise ProjectionRefused("posting_document_total_mismatch")
    original = src.document_plan(plan.credits_document_id, strict=False)
    state = src.vat_state(plan.credits_document_id, settling=plan.total)
    bag = _Bag(view.minor_units)
    proj = Projection(POST)
    proj.new_positions += list(state.new_positions)
    proj.movements += [(plan.credits_document_id, m) for m in state.opened]
    _lane(bag, view.effects)
    pre_tax = plan.total - sum((t for t, _ in plan.taxes.values()), Decimal(0))
    # the named line's class first, never more than it still carries, the rest
    # over the others: the rule the VAT of a credit note follows
    held = dict(plan.carried or ((c, net) for c, net, _ in original.revenue))
    first = {plan.credited_class} if plan.credits_line else set()
    parts = _spread(pre_tax, held, first, view.minor_units)
    if parts and (rest := pre_tax - sum(parts.values(), Decimal(0))):
        parts[max(held, key=lambda cls: held[cls])] += rest
    weights = {
        vat.TaxKey(*_revenue_key(cls)): part for cls, part in parts.items() if part
    }
    if pre_tax and not weights:
        # The credited document carries no revenue class (an imported open item:
        # its revenue was booked by the source ledger). State that structurally.
        weights = {vat.TaxKey(*_revenue_key(None)): pre_tax}
    if pre_tax:
        for key, part in weights.items():
            if (key.name, key.value) == (REVENUE_CLASS, ASSET_SALE):
                bag.add(ASSET_SALE, (), part)
            else:
                bag.add(REVENUE, ((key.name, key.value),), part)
    taxes: dict[vat.TaxKey, Decimal] = defaultdict(Decimal)
    unpositioned: dict[vat.TaxKey, Decimal] = defaultdict(Decimal)
    doc = state.doc
    for key, (tax, _) in plan.taxes.items():
        if tax == 0:
            continue
        matches = (
            []
            if doc is None
            else [
                k
                for k, p in doc.positions.items()
                if k == key or p.treatment_code == key.value
            ]
        )
        if len(matches) > 1:
            raise ProjectionRefused("vat_position_ambiguous")
        if matches:
            taxes[matches[0]] += tax
        else:
            # The credited document carried no deferral for this key (a
            # treatment it never had, a zero-tax or earlier invoice): nothing is
            # unsettled to reduce, so the whole tax is the settled share.
            unpositioned[key] += tax
    if doc is not None and doc.positions:
        moves = _guard(
            lambda: vat.credit(
                doc, dict(taxes), plan.total, f"credit:{plan.document_id}"
            )
        )
        vat.apply(doc, moves)
        _tax_lines(bag, doc, moves)
        proj.movements += [(plan.credits_document_id, m) for m in moves]
    issued = str(original.issued_on)
    for key, tax in sorted(unpositioned.items()):
        keys = ((key.name, key.value), (ISSUE_DATE_KEY, issued))
        bag.add(OUTPUT_TAX_SETTLED, keys, tax)
    return _finish(bag, proj)


def _cash(
    bag: _Bag,
    src: ProjectionSource,
    settlement_id: UUID | None,
    override: tuple[str, str] | None = None,
) -> None:
    net = bag.balance()
    if net != 0:
        name, value = override or src.cash_key(settlement_id)
        bag.add(CASH, ((name, value),), -net)


def _settlement_cash(view: FactView, src: ProjectionSource) -> Projection:
    bag = _Bag(view.minor_units)
    _lane(bag, view.effects)
    settlement = view.settlement_id
    if settlement is None:
        settlement = next(
            (a.settlement_id for a in view.allocs if a.settlement_id), None
        )
    if settlement is None:
        raise ProjectionRefused("settlement_unresolved")
    if view.pay_back is not None:
        # asked back and not sent yet: owed to the customer, no cash has moved
        bag.add(TO_BE_PAID_BACK, (), -bag.balance())
    elif src.passed_on(settlement):
        bag.add(PASSED_ON, (), -bag.balance())  # no cash: it came in once
    else:
        _cash(bag, src, settlement)
    return _finish(bag, Projection(POST))


def _passed_on(view: FactView, src: ProjectionSource) -> Projection:
    """The payer's side of a part: out of their credit, to the in-between role."""
    bag = _Bag(view.minor_units)
    _lane(bag, view.effects)
    bag.add(PASSED_ON, (), -bag.balance())
    return _finish(bag, Projection(POST))


def _paid_back(view: FactView, src: ProjectionSource) -> Projection:
    line = view.pay_back
    if line is None:
        raise ProjectionRefused("settlement_unresolved")
    bag = _Bag(view.minor_units)
    amount = minor(line.amount, view.minor_units)
    if line.what in ("owed", "loss"):
        # taken although it was paid back already: out of where it came in,
        # as the customer's debt or our own cost. No VAT.
        if line.what == "loss":
            source = src.source_of(line.settlement_id)
            bag.add(PROVIDER_LOSS, ((SOURCE, source),), amount)
        else:
            bag.add(TO_BE_PAID_BACK, (), amount)
        _cash(bag, src, line.settlement_id)
        return _finish(bag, Projection(POST))
    bag.add(TO_BE_PAID_BACK, (), amount)
    # the bank account that really paid, not the one the money came in on
    bag.add(CASH, ((DESTINATION, line.cash_ref),), -amount)
    return _finish(bag, Projection(POST))


def _settle(doc: vat.DocVat, row: AllocRow, minor_units: int) -> tuple[vat.Move, ...]:
    try:
        if row.delta > 0:
            moves = vat.release(doc, row.delta, str(row.id), minor_units)
        else:
            offsets = None if row.offsets_id is None else str(row.offsets_id)
            moves = vat.unrelease(doc, -row.delta, offsets, str(row.id), minor_units)
        vat.apply(doc, moves)
    except vat.ShareRefused as exc:
        raise ProjectionRefused(exc.code) from exc
    return moves


def _shares(bag: _Bag, proj: Projection, view: FactView, src: ProjectionSource) -> None:
    states: dict[UUID, VatState] = {}
    minor_units = view.minor_units
    settling: dict[UUID, Decimal] = defaultdict(Decimal)
    for row in view.allocs:
        if row.document_id is not None:
            settling[row.document_id] += row.delta
    for row in sorted(view.allocs, key=lambda r: (r.delta > 0, str(r.id))):
        if row.document_id is None or row.delta == 0:
            continue
        if row.document_id not in states:
            states[row.document_id] = src.vat_state(
                row.document_id, settling=settling[row.document_id]
            )
            proj.new_positions += list(states[row.document_id].new_positions)
            proj.movements += [
                (row.document_id, m) for m in states[row.document_id].opened
            ]
        doc = states[row.document_id].doc
        if doc is None:
            continue
        moves = _settle(doc, row, minor_units)
        _tax_lines(bag, doc, moves)
        proj.movements += [(row.document_id, m) for m in moves]


def _lane_and_shares(view: FactView, src: ProjectionSource) -> Projection:
    bag = _Bag(view.minor_units)
    proj = Projection(POST)
    _lane(bag, view.effects)
    _shares(bag, proj, view, src)
    return _finish(bag, proj)


def _closeout_delta(doc: vat.DocVat, original: vat.Move, inverse: vat.Move) -> Decimal:
    tag = original.allocation_ref
    active = doc.closeouts.get(tag, {}).get(original.key)
    if active is None or original.key not in doc.positions:
        raise ProjectionRefused("vat_invariant")
    if original.kind == "closeout":
        if not 0 <= active <= inverse.deferral_delta:
            raise ProjectionRefused("vat_invariant")
        return active

    # Reversing a deallocation: both a live and a voided credit have
    # zero active closeout here. Only the live credit still reduces open.
    reduction = doc.credit_reductions.get(tag.removeprefix(vat.CLOSEOUT_PREFIX))
    if active != 0 or reduction is None or reduction < 0 or inverse.deferral_delta >= 0:
        raise ProjectionRefused("vat_invariant")
    return inverse.deferral_delta if reduction else Decimal(0)


def _negation(view: FactView, src: ProjectionSource) -> Projection:
    if view.reverses_fact_id is None:
        raise ProjectionRefused("posting_predecessor_unresolved")
    pred = src.predecessor(view.reverses_fact_id)
    if pred.disposition == UNPROJECTED:
        # Billing has no line projection of the predecessor (a fact from before this
        # release): say "reverse its posting exactly" (a post with no lines).
        return Projection(POST, lines=(), reverses=pred.identity, exact_negation=True)
    if pred.disposition == NO_POSTING:
        return Projection(NO_POSTING, "predecessor_no_posting")
    proj = Projection(
        pred.disposition,
        lines=tuple(
            ConsequenceLine(x.role, x.keys, -x.amount, x.memo_code) for x in pred.lines
        ),
        reverses=pred.identity,
        exact_negation=True,
    )
    # An ``opening`` movement only creates the position of an imported item (no
    # GL line): it is not part of the reversed economic event and is not undone.
    undo = [(d, m) for d, m in pred.movements if m.kind != "opening"]
    mirrored = vat.negate(tuple(m for _, m in undo))
    # A deallocation can already have undone a credit's closeout. Only reverse
    # the share still in force for this document, tax key and closeout tag.
    docs: dict[UUID, vat.DocVat] = {}
    corrections = _Bag(view.minor_units)
    for (doc_id, original), inverse in zip(undo, mirrored, strict=True):
        if original.kind in ("closeout", "uncloseout"):
            if doc_id not in docs:
                doc = src.vat_state(doc_id).doc
                if doc is None:
                    raise ProjectionRefused("vat_position_unresolved")
                docs[doc_id] = doc
            current = docs[doc_id]
            target = _closeout_delta(current, original, inverse)
            difference = target - inverse.deferral_delta
            if difference:
                # Apply only the difference to the inverted lines. Rebuilding all
                # tax from movements would discard taxes without a position.
                adjustment = replace(
                    inverse, deferral_delta=difference, current_delta=-difference
                )
                _tax_lines(corrections, current, (adjustment,))
                proj.exact_negation = False
                if target == 0:
                    continue
                inverse = replace(inverse, deferral_delta=target, current_delta=-target)
        proj.movements.append((doc_id, inverse))
    # Check all moves for the affected document together. The carrier can
    # follow its closeout. Do not mutate the source's view during validation.
    for doc_id, current in docs.items():
        moves = tuple(move for d, move in proj.movements if d == doc_id)
        trial = vat.DocVat(
            current.document_id,
            current.total,
            current.open,
            {key: replace(pos) for key, pos in current.positions.items()},
            current.basis,
        )
        try:
            vat.apply(trial, moves)
        except vat.ShareRefused as exc:
            raise ProjectionRefused(exc.code) from exc
    if not proj.exact_negation:
        for line in proj.lines:
            corrections.add(line.role, line.keys, line.amount)
        return _finish(corrections, proj, disposition=pred.disposition)
    return proj


def _withholding(view: FactView, src: ProjectionSource) -> Projection:
    wht = view.withholding
    if wht is None:
        raise ProjectionRefused("posting_withholding_unresolved")
    if view.kind == "withholding_reversed":
        return _negation(view, src)
    code = src.withholding_tax_code(wht)
    if not code:
        raise ProjectionRefused(
            "wht_tax_code_unresolved", "frozen component has no tax code id"
        )
    bag = _Bag(view.minor_units)
    proj = Projection(POST)
    _lane(bag, view.effects)
    bag.add(WITHHOLDING_RECEIVABLE, ((TAX_CODE_ID, code),), wht.delta)
    _shares(
        bag,
        proj,
        FactView(
            view.version,
            view.kind,
            view.fact_id,
            view.minor_units,
            (),
            (
                AllocRow(
                    wht.effect_id, None, wht.document_id, wht.delta, None, "withholding"
                ),
            ),
        ),
        src,
    )
    return _finish(bag, proj)


def _non_cash(view: FactView, src: ProjectionSource) -> Projection:
    bag = _Bag(view.minor_units)
    proj = Projection(POST)
    _lane(bag, view.effects)
    rows: list[AllocRow] = []
    for effect in view.non_cash:
        bag.add(CUSTOMER_CREDIT, (), -effect.delta)
        if effect.kind in ("grant", "unused_reduction"):
            category = src.non_cash_category(effect.grant_id)
            bag.add(NON_CASH_CREDIT_COST, ((CATEGORY, category),), effect.delta)
        elif effect.kind == "application":
            rows.append(
                AllocRow(
                    effect.effect_id,
                    None,
                    effect.document_id,
                    -effect.delta,
                    None,
                    "non_cash",
                )
            )
        elif effect.kind == "application_reversal":
            rows.append(
                AllocRow(
                    effect.effect_id,
                    None,
                    effect.document_id,
                    -effect.delta,
                    effect.original_application_id,
                    "non_cash",
                )
            )
    _shares(
        bag,
        proj,
        FactView(
            view.version, view.kind, view.fact_id, view.minor_units, (), tuple(rows)
        ),
        src,
    )
    return _finish(bag, proj)


def _opening_import(view: FactView, src: ProjectionSource) -> Projection:
    bag = _Bag(view.minor_units)
    _lane(bag, view.effects)
    for lane, delta in view.effects:
        if delta:
            bag.add(
                OPENING_CLEARING,
                ((LANE, lane),),
                -_lane_amount(lane, delta, bag.minor_units),
            )
    return _finish(bag, Projection(OPENING), disposition=OPENING)


def _lane_amount(lane: str, delta: Decimal, minor_units: int) -> int:
    return minor(delta if lane == "receivable" else -delta, minor_units)


def _opening_refund(view: FactView, src: ProjectionSource) -> Projection:
    bag = _Bag(view.minor_units)
    _lane(bag, view.effects)
    _cash(bag, src, None, (SOURCE, "opening_refund"))
    return _finish(bag, Projection(POST))


def _late(view: FactView, src: ProjectionSource) -> Projection:
    item = view.late
    if item is None:
        raise ProjectionRefused("posting_late_item_unresolved")
    if item.kind == "reversal":
        return _negation(view, src)
    amount = sum((d for lane, d in view.effects if lane == "receivable"), Decimal(0))
    bag = _Bag(view.minor_units)
    proj = Projection(POST)
    _lane(bag, view.effects)
    bag.add(OPENING_CLEARING, ((LANE, "late"),), -minor(amount, view.minor_units))
    if item.kind == "debit":
        state = src.vat_state(item.document_id, open_amount=amount)
        proj.new_positions += list(state.new_positions)
        proj.movements += [(item.document_id, m) for m in state.opened]
    else:
        late_state = src.vat_state(item.document_id, settling=-amount)
        proj.new_positions += list(late_state.new_positions)
        proj.movements += [(item.document_id, m) for m in late_state.opened]
        late_doc = late_state.doc
        if late_doc is not None and late_doc.positions:
            moves = _guard(
                lambda: vat.reduce_open(late_doc, -amount, f"late:{view.fact_id}")
            )
            vat.apply(late_doc, moves)
            _tax_lines(bag, late_doc, moves)
            proj.movements += [(item.document_id, m) for m in moves]
    return _finish(bag, proj)


def _variance(view: FactView, src: ProjectionSource) -> Projection:
    v = view.variance
    if v is None:
        raise ProjectionRefused("posting_variance_unresolved")
    if view.kind == "opening_variance_position_corrected":
        return Projection(NO_POSTING, "position_corrected_no_gl")
    bag = _Bag(view.minor_units)
    lane_key = ((LANE, v.lane),)
    if view.kind in ("opening_variance_recorded", "opening_variance_voided"):
        # Suspense is the negation of the lane line a later ``recognised`` emits
        # (receivable -V, credit and funding lanes +V), so record then recognise
        # nets the suspense to 0 on every lane. A positive V (source minus
        # Starter) therefore debits suspense on the receivable lane and credits
        # it on the credit and funding lanes; voided mirrors it.
        orientation = 1 if v.lane == "receivable" else -1
        signed = orientation * (
            v.amount if view.kind == "opening_variance_recorded" else -v.amount
        )
        bag.add(OPENING_VARIANCE_SUSPENSE, lane_key, signed)
        bag.add(OPENING_CLEARING, lane_key, -signed)
        return _finish(bag, Projection(OPENING), disposition=OPENING)
    if not v.gl_target_class:
        raise ProjectionRefused("posting_variance_target_unresolved")
    # Recognised posts against the lane's suspense role, the negation of what
    # ``recorded`` put there, so it nets to 0 per lane. The tenant's mapping says
    # which account that is (clearing: the suspense account; carried: the lane's
    # control account). No engine substitution (R2 section R2c, option a).
    lane_amount = -v.amount if v.lane == "receivable" else v.amount
    bag.add(OPENING_VARIANCE_SUSPENSE, lane_key, lane_amount)
    bag.add(
        OPENING_VARIANCE_TARGET,
        ((GL_TARGET_CLASS, v.gl_target_class),),
        -lane_amount,
    )
    return _finish(bag, Projection(POST))


Handler = Callable[[FactView, ProjectionSource], Projection]

DISPATCH: Final[MappingProxyType[tuple[int, str], Handler]] = MappingProxyType(
    {
        (1, "invoice_issued"): _invoice,
        (1, "credit_note_issued"): _credit_note,
        (1, "settlement_accepted"): _settlement_cash,
        (1, "allocation"): _lane_and_shares,
        (1, "deallocation"): _lane_and_shares,
        (1, "reallocation"): _lane_and_shares,
        (1, "refund"): _settlement_cash,
        (1, "credit_paid_back"): _paid_back,
        (1, "passed_on"): _passed_on,
        (1, "reversal"): _negation,
        (2, "withholding_accepted"): _withholding,
        (2, "withholding_reversed"): _withholding,
        (3, "non_cash_credit_granted"): _non_cash,
        (3, "non_cash_credit_applied"): _non_cash,
        (3, "non_cash_credit_application_reversed"): _non_cash,
        (3, "non_cash_credit_reduced"): _non_cash,
        (4, "opening_cash_imported"): _opening_import,
        (4, "opening_cash_import_reversed"): _opening_import,
        (4, "opening_cash_applied"): _lane_and_shares,
        (4, "cash_credit_draw_reversed"): _lane_and_shares,
        (4, "opening_cash_refunded"): _opening_refund,
        (4, "opening_cash_refund_corrected"): _opening_refund,
        (5, "opening_account_imported"): _opening_import,
        (5, "opening_account_import_reversed"): _opening_import,
        (6, "opening_variance_recorded"): _variance,
        (6, "opening_variance_voided"): _variance,
        (6, "opening_variance_recognised"): _variance,
        (6, "opening_variance_position_corrected"): _variance,
        (7, "opening_late_debit_recorded"): _late,
        (7, "opening_late_credit_applied"): _late,
        (7, "opening_late_item_reversed"): _late,
    }
)


def project(view: FactView, src: ProjectionSource) -> Projection:
    """Project one fact. Total over ``DISPATCH``; anything else is refused."""
    handler = DISPATCH.get((view.version, view.kind))
    if handler is None:
        raise ProjectionRefused(
            "posting_unknown_fact_kind", f"v{view.version} {view.kind}"
        )
    return handler(view, src)


__all__ = [
    "DISPATCH",
    "AllocRow",
    "DocPlan",
    "FactView",
    "LateItemView",
    "NewPosition",
    "NonCashView",
    "Predecessor",
    "Projection",
    "ProjectionRefused",
    "ProjectionSource",
    "VarianceView",
    "VatState",
    "WithholdingView",
    "minor",
    "project",
]

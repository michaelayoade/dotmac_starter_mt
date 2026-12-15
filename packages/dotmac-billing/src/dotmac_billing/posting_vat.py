"""Settled-tax share arithmetic for the posting projection (GAP-7 design 5.4).

Pure: no database, no session. This is the re-homed ERP v2 ``billing_gl.vat``
arithmetic, keyed on a *tax key* (``tax_code_id`` where Tax evidence names one,
else ``treatment_code``) instead of an ERP treatment string, and with no account
anywhere: a movement moves the unsettled share ``R_k`` by ``deferral_delta`` and
the settled share by ``current_delta``. Billing computes the shares **whatever the
output-VAT timing** (design 5.8); accounting decides which account each share
lands on and whether a transfer is posted at all.

Vocabulary, per position ``k`` of a document:

* ``D_k``  tax deferred at issue (or the opening deferral of an imported item);
* ``R_k``  remaining unsettled share (sum of ``deferral_delta``);
* ``open`` the document's open amount, ``open_initial + sum(open_delta)``
  (recorded once per fact on the carrier position).

Rules (VAT-spec 4.3/4.4, unchanged from v2):

* release (settled delta ``d > 0``): ``r_k = min(R_k, HALF_EVEN(d x D_k / basis))``;
  the settling event that brings ``open`` to 0 takes all of ``R_k``;
* unrelease (deallocation ``x``): full -> exactly that allocation's net release;
  partial -> the same formula capped at it;
* credit (tax ``t_k``): debit the unsettled share ``min(t_k, R_k)`` and the settled
  share the rest; if ``open`` then reaches 0, close out the remaining ``R_k``;
* reversal: mirror predecessor movements, net of any closeout already undone.

Invariants after every fact: ``0 <= R_k <= D_k``, ``0 <= open <= basis`` and
``open == 0`` implies every ``R_k == 0``. A violation is refused
(``vat_invariant``); nothing is clamped silently.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final

ZERO: Final = Decimal(0)
CLOSEOUT_PREFIX: Final = "closeout:"


class ShareRefused(ValueError):
    """A stable, machine-readable refusal; nothing was written."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True, order=True)
class TaxKey:
    """The structural key of one tax position: ``(name, value)``.

    ``name`` is ``tax_code_id`` or ``treatment_code`` (the billing role
    catalogue's mapping-key alternatives); ``value`` is its text.
    """

    name: str
    value: str


def quantize(amount: Decimal, minor_units: int = 2) -> Decimal:
    return amount.quantize(Decimal(1).scaleb(-minor_units), rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True, slots=True)
class Move:
    key: TaxKey
    kind: str
    deferral_delta: Decimal
    current_delta: Decimal
    open_delta: Decimal = ZERO
    carrier: bool = False
    allocation_ref: str = ""


@dataclass(slots=True)
class Position:
    key: TaxKey
    deferred: Decimal  # D_k
    remaining: Decimal  # R_k
    treatment_code: str | None = None


@dataclass(slots=True)
class DocVat:
    document_id: object
    total: Decimal  # T
    open: Decimal
    positions: dict[TaxKey, Position]
    # Denominator of the release rate: the gross the deferral still covers. A
    # native invoice: T. A migrated part-paid item: the open amount at the opening.
    basis: Decimal = ZERO
    #: Issue date of the document the tax belongs to (selects the output-tax regime).
    issued_on: object = None
    net_release: dict[str, dict[TaxKey, Decimal]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    settled: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    closeouts: dict[str, dict[TaxKey, Decimal]] = field(
        default_factory=lambda: defaultdict(dict)
    )

    # The same credit can close an invoice and later be voided. Its carrier
    # survives even when the tax reduction itself is zero. Fold by reference,
    # including reversals of reversals, without relying on insertion order.
    credit_reductions: dict[str, Decimal] = field(default_factory=dict)

    def order(self) -> list[Position]:
        return [self.positions[k] for k in sorted(self.positions)]

    def carrier(self) -> TaxKey:
        return sorted(self.positions)[0]


def fold(doc: DocVat, move: Move) -> None:
    """Fold one movement into the state without checking invariants."""
    pos = doc.positions[move.key]
    pos.remaining += move.deferral_delta
    if move.carrier:
        doc.open += move.open_delta
    ref = move.allocation_ref
    if move.carrier and (
        move.kind == "credit_reduce"
        or (move.kind == "reverse" and ref.startswith(("credit:", "late:")))
    ):
        doc.credit_reductions[ref] = (
            doc.credit_reductions.get(ref, ZERO) - move.open_delta
        )
    if ref and move.kind in ("release", "unrelease", "reverse"):
        doc.net_release[ref][move.key] = (
            doc.net_release[ref].get(move.key, ZERO) - move.deferral_delta
        )
        if move.carrier:
            doc.settled[ref] -= move.open_delta
    if ref.startswith(CLOSEOUT_PREFIX):
        doc.closeouts[ref][move.key] = (
            doc.closeouts[ref].get(move.key, ZERO) - move.deferral_delta
        )


def apply(doc: DocVat, moves: tuple[Move, ...]) -> None:
    """Fold moves (so a later row of the same fact sees them) and enforce invariants."""
    for move in moves:
        fold(doc, move)
    check(doc)


def check(doc: DocVat) -> None:
    if doc.open < 0 or doc.open > doc.basis:
        raise ShareRefused("vat_invariant")
    for pos in doc.positions.values():
        if pos.remaining < 0 or pos.remaining > pos.deferred:
            raise ShareRefused("vat_invariant")
    if doc.open == 0 and any(p.remaining != 0 for p in doc.positions.values()):
        raise ShareRefused("vat_invariant")


def _first(doc: DocVat, key: TaxKey) -> bool:
    return key == doc.carrier()


def release(
    doc: DocVat, delta: Decimal, ref: str, minor_units: int = 2
) -> tuple[Move, ...]:
    """A settling event of ``delta`` (> 0) against the document."""
    if delta <= 0 or doc.open - delta < 0:
        raise ShareRefused("vat_invariant")
    closes = doc.open - delta == 0
    moves = []
    for pos in doc.order():
        share = (
            pos.remaining
            if closes
            else min(
                pos.remaining, quantize(delta * pos.deferred / doc.basis, minor_units)
            )
        )
        carrier = _first(doc, pos.key)
        moves.append(
            Move(
                pos.key,
                "release",
                -share,
                share,
                -delta if carrier else ZERO,
                carrier,
                ref,
            )
        )
    return tuple(moves)


def unrelease(
    doc: DocVat,
    delta: Decimal,
    offsets_ref: str | None,
    ref: str,
    minor_units: int = 2,
) -> tuple[Move, ...]:
    """Un-settle ``delta`` (> 0, the magnitude).

    With ``offsets_ref`` (a deallocation of one known allocation) the share is
    that allocation's own net release (full) or the capped formula (partial).
    Without one (a reallocation's leg) the same formula applies, capped at what
    the document has settled (``D_k - R_k``); a leg that returns the open amount
    to its basis restores everything.
    """
    if delta <= 0 or doc.open + delta > doc.basis:
        raise ShareRefused("vat_invariant")
    moves: list[Move] = []
    # A close-out that made open = 0 is reversed first (exact).
    if doc.open == 0:
        for tag, amounts in sorted(doc.closeouts.items()):
            for key in sorted(amounts):
                amount = amounts[key]
                if amount != 0:
                    moves.append(
                        Move(key, "uncloseout", amount, -amount, ZERO, False, tag)
                    )
    if offsets_ref is not None:
        if offsets_ref not in doc.net_release and offsets_ref not in doc.settled:
            raise ShareRefused("vat_allocation_unresolved")
        if delta > doc.settled[offsets_ref]:
            raise ShareRefused("vat_invariant")
        full = delta == doc.settled[offsets_ref]
        cap_ref = offsets_ref
    else:
        full = doc.open + delta == doc.basis
        cap_ref = ""
    uncloseout = {m.key: m.deferral_delta for m in moves}
    for pos in doc.order():
        if cap_ref:
            net = doc.net_release[cap_ref].get(pos.key, ZERO)
        else:
            net = pos.deferred - (pos.remaining + uncloseout.get(pos.key, ZERO))
        share = (
            net
            if full
            else min(net, quantize(delta * pos.deferred / doc.basis, minor_units))
        )
        carrier = _first(doc, pos.key)
        moves.append(
            Move(
                pos.key,
                "unrelease",
                share,
                -share,
                delta if carrier else ZERO,
                carrier,
                ref,
            )
        )
    return tuple(moves)


def credit(
    doc: DocVat,
    taxes: dict[TaxKey, Decimal],
    total: Decimal,
    tag: str,
) -> tuple[Move, ...]:
    """A credit note of ``total`` with tax ``taxes`` per key, against its original."""
    for key, tax in taxes.items():
        if tax != 0 and key not in doc.positions:
            raise ShareRefused("vat_position_missing")
    if total <= 0 or doc.open - total < 0:
        raise ShareRefused("vat_invariant")
    moves: list[Move] = []
    carrier = doc.carrier() if doc.positions else None
    remaining = {k: p.remaining for k, p in doc.positions.items()}
    for key in sorted(doc.positions):
        tax = taxes.get(key, ZERO)
        reduce = min(tax, remaining[key])
        current = tax - reduce
        remaining[key] -= reduce
        is_carrier = key == carrier
        moves.append(
            Move(
                key,
                "credit_reduce",
                -reduce,
                ZERO,
                -total if is_carrier else ZERO,
                is_carrier,
                tag,
            )
        )
        moves.append(Move(key, "credit_current", ZERO, -current, ZERO, False, tag))
    if doc.open - total == 0:
        for key in sorted(doc.positions):
            left = remaining[key]
            if left > 0:
                moves.append(
                    Move(
                        key, "closeout", -left, left, ZERO, False, CLOSEOUT_PREFIX + tag
                    )
                )
    return tuple(moves)


def reduce_open(doc: DocVat, amount: Decimal, tag: str) -> tuple[Move, ...]:
    """Reduce the open amount with no tax share (a credit whose tax was accounted
    elsewhere), closing out the remainder when open reaches 0."""
    if amount <= 0 or doc.open - amount < 0:
        raise ShareRefused("vat_invariant")
    if not doc.positions:
        return ()
    carrier = doc.carrier()
    moves = [
        Move(
            k,
            "credit_reduce",
            ZERO,
            ZERO,
            -amount if k == carrier else ZERO,
            k == carrier,
            tag,
        )
        for k in sorted(doc.positions)
    ]
    if doc.open - amount == 0:
        for key in sorted(doc.positions):
            left = doc.positions[key].remaining
            if left > 0:
                moves.append(
                    Move(
                        key, "closeout", -left, left, ZERO, False, CLOSEOUT_PREFIX + tag
                    )
                )
    return tuple(moves)


def negate(moves: tuple[Move, ...]) -> tuple[Move, ...]:
    """The mirror of a predecessor's stored movements."""
    return tuple(
        replace(
            m,
            kind="reverse",
            allocation_ref=m.allocation_ref or f"~{m.kind}",
            deferral_delta=-m.deferral_delta,
            current_delta=-m.current_delta,
            open_delta=-m.open_delta,
        )
        for m in moves
    )


def issue(
    document_id: object,
    total: Decimal,
    basis: Decimal,
    open_amount: Decimal,
    deferred: dict[TaxKey, tuple[Decimal, str | None]],
    *,
    kind: str,
) -> tuple[DocVat, tuple[Move, ...]]:
    """One position per tax key with a non-zero deferral; ``kind`` is ``defer``
    (a native invoice) or ``opening`` (an imported item or opening late debit)."""
    positions = {
        key: Position(key, tax, ZERO, treatment)
        for key, (tax, treatment) in deferred.items()
        if tax != 0
    }
    doc = DocVat(document_id, total, open_amount, positions, basis)
    moves = tuple(Move(k, kind, p.deferred, ZERO) for k, p in sorted(positions.items()))
    apply(doc, moves)
    return doc, moves


def apportion(
    total: Decimal, weights: dict[TaxKey, Decimal], minor_units: int = 2
) -> dict[TaxKey, Decimal]:
    """Split ``total`` over ``weights`` HALF_EVEN, the remainder to the last key
    (deterministic: keys in sorted order). Exact: the parts sum to ``total``."""
    keys = sorted(weights)
    denominator = sum(weights.values(), ZERO)
    out: dict[TaxKey, Decimal] = {}
    given = ZERO
    for index, key in enumerate(keys):
        if index == len(keys) - 1:
            share = total - given
        else:
            share = quantize(total * weights[key] / denominator, minor_units)
        out[key] = share
        given += share
    return out

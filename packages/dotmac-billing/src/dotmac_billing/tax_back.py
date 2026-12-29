"""What a void or a credit note takes off the tax of a sale, told in the same save
to whoever keeps the tax register.

A sale here is one determination of tax on one charge, kept with its obligation.
A credit note states its tax per treatment; the same figures are shared over the
sales that carry that treatment, by what is left of each, so the books and the
register say the same. What earlier credit notes took is worked out again from
what they state, in the order they happened; a voided one gives its part back."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any, Final, Protocol, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.money import Money
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing.commands import AppliedTaxSnapshotV1
from dotmac_billing.errors import BillingRuleViolation

#: A ``Partner`` whose target is a ``TaxRegister``.
SALE_TAX_POINT: Final = "billing.sale_tax"


class TaxRegister(Protocol):
    def take(
        self,
        db: Session,
        tenant_id: UUID,
        once_ref: str,
        day: date,
        sales: tuple[tuple[UUID, tuple[tuple[UUID, Money, Money], ...] | None], ...],
    ) -> None:
        """Per determination: (tax code, base, tax) taken off, or None for
        whatever is left."""

    def again(
        self,
        db: Session,
        tenant_id: UUID,
        once_ref: str,
        day: date,
        determinations: tuple[UUID, ...],
    ) -> None:
        """What ``once_ref`` took counts again."""


@dataclass(frozen=True, slots=True)
class _Sale:
    determination: UUID
    code: UUID
    treatment: str
    obligation: UUID
    base: Decimal
    tax: Decimal
    jurisdiction: UUID
    rule: UUID
    rule_version: int
    rate: Decimal


def _sales(db: Session, scope: Any, invoice: Any) -> list[_Sale]:
    from dotmac_billing import service

    plane = service._models(scope)
    line = plane.line
    statement = (
        select(line).where(line.document_id == invoice.id).order_by(line.line_number)
    )
    found: list[_Sale] = []
    for row in db.execute(service._where_scope(statement, scope, line)).scalars():
        obligation_id = row.obligation_id or invoice.obligation_id
        if obligation_id is None:
            continue
        obligation = service._one(
            db, scope=scope, model=plane.obligation, row_id=obligation_id
        )
        if obligation.tax_evidence is None:
            continue
        money = service._money(
            obligation.tax_amount, obligation.currency, obligation.minor_units
        )
        for item in service._decode_tax_evidence(
            obligation.tax_evidence, scope=scope, tax_amount=money
        ):
            if item.purpose != "invoice_tax":
                continue
            said = item.determination
            found.extend(
                _Sale(
                    said.determination_set_id,
                    part.tax_code_id,
                    part.treatment_code,
                    obligation_id,
                    part.base_amount.amount,
                    part.tax_amount.amount,
                    said.jurisdiction_id,
                    part.rule_id,
                    part.rule_version,
                    part.lines[0].rate or Decimal(0),
                )
                for part in said.components
            )
    return found


def _spread(
    total: Decimal, left: dict[Any, Decimal], first: set[Any], places: int
) -> dict[Any, Decimal]:
    """``total`` over ``left``, in proportion, never more than is left of each;
    ``first`` (a credited line) before the others."""
    unit = Decimal(1).scaleb(-places)
    out = {key: Decimal(0) for key in left}
    for keys in (
        [k for k in left if k in first],
        [k for k in left if k not in first],
    ):
        whole = sum((left[k] for k in keys), Decimal(0))
        if whole <= 0 or total <= 0:
            continue
        here = min(total, whole)
        for key in keys:
            out[key] = (here * left[key] / whole).quantize(unit, ROUND_DOWN)
        rest = here - sum((out[k] for k in keys), Decimal(0))
        for key in keys:
            more = min(unit, left[key] - out[key], rest)
            out[key] += more
            rest -= more
        total -= here
    return out


@dataclass(slots=True)
class _Left:
    sales: list[_Sale]
    places: int
    base: dict[UUID, Decimal]  # per determination: its taxes stand on one amount
    tax: list[Decimal]

    def take(
        self,
        pre_tax: Decimal,
        by_treatment: dict[str, Decimal],
        obligation: UUID | None,
    ) -> tuple[dict[UUID, Decimal], dict[int, Decimal]]:
        """What a credit of ``pre_tax`` and these taxes takes, off what is left."""
        mine = {i for i, sale in enumerate(self.sales) if sale.obligation == obligation}
        bases = _spread(
            pre_tax,
            self.base,
            {self.sales[i].determination for i in mine},
            self.places,
        )
        taxes: dict[int, Decimal] = {}
        for treatment, amount in by_treatment.items():
            of = {
                i: self.tax[i]
                for i, sale in enumerate(self.sales)
                if sale.treatment == treatment
            }
            if amount > sum(of.values(), Decimal(0)):
                raise BillingRuleViolation(
                    "credit_tax_exceeds_invoice",
                    "more tax would be credited than the invoice still carries",
                )
            taxes |= _spread(amount, of, mine, self.places)
        return bases, taxes

    def move(
        self, taken: tuple[dict[UUID, Decimal], dict[int, Decimal]], sign: int
    ) -> None:
        bases, taxes = taken
        for determination, amount in bases.items():
            self.base[determination] -= sign * amount
        for index, amount in taxes.items():
            self.tax[index] -= sign * amount


def _fresh(sales: list[_Sale], places: int) -> _Left:
    return _Left(
        sales,
        places,
        {sale.determination: sale.base for sale in sales},
        [sale.tax for sale in sales],
    )


def _credited_obligation(db: Session, scope: Any, note: Any) -> UUID | None:
    from dotmac_billing import service

    line = service._models(scope).line
    statement = select(line).where(line.document_id == note.id)
    row = db.execute(service._where_scope(statement, scope, line)).scalars().first()
    if row is None or row.credits_line_id is None:
        return None
    credited = service._one(db, scope=scope, model=line, row_id=row.credits_line_id)
    return cast("UUID | None", credited.obligation_id)


def _taken_by(db: Session, scope: Any, left: _Left, note: Any) -> Any:
    from dotmac_billing import service

    tax = service._models(scope).tax
    statement = select(tax).where(tax.document_id == note.id)
    by_treatment: dict[str, Decimal] = {}
    for row in db.execute(service._where_scope(statement, scope, tax)).scalars():
        by_treatment[row.treatment_code] = (
            by_treatment.get(row.treatment_code, Decimal(0)) + row.tax_amount
        )
    return left.take(note.subtotal, by_treatment, _credited_obligation(db, scope, note))


def _replayed(
    db: Session, scope: Any, invoice: Any, left: _Left, *, but: UUID | None = None
) -> _Left:
    """``left`` after every credit note of the invoice, apart from ``but``."""
    from dotmac_billing import service

    plane = service._models(scope)
    document, event = plane.document, plane.event
    notes = select(document).where(
        document.credits_document_id == invoice.id,
        document.document_kind == "credit_note",
        document.issued_at.is_not(None),
    )
    happened: list[tuple[datetime, int, str, Any]] = []
    for note in db.execute(service._where_scope(notes, scope, document)).scalars():
        if note.id == but:
            continue
        happened.append((note.created_at, 0, str(note.id), note))
        voided = select(event).where(
            event.document_id == note.id, event.event_kind == "voided"
        )
        for row in db.execute(service._where_scope(voided, scope, event)).scalars():
            happened.append((row.created_at, 1, str(note.id), note))
    taken: dict[str, Any] = {}
    for _, voided_one, key, note in sorted(happened, key=lambda item: item[:3]):
        if voided_one:
            left.move(taken.pop(key), -1)
        else:
            taken[key] = _taken_by(db, scope, left, note)
            left.move(taken[key], 1)
    return left


def snapshots_for_credit(
    db: Session,
    *,
    scope: Any,
    invoice: Any,
    pre_tax: Money,
    tax: Money,
    obligation: UUID | None,
) -> tuple[AppliedTaxSnapshotV1, ...]:
    """The tax lines of a credit note on an invoice whose tax is kept with its
    charges; () where it is not."""
    sales = _sales(db, scope, invoice)
    if not sales:
        return ()
    left = _replayed(db, scope, invoice, _fresh(sales, invoice.minor_units))
    mine = {i for i, sale in enumerate(sales) if sale.obligation == obligation}
    bases = _spread(
        pre_tax.amount,
        left.base,
        {sales[i].determination for i in mine},
        left.places,
    )
    taxes = _spread(tax.amount, dict(enumerate(left.tax)), mine, left.places)
    if sum(taxes.values(), Decimal(0)) != tax.amount:
        raise BillingRuleViolation(
            "credit_tax_exceeds_invoice",
            "more tax would be credited than the invoice still carries",
        )
    grouped: dict[tuple[str, str, str, str, Decimal], list[int]] = {}
    for i, sale in enumerate(sales):
        key = (
            sale.treatment,
            str(sale.jurisdiction),
            str(sale.rule),
            str(sale.rule_version),
            sale.rate,
        )
        grouped.setdefault(key, []).append(i)

    def money(amount: Decimal) -> Money:
        return Money.of(amount, tax.currency)

    return tuple(
        AppliedTaxSnapshotV1(
            treatment_code=treatment,
            jurisdiction_code=jurisdiction,
            policy_id=rule,
            policy_version=version,
            rate=rate,
            taxable_basis=money(
                sum(
                    (bases[d] for d in {sales[i].determination for i in found}),
                    Decimal(0),
                )
            ),
            tax_amount=money(sum((taxes[i] for i in found), Decimal(0))),
        )
        for (treatment, jurisdiction, rule, version, rate), found in grouped.items()
    )


def _registers() -> tuple[TaxRegister, ...]:
    try:
        entries = active_contributions(SALE_TAX_POINT)
    except ContributionError:  # no module is composed: nothing keeps a register
        return ()
    return tuple(cast(Any, entry).target for entry in entries)


def register_answers() -> bool:
    return bool(_registers())


def register_missing(db: Session, scope: Any, invoice: Any) -> bool:
    """The invoice's tax stands in the register and nothing keeps it now."""
    return bool(_sales(db, scope, invoice)) and not register_answers()


def _absent() -> BillingRuleViolation:
    return BillingRuleViolation(
        "tax_register_absent",
        "This invoice's tax stands in the tax register, and nothing that keeps "
        "the register answers. Nothing was changed: switch it on and try again.",
    )


def _day(document: Any, moment: datetime) -> date:
    return moment.astimezone(ZoneInfo(document.timezone)).date()


def invoice_voided(db: Session, *, scope: Any, invoice: Any, at: datetime) -> None:
    """Whatever credit notes left of its tax is taken back, on the void's day."""
    sales = _sales(db, scope, invoice)
    if not sales:  # it carries no tax: nothing stands in a register
        return
    registers = _registers()
    if not registers:
        raise _absent()
    whole = tuple(
        (determination, None)
        for determination in dict.fromkeys(sale.determination for sale in sales)
    )
    for register in registers:
        register.take(db, scope.tenant_id, invoice.id.hex, _day(invoice, at), whole)


def credit_issued(db: Session, *, scope: Any, invoice: Any, note: Any) -> None:
    sales = _sales(db, scope, invoice)
    if not sales:
        return
    left = _replayed(
        db, scope, invoice, _fresh(sales, invoice.minor_units), but=note.id
    )
    bases, taxes = _taken_by(db, scope, left, note)
    parts: dict[UUID, list[tuple[UUID, Money, Money]]] = {}
    for i, sale in enumerate(sales):
        base, tax = bases.get(sale.determination, Decimal(0)), taxes.get(i, Decimal(0))
        if base or tax:
            parts.setdefault(sale.determination, []).append(
                (sale.code, _money(base, note), _money(tax, note))
            )
    if not parts:
        return
    registers = _registers()
    if not registers:
        raise _absent()
    for register in registers:
        register.take(
            db,
            scope.tenant_id,
            note.id.hex,
            _day(note, note.issued_at),
            tuple((key, tuple(value)) for key, value in parts.items()),
        )


def _money(amount: Decimal, document: Any) -> Money:
    from dotmac_billing import service

    return service._money(amount, document.currency, document.minor_units)


def credit_voided(db: Session, *, scope: Any, note: Any, at: datetime) -> None:
    from dotmac_billing import service

    invoice = service._one(
        db,
        scope=scope,
        model=service._models(scope).document,
        row_id=note.credits_document_id,
    )
    determinations = tuple(
        dict.fromkeys(s.determination for s in _sales(db, scope, invoice))
    )
    if not determinations:
        return
    registers = _registers()
    if not registers:
        raise _absent()
    for register in registers:
        register.again(db, scope.tenant_id, note.id.hex, _day(note, at), determinations)

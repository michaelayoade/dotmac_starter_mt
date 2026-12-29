"""What expenses puts in the books, through the kernel's one ledger port.

Every entry is built from the frozen rows by ``consequences`` and recorded back
as that document's accounting receipt, so the claim liability's own rules (no
money moves before the cost is booked) hold here as for any other assembly.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from dotmac_kernel.booking import (
    Entry,
    Ledger,
    LedgerRefusal,
    Line,
    bound_ledger,
    has_books,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_currency
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.rates import document_rate
from dotmac_kernel.settings_resolver import SettingSpec, resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses import claim_sending
from dotmac_expenses.consequences import (
    ExpenseAccountingConsequence,
    build_claim_liability_consequence,
)
from dotmac_expenses.contracts import (
    AcceptClaimForReimbursement,
    AcceptedClaimLine,
    ClaimAccountingReceiptInput,
    ClaimInputVat,
    InvalidLifecycle,
)
from dotmac_expenses.liability import (
    accept_claim_for_reimbursement,
    record_claim_accounting_receipt,
)
from dotmac_expenses.models import (
    CashAdvance,
    ClaimLiability,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    PaidBy,
)
from dotmac_expenses.money_settings import CLAIM_VAT, OWED_ACCOUNT, VAT_ACCOUNT

OWNER = "expenses"


#: The tax register, where the application composes it (``tax_link``).
_TAX: list = []


def use_tax_register(register: object) -> None:
    _TAX[:] = [register]


def take_back_tax(
    db: Session, tenant_id: UUID, claim: ExpenseClaim, day: date, at: datetime
) -> None:
    """The claim is cancelled: what its lines put in the register comes out."""
    for register in _TAX:
        for line in claim.lines:
            register.take_back(db, tenant_id, line.id, day, at)


def take_back_tax_line(
    db: Session,
    tenant_id: UUID,
    line: ExpenseClaimLine,
    day: date,
    at: datetime,
    once_ref: str,
) -> None:
    """One claim line was refunded in full."""
    category = db.get(ExpenseCategory, line.category_id)
    code = None if category is None else category.tax_code
    for register in _TAX:
        register.take_back(db, tenant_id, line.id, day, at, once_ref, code)


def take_back_tax_part(
    db: Session,
    tenant_id: UUID,
    line: ExpenseClaimLine,
    base: Decimal,
    tax: Decimal,
    code: str,
    day: date,
    at: datetime,
    once_ref: str,
) -> Decimal | None:
    """A part of one claim line was refunded. What of its tax comes out of the
    register; None where there is no register."""
    category = db.get(ExpenseCategory, line.category_id)
    for register in _TAX:
        return register.take_back_part(
            db,
            tenant_id,
            line.id,
            None if category is None else category.tax_code,
            base,
            tax,
            code,
            day,
            at,
            once_ref,
        )
    return None


def put_back_tax_line(
    db: Session,
    tenant_id: UUID,
    line: ExpenseClaimLine,
    day: date,
    at: datetime,
    once_ref: str,
) -> None:
    """The refund was a mistake: the line's tax counts again."""
    category = db.get(ExpenseCategory, line.category_id)
    if category is None or category.tax_code is None:
        return
    for register in _TAX:
        register.put_back(db, tenant_id, line.id, category.tax_code, day, at, once_ref)


def check_tax(db: Session, tenant_id: UUID, claim: ExpenseClaim, at: datetime) -> None:
    """What the tax register would refuse, said when the claim is handed in."""
    if not _TAX or claim.currency_code != company_currency(db, tenant_id):
        return
    if resolve(db, CLAIM_VAT, tenant_id=tenant_id) != ClaimInputVat.IMMEDIATE.value:
        return
    for number, line in enumerate(claim.lines, start=1):
        if not line.tax_amount:
            continue
        category = db.scalar(
            select(ExpenseCategory).where(
                ExpenseCategory.tenant_id == tenant_id,
                ExpenseCategory.id == line.category_id,
            )
        )
        if category is None or category.tax_code is None:
            continue
        _TAX[0].check(
            db,
            tenant_id,
            number=number,
            line_id=line.id,
            code_id=category.tax_code,
            day=line.expense_date,
            base=line.claimed_amount - line.tax_amount,
            tax=line.tax_amount,
            code=claim.currency_code,
            at=at,
        )


def ledger_if_any() -> Ledger | None:
    """The ledger of this application's books; none where there are no books,
    also where what is to be booked is kept."""
    return bound_ledger() if has_books() else None


def the_ledger() -> Ledger:
    """For money that is booked or not done at all."""
    ledger = ledger_if_any()
    if ledger is None:
        raise LedgerRefusal("No ledger is installed.")
    return ledger


def account_of(db: Session, tenant_id: UUID, spec: SettingSpec[str]) -> UUID:
    said = resolve(db, spec, tenant_id=tenant_id).strip()
    try:
        return UUID(said)
    except ValueError:
        raise InvalidLifecycle(f"set the account '{spec.label}' first") from None


def kept_rate(
    db: Session,
    tenant_id: UUID,
    document: ExpenseClaim | CashAdvance,
    day: date,
    actor: str,
) -> Decimal | None:
    """The rate of a claim or advance in another currency: the company's of
    ``day``, asked once and kept, so that what pays it off is booked at the
    same. No rate entered: refused. No rate module: none, and the ledger
    refuses another currency without one."""
    if document.currency_code == company_currency(db, tenant_id):
        return None
    if document.rate is None:
        rate = document_rate(
            db,
            tenant_id,
            document.currency_code,
            day,
            actor_id=actor,
            document=(
                "expense_claim"
                if isinstance(document, ExpenseClaim)
                else "cash_advance",
                document.id,
            ),
        )
        if rate is None:
            return None
        document.rate = rate.quantize(Decimal("0.000001"), rounding=DEFAULT_ROUNDING)
        db.flush()
    return document.rate


#: What a line pays off: the owner, kind and id the debt was booked under. The
#: ledger books the difference of the two rates to currency gain and loss.
Settles = Mapping[str, tuple[str, str, UUID]]


def paying_rate(
    db: Session,
    tenant_id: UUID,
    code: str,
    day: date,
    actor: str,
    document: tuple[str, UUID],
) -> Decimal | None:
    """The rate of the day money moves; none in the company's currency. No rate
    entered: refused."""
    if code == company_currency(db, tenant_id):
        return None
    rate = document_rate(db, tenant_id, code, day, actor_id=actor, document=document)
    return (
        None
        if rate is None
        else rate.quantize(Decimal("0.000001"), rounding=DEFAULT_ROUNDING)
    )


def entry_of(
    consequence: ExpenseAccountingConsequence,
    rate: Decimal | None = None,
    settles: Settles | None = None,
) -> Entry:
    return Entry(
        rate=rate,
        day=consequence.posting_date,
        currency=consequence.currency_code,
        lines=tuple(
            Line(
                UUID(line.account_ref),
                debit=line.debit,
                credit=line.credit,
                dimensions=tuple((UUID(a), UUID(b)) for a, b in line.dimension_refs),
                settles=(settles or {}).get(line.account_ref),
            )
            for line in consequence.entries
        ),
    )


def book(
    db: Session,
    *,
    tenant_id: UUID,
    kind: str,
    consequence: ExpenseAccountingConsequence,
    document_id: UUID,
    actor: str,
    at: datetime,
    posting_date: date | None = None,
    bank_account_ref: str | None = None,
    rate: Decimal | None = None,
    settles: Settles | None = None,
) -> None:
    """Book one claim document and keep the receipt for it."""
    reference = the_ledger().book(
        db,
        tenant_id=tenant_id,
        owner=OWNER,
        kind=kind,
        document_id=document_id,
        entry=entry_of(consequence, rate, settles),
        actor_id=actor,
    )
    reference = reference or f"kept:{document_id}"
    record_claim_accounting_receipt(
        db,
        scope=TenantScope(tenant_id),
        command=ClaimAccountingReceiptInput(
            document_kind=consequence.source.document_kind,
            document_id=UUID(consequence.source.document_id),
            consequence_fingerprint=consequence.fingerprint,
            accounting_reference=reference,
            accounting_evidence_fingerprint=sha256(reference.encode()).hexdigest(),
            posting_date=posting_date,
            bank_account_ref=bank_account_ref,
        ),
        idempotency_key=f"receipt:{consequence.source.document_kind}:{document_id}",
        idempotency_expires_at=None,
        recorded_at=at,
    )


def book_approved_claim(
    db: Session, *, tenant_id: UUID, claim: ExpenseClaim, actor: str, at: datetime
) -> ClaimLiability | None:
    """Each category's cost to its account, the total owed to the person. Once
    per claim. An application with no ledger bound keeps its own road."""
    if ledger_if_any() is None:
        return None
    if not (claim.total_approved_amount or Decimal(0)):
        return None  # approved at nothing: no cost, nothing owed
    db.flush()
    if claim_sending.sent(db, tenant_id, claim.id) is not None:
        return None  # finance books it
    if claim.paid_by == PaidBy.COMPANY_CARD.value:
        from dotmac_expenses.cards import waiting_account

        owed = waiting_account(db, claim)  # the company paid: nobody is owed
    else:
        owed = account_of(db, tenant_id, OWED_ACCOUNT)
    recovers = (
        resolve(db, CLAIM_VAT, tenant_id=tenant_id) == ClaimInputVat.IMMEDIATE.value
    )
    register = _TAX[0] if _TAX else None
    abroad = claim.currency_code != company_currency(db, tenant_id)
    lines = []
    registered = []
    for line in claim.lines:
        if not (line.approved_amount or Decimal(0)):
            continue
        category = db.scalar(
            select(ExpenseCategory).where(
                ExpenseCategory.tenant_id == tenant_id,
                ExpenseCategory.id == line.category_id,
            )
        )
        if category is None or category.expense_account_id is None:
            named = category.name if category else "?"
            raise InvalidLifecycle(f"the category '{named}' has no account")
        tax = Decimal(0)
        if recovers and line.tax_amount:
            # In the share that was approved.
            tax = line.tax_amount * line.approved_amount / line.claimed_amount
            tax = tax.quantize(Decimal("0.01"), rounding=DEFAULT_ROUNDING)
            if register is not None:
                # only a category that names its tax deducts; not abroad
                if category.tax_code is None or abroad:
                    tax = Decimal(0)
                else:
                    charged = tax
                    tax = register.deductible(
                        db,
                        tenant_id,
                        category.tax_code,
                        line.expense_date,
                        charged,
                        claim.currency_code,
                        list(claim.lines).index(line) + 1,
                    )
                    registered.append((line, category.tax_code, charged, tax))
        lines.append(
            AcceptedClaimLine(
                claim_line_id=line.id,
                expense_account_ref=str(category.expense_account_id),
                tax_amount=tax,
                tax_account_ref=(
                    str(account_of(db, tenant_id, VAT_ACCOUNT)) if tax else None
                ),
            )
        )
    liability = accept_claim_for_reimbursement(
        db,
        scope=TenantScope(tenant_id),
        command=AcceptClaimForReimbursement(
            claim_id=claim.id,
            liability_account_ref=str(owed),
            acceptance_reference=claim.reference,
            accepted_by=actor,
            lines=tuple(lines),
            input_vat_mode=(
                ClaimInputVat.IMMEDIATE if recovers else ClaimInputVat.NONE
            ),
        ),
        idempotency_key=f"claim:{claim.id}",
        idempotency_expires_at=None,
        accepted_at=at,
    )
    book(
        db,
        tenant_id=tenant_id,
        kind="claim",
        consequence=build_claim_liability_consequence(
            db, tenant_id=tenant_id, liability_id=liability.id
        ),
        document_id=liability.id,
        actor=actor,
        at=at,
        rate=kept_rate(db, tenant_id, claim, claim.claim_date, actor),
    )
    for line, code_id, charged, claimed in registered:
        register.record(
            db,
            tenant_id,
            line_id=line.id,
            code_id=code_id,
            day=line.expense_date,
            base=line.approved_amount - charged,
            tax=charged,
            claimed=claimed,
            code=claim.currency_code,
            evidence=claim.reference,
            at=at,
        )
    return liability


__all__ = [
    "OWNER",
    "account_of",
    "book",
    "book_approved_claim",
    "check_tax",
    "entry_of",
    "ledger_if_any",
    "take_back_tax",
    "use_tax_register",
]

"""What an invoice says besides its lines: who the company and the customer are,
its tax, its number series and how it is paid. One source for an invoice
somebody types and one made from a charge.

Each value is read on the day the invoice is made and kept on it. A missing one
refuses with the reason. What billing may not import is handed to it by the
module that owns it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    loaded_modules,
)
from dotmac_kernel.display import company_country
from dotmac_kernel.money import Money
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing.account_terms import customer_of_account
from dotmac_billing.contracts import (
    PartyDocumentSnapshotV1,
    PaymentInstructionsSnapshotV1,
    PostalAddressSnapshotV1,
    RegisteredIdentifierSnapshotV1,
)
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.invoice_setup import CHARGES_VAT, INVOICE_SERIES, InvoicePayment
from dotmac_billing.paper_buttons import PAY_LINK

SELLER_POINT: Final = "billing.seller"
CUSTOMER_POINT: Final = "billing.customer_details"
NUMBERS_POINT: Final = "billing.document_numbers"
ACCOUNTS_POINT: Final = "billing.payment_accounts"

#: Why nothing is invoiced while VAT has no answer, naming the setting.
VAT_UNANSWERED: Final = (
    'No tax is set up here. If the company charges no VAT, switch off "The company '
    'charges VAT" in the settings "What invoices say"; if it does, set up tax.'
)
#: The category a charge says when no tax is due on it.
EXEMPT: Final = "exempt"


class DocumentsRefused(Exception):
    """Something the invoice needs is missing: ``said`` says what, for finance.
    Raised before anything of the invoice or its tax is stored."""

    def __init__(self, code: str, said: str) -> None:
        super().__init__(code)
        self.said = said
        #: Of the charge that was refused, where one was asked.
        self.key: Any = None
        self.billing_account_id: UUID | None = None
        #: The restore that holds it (its mark); None for every other refusal.
        self.restore: str | None = None

    @property
    def code(self) -> str:
        """The stable machine code (the first argument)."""
        return str(self.args[0])


def partner(point: str, missing: str) -> Any:
    try:
        found = active_contributions(point)
    except ContributionError:
        found = ()
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    raise DocumentsRefused("documents_not_composed", missing)


def refusing(work: Callable[[], Any]) -> Any:
    """A refusal of the documents side, said as billing's."""
    try:
        return work()
    except DocumentsRefused as error:
        raise BillingRuleViolation(error.args[0], error.said) from error


def payment_account(
    db: Session, tenant_id: UUID, account_code: str, currency_code: str
) -> dict[str, str | None] | None:
    accounts = partner(ACCOUNTS_POINT, "No module offers bank accounts.")
    return accounts.details(db, tenant_id, account_code, currency_code)


def offered_accounts(
    db: Session, tenant_id: UUID, currency_code: str
) -> list[dict[str, str | None]]:
    """The accounts a customer may be told to transfer to; none where no module
    offers bank accounts."""
    try:
        accounts = partner(ACCOUNTS_POINT, "No module offers bank accounts.")
    except DocumentsRefused:
        return []
    return list(accounts.offered(db, tenant_id, currency_code))


#: Who says the tax of a charge: the link with the tax module.
TAX_POINT: Final = "billing.tax"


@dataclass(frozen=True, slots=True)
class Taxed:
    """What tax says of one amount on one day. Nothing is stored until
    ``determine``."""

    net: Money
    tax: Money
    gross: Money
    #: Of the tax jurisdiction, for the seller's address.
    country: str | None
    #: ``determine(at, expected_of) -> (net, tax, gross, evidence, commercial
    #: sources)``. ``expected_of``: the billing account whose expected
    #: withholding is noted; ``None`` notes none.
    determine: Callable[
        [datetime, UUID | None], tuple[Money, Money, Money, tuple, tuple]
    ]
    #: What the giver worked out, handed back to its ``determine``.
    prepared: Any = None


def taxes() -> Any:
    """``None``: no tax module runs with this one."""
    try:
        found = active_contributions(TAX_POINT)
    except ContributionError:
        return None
    return next((e.target for e in found if getattr(e, "target", None)), None)


def untaxed(db: Session, tenant_id: UUID) -> None:
    """Where no tax module answers: refused while the company charges VAT, also
    for a line marked exempt. Else every line is exempt. Never silently without
    tax."""
    if resolve(db, CHARGES_VAT, tenant_id=tenant_id):
        raise DocumentsRefused("tax_not_set_up", VAT_UNANSWERED)


def taxed_of(
    db: Session,
    tenant_id: UUID,
    category: str,
    amount: Money,
    day: date,
    *,
    source_ref: str,
    customer_id: UUID | None,
    price_includes_tax: bool,
) -> Taxed:
    """Never a zero or a guessed tax: without a tax module ``untaxed``
    answers."""
    giver = taxes()
    if giver is not None:
        found = giver.of(
            db,
            tenant_id,
            category,
            amount,
            day,
            source_ref=source_ref,
            customer_id=customer_id,
            price_includes_tax=price_includes_tax,
        )
        # storing it is a call of the entry, so the point says that it writes
        return replace(
            found,
            determine=lambda at, expected_of=None: giver.determine(
                db, tenant_id, found.prepared, at, expected_of
            ),
        )
    untaxed(db, tenant_id)
    nothing = Money(amount.amount * 0, amount.currency)
    return Taxed(
        amount,
        nothing,
        amount,
        company_country(db, tenant_id) or None,
        lambda at, expected_of=None: (amount, nothing, amount, (), ()),
    )


def tax_on(
    db: Session,
    *,
    tenant_id: UUID,
    category: str,
    amount: Money,
    price_includes_tax: bool,
    day: Any,
    billing_account_id: UUID | None = None,
    customer_id: UUID | None = None,
) -> tuple[Money, Money, Money]:
    """(without tax, tax, with tax) as an invoice of ``day`` to the account's
    customer would say it, and refused as the invoice would be. Nothing is
    stored. ``customer_id``: for one who has no billing account yet; with an
    account, the account's customer counts."""
    if billing_account_id is not None:
        customer_id = customer_of_account(
            db, scope=TenantScope(tenant_id), account_id=billing_account_id
        )
    found = taxed_of(
        db,
        tenant_id,
        category,
        amount,
        day,
        source_ref="money_flows.quote",
        customer_id=customer_id,
        price_includes_tax=price_includes_tax,
    )
    return found.net, found.tax, found.gross


class Numbers:
    def allocate(
        self,
        db: Session,
        *,
        scope: TenantScope,
        series_code: str,
        reference_date: Any,
        idempotency_key: str,
        document_reference: str,
    ) -> str:
        numbers = partner(NUMBERS_POINT, "No module gives document numbers.")
        return numbers.allocate(
            db,
            scope.tenant_id,
            series_code=series_code,
            prefix="INV-",
            reference_date=reference_date,
            idempotency_key=idempotency_key,
            document_reference=document_reference,
        )


def parties(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID,
    *,
    taxed: bool,
    country: str | None,
) -> tuple[PartyDocumentSnapshotV1, PartyDocumentSnapshotV1]:
    """(the company, the customer) as an invoice prints them. ``country``: of
    the tax jurisdiction."""
    seller = partner(SELLER_POINT, "No module says who the company is.").details(
        db, tenant_id
    )
    if seller is None:
        raise DocumentsRefused(
            "company_details_missing",
            "Set the legal name and address on the Organisation page.",
        )
    if taxed and not seller["tax_number"]:
        raise DocumentsRefused(
            "company_tax_number_missing",
            "Set the tax number on the Organisation page: an invoice with "
            "VAT prints it.",
        )
    customers = partner(CUSTOMER_POINT, "No module says who the customer is.")
    customer = customers.details(db, tenant_id, customer_id)
    if customer is None:
        raise DocumentsRefused(
            "customer_address_missing", "The customer has no main address."
        )
    customer_country = customer["country_code"]
    if not customer_country:
        raise DocumentsRefused(
            "customer_country_missing", "The customer's address has no country."
        )
    if not country and taxes() is None:
        raise DocumentsRefused(
            "company_country_missing",
            "Set the company's country in the display settings.",
        )
    if not country:
        raise DocumentsRefused(
            "country_missing", "The tax jurisdiction names no country."
        )
    lines = seller["lines"]
    numbered = taxes() is not None or resolve(db, CHARGES_VAT, tenant_id=tenant_id)
    customer_tax_number = customer.get("tax_number")
    return (
        PartyDocumentSnapshotV1(
            legal_name=seller["name"],
            address=PostalAddressSnapshotV1(
                line_one=lines[0],
                country_code=country,
                line_two=", ".join(lines[1:]) or None,
            ),
            registered_identifiers=tuple(
                RegisteredIdentifierSnapshotV1(name, value)
                for name, value in (
                    ("tax_number", seller["tax_number"] if numbered else None),
                    ("email", seller.get("email")),
                    ("phone", seller.get("phone")),
                )
                if value
            ),
        ),
        PartyDocumentSnapshotV1(
            legal_name=str(customer["name"]),
            address=PostalAddressSnapshotV1(
                line_one=str(customer["line_one"]),
                country_code=customer_country,
                line_two=customer["line_two"],
                city=customer["city"],
                region=customer["region"],
                postal_code=customer["postal_code"],
            ),
            registered_identifiers=(
                (RegisteredIdentifierSnapshotV1("tax_number", customer_tax_number),)
                if customer_tax_number
                else ()
            ),
        ),
    )


def paid_by(
    db: Session, tenant_id: UUID, currency_code: str, *, prepaid: bool
) -> PaymentInstructionsSnapshotV1:
    """How an invoice in this currency says it is paid."""
    choice = db.scalar(
        select(InvoicePayment).where(
            InvoicePayment.tenant_id == tenant_id,
            InvoicePayment.currency_code == currency_code,
        )
    )
    if choice is None:
        if not prepaid:
            raise DocumentsRefused(
                "payment_instructions_unset",
                f"Say how to pay invoices in {currency_code}.",
            )
        return PaymentInstructionsSnapshotV1(method_code="balance")
    if not choice.account_code:
        online = pays_online(db, tenant_id)
        return _paid_without_account(
            choice, currency_code, prepaid=prepaid, online=online
        )
    try:
        account = payment_account(db, tenant_id, choice.account_code, currency_code)
    except DocumentsRefused:  # nobody offers accounts: switched off, or never on
        raise DocumentsRefused(
            "payment_account_without_banking",
            "No bank accounts are offered here: use Set bank details under "
            "Ways to pay.",
        ) from None
    if account is None:
        raise DocumentsRefused(
            "payment_account_unusable",
            "The bank account chosen for invoices may no longer be shown.",
        )
    return PaymentInstructionsSnapshotV1(method_code="bank_transfer", **account)


def pays_online(db: Session, tenant_id: UUID) -> bool:
    """A payment can be made now, so "pay online" says something true: asked of
    whoever makes the pay link, where Payments and Money Flows run."""
    try:
        running = loaded_modules().codes
    except ContributionError:
        return False
    if not ({"payments", "money_flows"} <= set(running) and PAY_LINK):
        return False
    return PAY_LINK[0][2](db, tenant_id)


def _paid_without_account(
    choice: InvoicePayment, currency_code: str, *, prepaid: bool, online: bool
) -> PaymentInstructionsSnapshotV1:
    if choice.account_number:
        return PaymentInstructionsSnapshotV1(
            method_code="bank_transfer",
            bank_name=choice.bank_name,
            account_name=choice.account_name,
            account_reference=choice.account_number,
        )
    if choice.cash:
        return PaymentInstructionsSnapshotV1(
            method_code="cash", narrative="Pay in cash"
        )
    if online:
        return PaymentInstructionsSnapshotV1(method_code="online")
    if prepaid:
        return PaymentInstructionsSnapshotV1(method_code="balance")
    raise DocumentsRefused(
        "payment_instructions_unset",
        f"Say how to pay invoices in {currency_code}: an account, bank details "
        "or cash.",
    )


def series_of(db: Session, tenant_id: UUID, typed: str | None = None) -> str:
    """The number series of an invoice: the typed one, else the company's."""
    series = typed or str(resolve(db, INVOICE_SERIES, tenant_id=tenant_id))
    if series != INVOICE_SERIES.default and not partner(
        NUMBERS_POINT, "No module gives document numbers."
    ).has(db, tenant_id, series):
        raise DocumentsRefused(
            "series_unknown", f"There is no number series {series!r}."
        )
    return series


__all__ = [
    "ACCOUNTS_POINT",
    "CUSTOMER_POINT",
    "EXEMPT",
    "NUMBERS_POINT",
    "SELLER_POINT",
    "TAX_POINT",
    "VAT_UNANSWERED",
    "DocumentsRefused",
    "Numbers",
    "Taxed",
    "offered_accounts",
    "paid_by",
    "parties",
    "partner",
    "pays_online",
    "payment_account",
    "series_of",
    "tax_on",
    "taxed_of",
    "taxes",
    "untaxed",
]

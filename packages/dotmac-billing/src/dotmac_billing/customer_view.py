"""An invoice's lines, and money received.

Records billing's own commands write, described so that a customer and a
reseller can read their own in the portal: reading only, issued invoices only,
never a draft. A line is seen through its invoice; what was put on an invoice
is said on the invoice itself (``invoice_page``).
Which billing accounts are a person's is said by the application.
"""

from __future__ import annotations

from typing import Any

from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Use,
    amount,
    currency,
    existing,
    kept,
    kind,
    link,
    moment,
    none,
    quantity,
    shown_to,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import Paper, resource
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER, LocalizedText
from sqlalchemy import select

from dotmac_billing import (  # noqa: F401
    account_kind,
    invoice_page,
    models,
    passing,
    payment_banks,
)
from dotmac_billing.account_holder import customer_name, customer_names

# invoice_page declares billing_invoice, which a line links to
from dotmac_billing.money_buttons import NAME_BANK, TAKE_BACK, TAKE_OFF
from dotmac_billing.paper_buttons import button, copy_of

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
#: Outsiders who read their own invoices and payments.
_OUTSIDERS = (CUSTOMER, RESELLER)


def _seen(fields: tuple[str, ...], account: str = "") -> tuple[Any, ...]:
    return tuple(
        shown_to(audience, fields=fields, account=account) for audience in _OUTSIDERS
    )


_LINE = (
    "line_number",
    "description",
    "quantity",
    "unit_amount",
    "tax_amount",
    "total_amount",
    "currency",
)

existing(
    models.DocumentLine,
    kind(
        "billing_invoice_line",
        "Invoice line",
        read="billing.invoice_line.read",
        change="billing.invoice.issue",
        lifecycle=none("Billing's own commands write it."),
        ends=kept("An invoice is corrected by a credit note."),
        sees=THROUGH_PARENT,
        parent="document_id",
        title="description",
        fixed="Part of its invoice; a credit note takes it back.",
        no_import="Billing writes it.",
        shown=_seen(_LINE),
    ),
    document_id=link("billing_invoice", "Invoice", uses=_SHOWN | Use.FILTER),
    line_number=whole("Line", uses=_SHOWN),
    description=text("Item", uses=_SHOWN),
    quantity=quantity("Quantity", uses=_SHOWN),
    unit_amount=amount("Price", currency="currency", uses=_SHOWN),
    tax_amount=amount("Tax", currency="currency", uses=_SHOWN),
    total_amount=amount("Amount", currency="currency", uses=_SHOWN),
    currency=currency("Currency", uses=_SHOWN),
)

existing(
    models.ConfirmedSettlement,
    kind(
        "billing_payment",
        "Payment received",
        read="billing.payment.read",
        change="billing.payment.receive",
        lifecycle=none("Billing's money command records it."),
        fixed="Evidence of money received; a return or refund is a new record.",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="occurred_at",
        no_import="Payments are received, not imported.",
        shown=(
            shown_to(
                CUSTOMER,
                # not the reference itself: a part's is an internal number
                fields=("said_reference", "occurred_at", "amount", "currency"),
                account="id",
                owned_by="billing_account_id",
                needs="money",
                area="money",
            ),
            # no payment reference: a name can stand in it
            shown_to(
                RESELLER,
                fields=("occurred_at", "amount", "currency", "whose"),
                account="id",
            ),
        ),
        ends=kept("Money received; a return or refund is a new record."),
    ),
    source_settlement_key=text("Reference", 255, uses=_SHOWN | Use.SEARCH),
    paid_by=text("Paid by another than the customer", 16, uses=_SHOWN),
    paid_by_name=text("Payer", 255, uses=_SHOWN),
    billing_account_id=link(
        "billing_account", "Billing account", uses=_SHOWN | Use.FILTER
    ),
    occurred_at=moment("Received", uses=_SHOWN),
    amount=amount("Amount", currency="currency", uses=_SHOWN),
    currency=currency("Currency", uses=_SHOWN),
)

INVOICE_LINE = resource(models.DocumentLine, changes=False)


def _whose(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The customer whose account each payment is on."""
    payment, account = models.ConfirmedSettlement, models.BillingAccount
    rows = db.execute(
        select(payment.id, account.customer_id, account.holder_name)
        .join(account, account.id == payment.billing_account_id)
        .where(payment.tenant_id == scope.tenant_id, payment.id.in_(ids))
    ).all()
    names = customer_names(db, scope.tenant_id, {c for _, c, _ in rows if c})
    said = {p: names[c][0] if c in names else own for p, c, own in rows}
    return {payment_id: name for payment_id, name in said.items() if name}


def _said_reference(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The reference as the customer reads it. A part another customer paid says
    "Paid for you", names them only where they said yes, and says what of it has
    gone back to them."""
    from dotmac_billing.pay_for_others import _payers

    payment, account = models.ConfirmedSettlement, models.BillingAccount
    rows = db.execute(
        select(
            payment.id,
            payment.source_settlement_key,
            payment.passed_from_settlement_id,
            account.customer_id,
        )
        .join(account, account.id == payment.billing_account_id)
        .where(payment.tenant_id == scope.tenant_id, payment.id.in_(ids))
    ).all()
    sources = {source for _, _, source, _ in rows if source is not None}
    paid_by = dict(
        db.execute(
            select(payment.id, account.customer_id)
            .join(account, account.id == payment.billing_account_id)
            .where(payment.tenant_id == scope.tenant_id, payment.id.in_(sources))
        ).all()
        if sources
        else []
    )
    kept = _payers() if sources else None
    given = passing.given_back(
        db, scope, [one for one, _, source, _ in rows if source is not None]
    )
    said: dict[Any, str] = {}
    for payment_id, reference, source, customer in rows:
        if source is None:
            said[payment_id] = reference
            continue
        said[payment_id] = "Paid for you"
        payer = paid_by.get(source)
        if (
            kept is not None
            and payer is not None
            and kept.named(db, scope.tenant_id, payer, customer)
            and (name := customer_name(db, scope.tenant_id, payer))
        ):
            said[payment_id] = f"Paid for you by {name}"
    for payment_id, gone in given.items():
        said[payment_id] += f", {gone:,.2f} given back"
    return said


PAYMENT = resource(
    models.ConfirmedSettlement,
    changes=False,
    computed=(
        computed("whose", "Customer", _whose),
        computed("said_reference", "Reference the customer reads", _said_reference),
        computed("booked_bank", "Paid into", payment_banks.shown),
    ),
    papers=(
        Paper(
            "receipt_copy",
            LocalizedText("billing.paper.receipt_copy", "Download receipt"),
            "billing.payment.read",
            copy_of("receipt"),
            audiences=(CUSTOMER,),
            staff=False,
        ),
    ),
    actions=(
        TAKE_BACK,
        TAKE_OFF,
        NAME_BANK,
        button("pdf", "receipt.pdf", "Make receipt", confirm="Make the receipt?"),
        button(
            "send",
            "receipt.send",
            "Send receipt",
            confirm="Send the receipt to the customer?",
        ),
    ),
)

__all__ = ["INVOICE_LINE", "PAYMENT"]

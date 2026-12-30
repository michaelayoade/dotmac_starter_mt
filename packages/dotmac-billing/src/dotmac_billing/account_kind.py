"""The billing account's kind. Apart from ``account_pages``, which composes the
modules that link to it: each of them imports this one, so it imports alone."""

from __future__ import annotations

from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    currency,
    day,
    existing,
    kind,
    none,
    reference,
    shown_to,
    text,
)
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_billing import models
from dotmac_billing.portal_payments import ACCOUNT_ACTS

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
existing(
    models.BillingAccount,
    kind(
        "billing_account",
        "Billing account",
        read="billing.account.read",
        change="billing.account.create",
        lifecycle=none("An account has no steps."),
        ends="closed_on",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="external_account_ref",
        acts=ACCOUNT_ACTS,
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "account_name",
                    "number",
                    "currency",
                    # what stands on it: nothing here is a debt of a prepaid one
                    "owed",
                    "on_account",
                    "held",
                    "pay_to",
                    "payment_note",
                ),
                # named one by one: an account given without what was on it
                # before is not among them
                account="id",
                owned_by="customer_id",
                needs="money",
                actions=tuple(a.code for a in ACCOUNT_ACTS),
                follows={
                    a.code: "Customers pay and add money in their portal"
                    for a in ACCOUNT_ACTS
                },
                acting={a.code: "pay" for a in ACCOUNT_ACTS},
                area="money",
                title="account_name",
            ),
        ),
    ),
    forms=True,
    customer_id=reference(
        "Customer",
        why="The customer, where customers is composed; there its key is added.",
        of="customers.customer",
        uses=_SHOWN | Use.FILTER | Use.CREATE,
    ),
    # nobody reads it: the column "account_name" says whose the account is
    external_account_ref=text("Reference", 255, uses=Use.SEARCH | Use.FILE),
    currency=currency("Currency", uses=_SHOWN),
    # not asked when an account is opened until billing can invoice one (A4)
    holder_name=text("Name", 255, uses=_SHOWN | Use.SEARCH),
    holder_address=text("Address", 500, uses=Use.PAGE | Use.FILE),
    closed_on=day("Closed on", uses=_SHOWN | Use.FILTER, ends=True),
    closed_reason=text("Why closed", 500, uses=Use.PAGE),
)

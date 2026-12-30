"""What of billing is still open: the module is not taken out of an app while a row
here matches (`ModuleManifest.still_open`). A condition that counts too much is
safe; one that misses money is not."""

# ruff: noqa: S608 -- conditions built from this module's own declared names
from __future__ import annotations

from typing import Final

from dotmac_kernel.modules import OpenWork

from dotmac_billing.open_amount import open_amount

_S: Final = "mod_billing"


def _unpaid(plane: str) -> OpenWork:
    """Invoices with something open, as every list and check works it out."""
    d = f"{plane}documents"
    return OpenWork(
        d,
        f"document_kind = 'invoice' AND {open_amount(prefix=plane, row=d)} > 0",
        "invoices not paid; ended by payment, credit note, write-off or void",
    )


def _unused_goodwill(plane: str) -> OpenWork:
    g, p = f"{plane}non_cash_credit_grants", f"{_S}.{plane}"
    return OpenWork(
        g,
        f"(SELECT coalesce(sum(e.availability_delta), 0) "
        f"FROM {p}non_cash_credit_effects e WHERE e.grant_id = {g}.id) > 0",
        "goodwill not used yet; ended by using it or taking it back",
    )


#: A condition on ``mod_billing.documents``: the invoice has something left.
UNPAID_INVOICE: Final = _unpaid("").where


def _held(plane: str) -> OpenWork:
    a, p = f"{plane}billing_accounts", f"{_S}.{plane}"
    return OpenWork(
        a,
        f"EXISTS (SELECT 1 FROM {p}posting_effects e "
        f"WHERE e.billing_account_id = {a}.id "
        "AND e.lane IN ('available_credit', 'prepaid_funding') "
        "GROUP BY e.currency, e.lane HAVING sum(e.amount_delta) <> 0)",
        "customers' money held; ended by using it or paying it back",
    )


def not_invoiced(row: str, plane: str = "") -> str:
    """A charge (``row``) on no invoice and replaced by no other: said once, for
    this check and for closing an account."""
    p = f"{_S}.{plane}"
    return (
        f"{row}.total_amount <> 0 "
        f"AND NOT EXISTS (SELECT 1 FROM {p}document_lines l "
        f"WHERE l.obligation_id = {row}.id) "
        f"AND NOT EXISTS (SELECT 1 FROM {p}rated_obligations s "
        f"WHERE s.supersedes_obligation_id = {row}.id)"
    )


def still_asked(row: str) -> str:
    """A pay-back (``row``) asked, neither cancelled nor paid; said once, as
    ``not_invoiced``."""
    reversed_ = f"SELECT 1 FROM {_S}.posting_groups r WHERE r.reverses_group_id = "
    return (
        f"{row}.what = 'asked' "
        f"AND NOT EXISTS ({reversed_}{row}.posting_group_id) "
        f"AND NOT EXISTS (SELECT 1 FROM {_S}.pay_back_postings x "
        f"WHERE x.tenant_id = {row}.tenant_id "
        f"AND x.asked_group_id = {row}.posting_group_id "
        f"AND x.what = 'paid' AND NOT EXISTS ({reversed_}x.posting_group_id))"
    )


def _unbilled(plane: str) -> OpenWork:
    r = f"{plane}rated_obligations"
    return OpenWork(r, not_invoiced(r, plane), "charges not invoiced yet")


def _unsettled_difference(plane: str) -> OpenWork:
    v, p = f"{plane}opening_variances", f"{_S}.{plane}"
    return OpenWork(
        v,
        f"NOT EXISTS (SELECT 1 FROM {p}opening_variance_events e "
        f"WHERE e.variance_id = {v}.id "
        "AND e.kind IN ('resolved', 'voided_by_import_reversal'))",
        "differences of the opening not settled",
    )


#: Kept for the books and neither marked booked here nor sent; a booking the
#: ledger refused counts too.
_NOT_SENT: Final = OpenWork(
    "posting_consequences",
    "disposition = 'post' "
    # neither marked booked in this app's books nor sent
    "AND NOT EXISTS (SELECT 1 FROM public.booking_orders_sent s "
    "WHERE s.tenant_id = posting_consequences.tenant_id AND s.owner = 'billing' "
    "AND ((s.part = 'here' AND s.order_id = posting_consequences.posting_group_id) "
    "OR (s.part = 'book' AND s.order_id = posting_consequences.id)))",
    "bookings not sent to the books yet; ended by the daily total",
)

STILL_OPEN: Final = (
    *(
        rule(plane)
        for plane in ("", "platform_")
        for rule in (_unpaid, _held, _unused_goodwill)
    ),
    _unbilled(""),
    _unbilled("platform_"),
    _unsettled_difference(""),
    _unsettled_difference("platform_"),
    _NOT_SENT,
    OpenWork("credit_waits", "ended_at IS NULL", "credit notes waiting for tax"),
    OpenWork("funding_holds", "ended_at IS NULL", "money held for a named thing"),
    OpenWork("goodwill_holds", "ended_at IS NULL", "goodwill kept for a named thing"),
    OpenWork("invoice_drafts", "status = 'draft'", "drafts to issue or discard"),
    OpenWork(
        "pay_back_postings",
        still_asked("pay_back_postings"),
        "money asked to be paid back; ended by paying or cancelling it",
    ),
)

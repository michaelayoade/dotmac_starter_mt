"""A ticket offers and takes only its own customer's services and invoices."""

from __future__ import annotations

from dotmac_billing.invoice_page import INVOICE
from dotmac_kernel.doctype import field_of
from dotmac_ticketing.models import TenantTicket


def test_service_and_invoice_share_the_tickets_customer() -> None:
    columns = TenantTicket.__table__.c
    for name in ("service_id", "invoice_id"):
        assert field_of(columns[name]).shares == "customer_id"
    for name in ("device_id", "visit_id"):
        assert not field_of(columns[name]).shares


def test_invoices_can_be_asked_for_by_customer() -> None:
    assert "customer_id" in {f.name for f in INVOICE.data.reader.filters}

"""What a ticket may name, and what a customer is shown of its conversation."""

from __future__ import annotations

from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from dotmac_ticketing.models import TenantTicketComment
from dotmac_ticketing.screens.definitions import ABOUT, WORKING
from dotmac_ticketing.screens.files import TICKET_REPLY_FILES


def test_a_ticket_names_each_optional_record() -> None:
    assert set(ABOUT) == {"service_id", "device_id", "invoice_id", "visit_id"}
    assert set(ABOUT) <= set(WORKING)


def test_a_customer_sees_answers_and_never_internal_notes() -> None:
    shown = {s.audience: s for s in TenantTicketComment.__kind__.shown}
    assert set(shown) == {CUSTOMER}  # a reseller reads the summary only, as in Sub
    assert RESELLER not in shown
    assert shown[CUSTOMER].fields == ("body", "created_at")
    assert shown[CUSTOMER].only == (("is_internal", (False,)),)


def test_a_customers_files_are_pictures_or_pdf_up_to_five_megabytes() -> None:
    assert TICKET_REPLY_FILES.use.max_bytes == 5 * 1024 * 1024
    assert ".pdf" in TICKET_REPLY_FILES.use.extensions

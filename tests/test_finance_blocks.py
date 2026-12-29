"""The finance blocks of billing and payables: each names a list with its own
right. Made-up nothing: declarations only. Written, not run (no tests until
phase 13); what a block draws needs PostgreSQL and is named as not covered.
"""

import pytest
from dotmac_billing.dashboard import BILLING
from dotmac_payables.dashboard import PAYABLES


@pytest.mark.parametrize("page", [BILLING, PAYABLES], ids=lambda p: p.code)
def test_every_block_is_of_its_own_modules_list(page):
    module = page.code.split(".")[0]
    assert all(part.list_code.startswith(f"{module}.") for part in page.parts)
    assert page.read.endswith(".read")


def test_no_money_is_added_up_from_raw_invoices_or_payments():
    assert not any(getattr(part, "total", "") for part in BILLING.parts)


def test_zero_days_points_nothing_out(monkeypatch):
    from types import SimpleNamespace

    from dotmac_billing import invoice_draft_issue

    monkeypatch.setattr(invoice_draft_issue, "resolve", lambda *a, **k: 0)
    ctx = SimpleNamespace(db=None, tenant_id=None)
    assert invoice_draft_issue._same_lines_on(ctx, None) is None

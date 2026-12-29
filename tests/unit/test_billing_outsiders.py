"""A customer and a reseller read their own issued invoices, and nothing else."""

from __future__ import annotations

from dotmac_billing import account_pages, models  # noqa: F401
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER, RESELLER


def test_outsiders_read_issued_invoices_of_their_accounts_only() -> None:
    for model in (
        models.BillingDocument,
        models.DocumentLine,
        models.ConfirmedSettlement,
    ):
        shown = {said.audience: said for said in model.__kind__.shown}
        assert set(shown) == {CUSTOMER, RESELLER} and INSTALLER not in shown
        assert not any(
            said.actions or said.changes or said.creates for said in shown.values()
        )
    for said in models.BillingDocument.__kind__.shown:
        assert dict(said.only)["lifecycle"] == ("issued",)
        # named one by one: from the day the customer came to their reseller,
        # or was given the account
        assert said.account == "id"
    seen = {s.audience: s.fields for s in models.ConfirmedSettlement.__kind__.shown}
    assert "source_settlement_key" not in seen[RESELLER]

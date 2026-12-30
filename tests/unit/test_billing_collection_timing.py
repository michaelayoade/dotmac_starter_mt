"""D-2445: who pays ahead comes from the contract type, never from when a
postpaid customer is invoiced. Made-up data. Written, never run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import invoice_draft_issue, models
from dotmac_billing.account_terms import (
    AccountTermsV1,
    ContractType,
    EffectiveTermV1,
    PostpaidBillingTiming,
    collection_timing_of,
)
from dotmac_billing.by_hand import InvoiceDetails
from dotmac_billing.contracts import checked_collection_timing
from dotmac_billing.documents import untaxed
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.invoice_draft import (
    InvoiceDraft,
    InvoiceDraftLine,
    LineFor,
    money_of,
    tax_partner,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy.orm import Session

NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)
WHO_PAYS_AHEAD = [
    ("prepaid", "period_start", "advance"),
    ("prepaid", "period_end", "advance"),
    ("postpaid", "period_start", "arrears"),
    ("postpaid", "period_end", "arrears"),
]


def _terms(contract: ContractType, invoiced: PostpaidBillingTiming) -> AccountTermsV1:
    version = uuid4()
    return AccountTermsV1(
        billing_account_id=uuid4(),
        at=NOW,
        contract_type=EffectiveTermV1(contract, "customer", version),
        period=EffectiveTermV1("monthly", "customer", version),
        postpaid_billing_timing=EffectiveTermV1(invoiced, "customer", version),
        postpaid_grace=EffectiveTermV1(timedelta(days=3), "customer", version),
    )


@pytest.mark.parametrize(("contract", "invoiced", "said"), WHO_PAYS_AHEAD)
def test_only_the_contract_type_says_who_pays_ahead(contract, invoiced, said) -> None:
    assert collection_timing_of(_terms(contract, invoiced)) == said


@pytest.mark.parametrize("word", ["period_start", "period_end", "", "Advance"])
def test_another_stored_word_is_refused_in_words(word) -> None:
    with pytest.raises(BillingRuleViolation, match="paid ahead") as refused:
        checked_collection_timing(word)
    assert refused.value.code == "billing.collection_timing_unknown"


@pytest.mark.parametrize("word", ["advance", "arrears"])
def test_a_stored_word_is_kept(word) -> None:
    assert checked_collection_timing(word) == word


@pytest.mark.parametrize(("contract", "invoiced", "said"), WHO_PAYS_AHEAD)
def test_a_typed_line_says_it_too(monkeypatch, contract, invoiced, said) -> None:
    """The draft road, for a company without a tax module."""
    monkeypatch.setattr(
        invoice_draft_issue,
        "tax_partner",
        stand_in(tax_partner, lambda: None),
    )
    monkeypatch.setattr(
        invoice_draft_issue,
        "untaxed",
        stand_in(untaxed, lambda _db, _tenant: None),
    )
    account = models.BillingAccount(id=uuid4(), currency="NGN", minor_units=2)
    amount = money_of(Decimal("100000.00"), account)
    none = money_of(Decimal("0.00"), account)
    line = InvoiceDraftLine(
        id=uuid4(),
        quantity=Decimal(1),
        price=Decimal("100000.00"),
        discount=None,
        price_includes_tax=False,
        tax_category="exempt",
        what_for=LineFor.ASSET_SALE,
        description="Work done",
        period_from=None,
    )
    ready = invoice_draft_issue._Ready(
        draft=InvoiceDraft(id=uuid4()),
        account=account,
        lines=(line,),
        figures=((amount, none, amount),),
        issued=NOW,
        day=NOW.date(),
        terms=_terms(contract, invoiced),
        details=InvoiceDetails({}, {}, {}, "INV", "Africa/Lagos"),
        covered=False,
    )
    ctx = ListContext(Session(), uuid4(), None, "", NOW, audience=STAFF)
    made = invoice_draft_issue._charged(ctx, ready, line, (amount, none, amount))
    assert made.obligation.collection_timing == said

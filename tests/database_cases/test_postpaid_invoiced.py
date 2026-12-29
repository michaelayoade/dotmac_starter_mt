"""D-2445: a postpaid customer is invoiced, whether the terms say at the start or
the end of the period, by a typed draft and by a charge; paid in part, taken
back, credited; and Collections sees it overdue. Written, never run.

By hand: 100,000 and 7.5% VAT is 107,500; 40,000 paid leaves 67,500; taken back,
107,500 again; a credit of 10,000 (697.67 of it VAT) leaves 97,500.
Modules: billing, tax, money_flows, subscriptions, collections, customers.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing import get_document_exposure
from dotmac_billing.contracts import ReceivableExposureV1
from dotmac_collections import PositionReadOk, billing_portal_link
from dotmac_collections.billing_link import BillingReceivablesReader
from dotmac_kernel.cache import TenantScope
from dotmac_subscriptions.money import charge_state

from tests.database_cases.shared import needs
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.reference_road import (
    HEAD,
    credit,
    credit_note,
    draft,
    invoice_of,
    issue,
    outstanding,
    receive,
    reverse,
)

TIMINGS = ("period_start", "period_end")


@pytest.fixture(autouse=True)
def composed() -> None:
    needs(
        "billing",
        "tax",
        "money_flows",
        "accounting",
        "customers",
        "subscriptions",
        "collections",
    )


def _by_draft(cast: Cast, held: Held, key: str, contract: str = "postpaid") -> str:
    invoiced(cast, held, key, contract, charged=False)
    draft(cast, held, key)
    return issue(cast, held, key)


def _by_charge(cast: Cast, held: Held, key: str, contract: str = "postpaid") -> str:
    held.ids["price"] = "100000.00"
    invoiced(cast, held, key, contract, service=True)
    (asked,) = held.sent[f"charged:{key}:_charge"]
    with cast.staff("setup", frozenset()) as ctx:
        answer = charge_state(ctx.db, ctx.tenant_id, asked)
        assert answer is not None and answer.invoice_id is not None
        return str(answer.invoice_id)


def _exposure(cast: Cast, invoice: str) -> ReceivableExposureV1:
    with cast.staff("setup", frozenset()) as ctx:
        found = get_document_exposure(
            ctx.db, scope=TenantScope(ctx.tenant_id), document_id=UUID(invoice)
        )
    assert isinstance(found, ReceivableExposureV1)
    return found


@pytest.mark.parametrize("invoiced_at", TIMINGS)
@pytest.mark.parametrize("road", [_by_draft, _by_charge], ids=["draft", "charge"])
def test_it_is_invoiced_paid_taken_back_and_credited(
    cast: Cast, road, invoiced_at: str
) -> None:
    held = Held()
    key = f"case:{held.run}"
    held.ids["invoiced_at"] = invoiced_at
    invoice = road(cast, held, key)
    number, total, vat = invoice_of(cast, invoice)
    assert (total, vat) == (Decimal("107500.00"), Decimal("7500.00"))

    def owed(amount: str) -> None:
        assert outstanding(cast, invoice) == Decimal(amount)
        assert _exposure(cast, invoice).collection_timing == "arrears"

    owed("107500.00")
    payment = receive(cast, held, f"{key}:pay", number, f"BANK-{held.run}")
    owed("67500.00")
    reverse(cast, f"{key}:back", payment)
    owed("107500.00")
    credit(cast, HEAD, f"{key}:credit", invoice)
    assert credit_note(cast, invoice) == (Decimal("10000.00"), Decimal("697.67"))
    owed("97500.00")


def test_a_prepaid_customer_still_pays_ahead(cast: Cast) -> None:
    held = Held()
    invoiced(cast, held, f"case:{held.run}")
    (asked,) = held.sent[f"charged:case:{held.run}:_charge"]
    with cast.staff("setup", frozenset()) as ctx:
        answer = charge_state(ctx.db, ctx.tenant_id, asked)
        assert answer is not None and answer.invoice_id is not None
        invoice = str(answer.invoice_id)
    assert _exposure(cast, invoice).collection_timing == "advance"
    assert outstanding(cast, invoice) == 0


@pytest.mark.parametrize("invoiced_at", TIMINGS)
def test_collections_sees_it_overdue(cast: Cast, invoiced_at: str) -> None:
    held = Held()
    key = f"case:{held.run}"
    held.ids["invoiced_at"] = invoiced_at
    invoice = _by_draft(cast, held, key)
    with cast.staff("setup", frozenset()) as ctx:
        read = BillingReceivablesReader(ctx.db).read(
            scope=TenantScope(ctx.tenant_id),
            source_owner="dotmac-billing",
            exposure_ref=f"document:{invoice}",
            as_of=ctx.now,
        )
        assert isinstance(read, PositionReadOk), read
        seen = read.position
        assert seen.collection_timing == "arrears" and seen.due_at is not None
        before, after = seen.due_at, seen.due_at + timedelta(days=1)
        assert seen.automated_collection_blocker(as_of=before - timedelta(days=1)) == (
            "receivable_not_due"
        )
        assert seen.automated_collection_blocker(as_of=after) is None
        # and the customer may ask to pay it in parts
        overdue = billing_portal_link._overdue(
            ctx.db,
            ctx.tenant_id,
            UUID(held.ids["account_of_customer"]),
            after,
        )
        assert overdue is not None
        assert overdue.total == Decimal("107500.00")

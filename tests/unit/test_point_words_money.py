"""The money points say each call their owner makes."""

from __future__ import annotations

import inspect

import pytest
from dotmac_kernel.contributions import Partner

from app.example.assembly import assembly

CALLS = {
    "billing.final_bill": "hold lines bill still_waiting",
    "billing.service_in_use_from": "in_use_from began",
    "payables.assets": "is_asset_line make made rate_of why_not gone withdraw correct",
    "assets.vehicle_costs": "totals",
    "collections.people": "parties",
    "money_flows.charge_previews": "would_ask",
    "procurement.receipt_booking": (
        "orders billed suppliers_of accounts_of price_left account causes entries "
        "same_type exchange_account"
    ),
    "tax.bank": "options account noted standing held out back",
    "tax.held_purchase_tax": "held",
    "accounting.month_open_items": "open_in",
    "banking.payment_sources": "waiting read paid paid_together",
    "collections.never_by_itself": "never_by_itself",
    "collections.under_way": "under_way",
    "fx_policy.rate_feed": "target",
    "billing.customer_details": "details",
    "billing.document_numbers": "has allocate",
    "billing.payment_accounts": "details offered",
    "billing.seller": "details",
    "payments.payer_names": "names invoices",
    "payments.purposes": "check settle",
    "payments.reference_subjects": "owed accounts wanted paid",
    "procurement.assets": "make made serials why_not withdraw",
    "accounting.held_accounts": "target",
    "banking.ledger_account_refusals": "target",
    "banking.outside": "connected connections tie check_of ask",
    "banking.file_maker": "choices take make",
    "tax.references": "make waiting service_types due work book",
    "tax.open_references": "waiting",
    "tax.treatment_ending": "tell",
    "tax.withheld": "withheld",
    "billing.line_tax": "quote determine",
    "billing.sale_tax": "take again",
    "billing.approvals": "submit approve end cleared",
    "billing.tax": "of determine country",
    "money_flows.next_periods": "account owed held not_held let_go used still_held",
    "money_flows.charge_sources": (
        "read begun really_began may_stop stop_ends_billing answered in_use_from "
        "elsewhere_days"
    ),
    "collections.debts": "accounts of_account invoice",
    "collections.arrangements": "offered late_days agree end release",
    "assets.sale_invoice": (
        "draft currency has_draft open_draft figures numbered rights accounts "
        "accounts_named accounts_find accounts_more"
    ),
}

#: A method of a shared object that another point's owner calls, not this one.
ELSEWHERE = {
    "payables.assets": {"serials"},
    "tax.bank": {"came_in"},
    "procurement.assets": {"is_asset_line", "rate_of", "gone", "correct"},
    "tax.open_references": {"make", "service_types", "due", "work", "book"},
}


def _points() -> dict:
    return {p.name: p for m in assembly.modules for p in m.extension_points}


@pytest.mark.parametrize("name", sorted(CALLS))
def test_the_point_says_its_calls(name: str) -> None:
    asks = _points()[name].asks
    assert asks is not None
    assert sorted(a.attr for a in asks) == sorted(CALLS[name].split())


@pytest.mark.parametrize("name", sorted(CALLS))
def test_no_giver_has_a_method_nobody_named(name: str) -> None:
    named = set(CALLS[name].split()) | ELSEWHERE.get(name, set())
    for manifest in assembly.modules:
        for given in manifest.contributions:
            if given.point != name or not isinstance(given.entry, Partner):
                continue
            target = given.entry.target
            if inspect.isroutine(target):
                assert named == {"target"}
                continue
            methods = {
                attr
                for attr, value in inspect.getmembers(type(target), inspect.isroutine)
                if not attr.startswith("_")
            }
            assert methods <= named, (given.entry.code, methods - named)

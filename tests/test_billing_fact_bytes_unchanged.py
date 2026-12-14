"""GAP-7 B1: fact V1-V7 bytes stay unchanged (design section 9, row B1).

The projection adds a consequence BESIDE each fact; it never edits a fact. Pins:
the exact field tuple of every typed fact (a field added, removed or reordered
would change its bytes) and the canonical digest of a fixed V1 fact. Both were
computed from ``origin/main`` (8ccd4d67) and from this tree and are identical.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing import contracts, service
from dotmac_billing.contracts import (
    AccountingAllocationEffectV1,
    AccountingEffectV1,
    AccountingFactV1,
    AppliedTaxSnapshotV1,
)
from dotmac_billing.manifest import module
from dotmac_billing.opening_cash_contracts import AccountingFactV4
from dotmac_billing.opening_late_items import AccountingFactV7
from dotmac_billing.opening_receivable_contracts import AccountingFactV5
from dotmac_billing.opening_variance_contracts import AccountingFactV6
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.money import Currency, Money

V1_DIGEST = "263ba66cbb15f35acfc383a6373b3e61c5f0ce03ec826c214e0ee51ffbc57a9b"
FIELDS = {
    "V1": [
        "scope",
        "source_system",
        "fact_id",
        "fact_version",
        "billing_account_id",
        "posting_group_id",
        "source_ref",
        "source_authority",
        "effect_kind",
        "occurred_at",
        "committed_at",
        "effects",
        "allocations",
        "reverses_fact_id",
        "tax_snapshots",
        "fx_snapshot",
    ],
    "V2": [
        "scope",
        "source_system",
        "fact_id",
        "fact_version",
        "billing_account_id",
        "posting_group_id",
        "source_ref",
        "source_authority",
        "effect_kind",
        "occurred_at",
        "committed_at",
        "effects",
        "withholding_discharges",
        "reverses_fact_id",
    ],
    "V3": [
        "scope",
        "source_system",
        "fact_id",
        "fact_version",
        "billing_account_id",
        "posting_group_id",
        "source_ref",
        "source_authority",
        "effect_kind",
        "occurred_at",
        "committed_at",
        "effects",
        "non_cash_credit_effects",
        "non_cash_credit_grant",
    ],
    "V4": [
        "scope",
        "source_system",
        "fact_id",
        "fact_version",
        "billing_account_id",
        "posting_group_id",
        "source_ref",
        "source_authority",
        "effect_kind",
        "occurred_at",
        "committed_at",
        "effects",
        "settlement_allocations",
        "opening_cash_effects",
        "cash_source_order",
        "import_receipt",
        "corrects_posting_group_id",
    ],
    "V5": [
        "scope",
        "source_system",
        "fact_id",
        "fact_version",
        "billing_account_id",
        "posting_group_id",
        "source_ref",
        "source_authority",
        "effect_kind",
        "occurred_at",
        "committed_at",
        "effects",
        "import_receipt",
        "receivable_bases",
        "opening_cash_effects",
        "corrects_posting_group_id",
    ],
    "V6": [
        "scope",
        "source_system",
        "fact_id",
        "fact_version",
        "billing_account_id",
        "posting_group_id",
        "source_ref",
        "source_authority",
        "effect_kind",
        "occurred_at",
        "committed_at",
        "variance",
        "resolution",
        "reverses_fact_id",
    ],
    "V7": [
        "scope",
        "source_system",
        "fact_id",
        "fact_version",
        "billing_account_id",
        "posting_group_id",
        "source_ref",
        "source_authority",
        "effect_kind",
        "occurred_at",
        "committed_at",
        "effects",
        "item",
        "reverses_fact_id",
    ],
}
CLASSES = {
    "V1": AccountingFactV1,
    "V2": contracts.AccountingFactV2,
    "V3": contracts.AccountingFactV3,
    "V4": AccountingFactV4,
    "V5": AccountingFactV5,
    "V6": AccountingFactV6,
    "V7": AccountingFactV7,
}


def _uuid(n: int) -> UUID:
    return UUID(int=n)


@pytest.mark.parametrize("name", sorted(CLASSES))
def test_typed_fact_field_tuple_is_unchanged(name):
    assert tuple(f.name for f in dataclasses.fields(CLASSES[name])) == tuple(
        FIELDS[name]
    )


def test_a_fixed_v1_fact_still_hashes_to_its_main_digest():
    ngn = Currency("NGN", 2)

    def money(value: str) -> Money:
        return Money.of(value, ngn)

    at = datetime(2026, 12, 1, 10, tzinfo=UTC)
    fact = AccountingFactV1(
        TenantScope(_uuid(1)),
        "dotmac-billing",
        _uuid(2),
        1,
        _uuid(3),
        _uuid(4),
        "document:x:issue",
        "internal",
        "invoice_issued",
        at,
        at,
        (AccountingEffectV1("receivable", money("107.50")),),
        (
            AccountingAllocationEffectV1(
                _uuid(5), _uuid(6), "allocation", money("1.00"), None
            ),
        ),
        None,
        (
            AppliedTaxSnapshotV1(
                "standard",
                "zone",
                "p",
                "1",
                Decimal("0.075"),
                money("100.00"),
                money("7.50"),
            ),
        ),
        None,
    )
    assert fingerprint_of(service._jsonable(fact)) == V1_DIGEST


def test_the_existing_fact_outbox_types_are_all_still_declared():
    declared = set(module.outbox_event_types)
    for version in range(1, 8):
        assert f"billing.accounting.fact.v{version}" in declared
    assert "billing.posting.consequence.v1" in declared
    assert module.version == "0.1.0a17+dev"

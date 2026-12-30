"""D-2186 and late terms: a second opening keeps the first terms; default terms
asked twice from now are one version. Written, never run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from dotmac_billing import account_terms
from dotmac_billing.errors import BillingConflict
from dotmac_kernel.cache import TenantScope

from tests.database_cases.shared import needs
from tests.scenarios.people import Cast


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("billing")


def test_the_same_default_terms_from_now_are_one_version(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        value = account_terms.RecordDefaultTermsV1(
            scope=TenantScope(ctx.tenant_id),
            effective_from=datetime.now(UTC),
            contract_type="postpaid",
            period="monthly",
            postpaid_billing_timing="period_end",
            postpaid_grace=timedelta(days=3),
            actor_ref=str(ctx.actor_id),
            reason="made up",
            from_now=True,
        )
        first = account_terms.record_default_terms(ctx.db, command=value)
        assert first.effective_from > first.recorded_at
        with pytest.raises(BillingConflict):
            account_terms.record_default_terms(ctx.db, command=value)

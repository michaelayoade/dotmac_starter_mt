"""What the jobs that ask charges may do: the commands they call and no more
(D-552). The static check can't see a right too many."""

from __future__ import annotations

import pytest
from dotmac_service_changes.charged import module_with_fee as service_changes
from dotmac_subscriptions.manifest import module as subscriptions
from dotmac_usage_rating.manifest import module as usage_rating

ASKING = {
    "billing.invoice.issue",
    "billing.payment.spread",
    "billing.funding.hold",
    "billing.funding.use",
    "billing.funding.release",
    "billing.tax.record",
}


@pytest.mark.parametrize(
    ("module", "code", "rights"),
    [
        (usage_rating, "rate_usage", ASKING),
        (usage_rating, "settle_orders", ASKING | {"billing.invoice.credit"}),
        (service_changes, "carry_changes", ASKING),
        (subscriptions, "settle_upgrades", ASKING),
        (
            subscriptions,
            "charge_one_account",
            ASKING | {"subscriptions.subscription.activate"},
        ),
    ],
)
def test_a_job_has_the_rights_of_what_it_calls(module, code, rights) -> None:
    held = next(job for job in (*module.jobs, *module.tasks) if job.code == code)
    assert set(held.permissions) == rights

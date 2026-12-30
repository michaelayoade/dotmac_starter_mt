"""A job that moves money keeps its time until it names hours."""

from __future__ import annotations

import pytest
from dotmac_money_flows.manifest import module as money_flows
from dotmac_service_changes.manifest import module as service_changes
from dotmac_subscriptions.manifest import module as subscriptions


@pytest.mark.parametrize(
    ("manifest", "code"),
    [
        (money_flows, "waiting_charges"),
        (service_changes, "carry_changes"),
        (subscriptions, "charge_run"),
        (subscriptions, "credit_unused_days"),
        (subscriptions, "end_pauses"),
    ],
)
def test_the_time_is_fixed(manifest: object, code: str) -> None:
    job = next(j for j in manifest.jobs if j.code == code)  # type: ignore[attr-defined]
    assert not job.pausable or job.change_hours is not None

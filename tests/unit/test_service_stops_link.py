"""The stops link in the example application itself, with nothing supplied."""

from __future__ import annotations

import pytest
from dotmac_durable_timers.jobs import check_schedule
from dotmac_kernel.jobs import JobSpecError
from dotmac_kernel.modules import ModuleRegistry
from dotmac_money_flows.events import SERVICE_PAID, SERVICE_UNPAID, STOP_PLANNED
from dotmac_money_flows.service_stops_link import module, on_paid, on_unpaid

from app.example.modules import MODULES


def test_the_application_finds_the_link_by_its_two_modules() -> None:
    registry = ModuleRegistry(MODULES)
    found = registry.get("money_flows_service_stops")
    assert set(found.joins) == {"money_flows", "services"}
    by_signal = {f.on: (f.call, f.even_off) for f in found.followers}
    assert by_signal == {
        SERVICE_UNPAID: (on_unpaid, False),
        SERVICE_PAID: (on_paid, True),
    }
    assert registry.contributions.followers()[STOP_PLANNED]


def test_the_run_that_stops_can_not_be_put_a_day_apart() -> None:
    """A notice unseen for more than a day starts anew (D-2028)."""
    [spec] = module.jobs
    check_schedule(spec, interval_seconds=43_200, cron=None)
    with pytest.raises(JobSpecError):
        check_schedule(spec, interval_seconds=86_400, cron=None)

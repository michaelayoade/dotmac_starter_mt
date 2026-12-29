"""A job with hours takes a new time only within them."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_durable_timers import jobs
from dotmac_durable_timers.jobs import check_schedule
from dotmac_kernel.jobs import JobSpec, JobSpecError
from dotmac_kernel.modules import _held_time

JOB = JobSpec(
    code="zz_money",
    handler="zz.jobs:run",
    plane="tenant",
    cron="0 2 * * *",
    change_hours=(1, 5),
)


def test_a_time_within_the_hours_is_taken() -> None:
    check_schedule(JOB, interval_seconds=None, cron="30 4 * * *")


@pytest.mark.parametrize(
    ("interval", "cron"), [(3600, None), (None, "0 9 * * *"), (None, "0 * * * *")]
)
def test_a_time_outside_them_is_refused(interval: int | None, cron: str | None) -> None:
    with pytest.raises(JobSpecError):
        check_schedule(JOB, interval_seconds=interval, cron=cron)


def test_a_money_module_keeps_its_time_until_it_names_hours() -> None:
    plain = JobSpec(
        code="zz_plain", handler="zz.jobs:run", plane="tenant", interval_seconds=60
    )
    holds = SimpleNamespace(money_tables=(SimpleNamespace(kind="money"),))
    free = SimpleNamespace(money_tables=())
    assert not _held_time(holds, plain).pausable  # type: ignore[arg-type]
    assert _held_time(free, plain).pausable  # type: ignore[arg-type]
    assert _held_time(holds, JOB).pausable  # type: ignore[arg-type]


def test_outside_its_hours_is_said_in_words(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "tenant_timezone", lambda *a: ZoneInfo("UTC"))
    tenant = uuid4()
    at_noon = datetime(2030, 1, 1, 12, tzinfo=UTC)
    assert jobs.outside_hours(None, tenant, JOB, at_noon) == "01:00 to 05:00"  # type: ignore[arg-type]
    assert not jobs.outside_hours(None, tenant, JOB, at_noon.replace(hour=2))  # type: ignore[arg-type]

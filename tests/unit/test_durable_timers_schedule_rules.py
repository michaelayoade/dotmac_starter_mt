"""What an administrator may make of a job's schedule."""

from __future__ import annotations

import pytest
from dotmac_durable_timers.jobs import check_schedule
from dotmac_kernel.jobs import JobSpec, JobSpecError


def _spec(**extra: object) -> JobSpec:
    return JobSpec(
        code="j",
        handler="pkg.module:run",
        plane="tenant",
        interval_seconds=3600,
        min_interval_seconds=300,
        max_interval_seconds=7 * 86_400,
        **extra,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "change",
    [
        {"interval_seconds": 300},
        {"interval_seconds": 7 * 86_400},
        {"cron": "*/5 * * * *"},
        {"cron": "0 2 * * 1-5"},
        {"cron": "0 0 * * 0"},
    ],
)
def test_allowed(change: dict) -> None:
    check_schedule(
        _spec(),
        interval_seconds=change.get("interval_seconds"),
        cron=change.get("cron"),
    )


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"interval_seconds": 60, "cron": "* * * * *"},
        {"interval_seconds": 299},
        {"interval_seconds": 7 * 86_400 + 1},
        {"cron": "* * * * *"},
        {"cron": "0,1 * * * *"},
        # Dense on its days, but silent for the rest of the year.
        {"cron": "*/5 * * 1 *"},
        {"cron": "0 0 1 * *"},
        {"cron": "0 0 31 2 *"},
        {"cron": "not a cron"},
    ],
)
def test_refused(change: dict) -> None:
    with pytest.raises(JobSpecError):
        check_schedule(
            _spec(),
            interval_seconds=change.get("interval_seconds"),
            cron=change.get("cron"),
        )

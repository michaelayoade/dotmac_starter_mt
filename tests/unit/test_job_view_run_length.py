"""A job's row carries how long its last run took."""

from __future__ import annotations

from dataclasses import fields

from dotmac_durable_timers.admin import JobView


def test_the_job_row_has_the_run_length() -> None:
    assert "last_seconds" in {f.name for f in fields(JobView)}

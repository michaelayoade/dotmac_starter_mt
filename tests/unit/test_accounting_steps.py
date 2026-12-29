"""Journals and months change status by their commands only."""

from __future__ import annotations

from dotmac_accounting import commands
from dotmac_accounting.manifest import module
from dotmac_accounting.posting_jobs import POSTING_JOBS


def test_every_step_is_a_command_the_manifest_names() -> None:
    wired = [*commands.JOURNAL_ACTIONS.values(), *commands.MONTH_ACTIONS.values()]
    for command in (*wired, commands.MAKE):
        assert command.name in module.commands
        assert command.permission.startswith("accounting.")
    for code in ("approve", "reverse"):
        assert commands.JOURNAL_ACTIONS[code].person_only
    for code in ("close", "reopen", "lock"):
        assert commands.MONTH_ACTIONS[code].person_only


def test_the_month_job_holds_the_opening_right_only() -> None:
    (job,) = (j for j in POSTING_JOBS if j.code == "accounting.open_months")
    assert job.permissions == ("accounting.period.open",)


def test_a_refused_booking_keeps_that_its_month_was_closed() -> None:
    """The column a reopening reads; ac_0007 makes it."""
    from dotmac_accounting.models import RefusedBooking

    assert RefusedBooking.__table__.c.month_closed.nullable is False

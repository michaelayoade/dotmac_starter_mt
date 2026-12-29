"""The job that opens the months whose time has come."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from typing import Any, Final

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ListContext
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy.orm import Session

from dotmac_accounting.service import due_months


class JobOutcomeUnavailable(RuntimeError):
    """The run context's module does not define ``JobOutcome``."""


def _outcome(run_context: Any, detail: str, counters: dict[str, int]) -> Any:
    runner_module = sys.modules.get(type(run_context).__module__)
    outcome = getattr(runner_module, "JobOutcome", None)
    if outcome is None:
        raise JobOutcomeUnavailable(type(run_context).__module__)
    return outcome(detail=detail, counters=counters)


def open_months_job(session: Session, scope: Any, run_context: Any) -> Any:
    # the commands import the manifest, which imports this module
    from dotmac_accounting import month_end
    from dotmac_accounting.commands import open_months

    now = datetime.now(UTC)
    # what the months are asked to check is written down while its module is here
    month_end.remember(session, scope.tenant_id, now)
    job = running_job()
    ctx = ListContext(
        session,
        scope.tenant_id,
        None,
        job or "",
        now,
        audience=STAFF,
    )
    opened = open_months(
        ctx,
        due_months(session, scope, on=company_day(session, scope.tenant_id, now)),
        key_of=lambda month_id: Key("job", f"open:{month_id}"),
    )
    return _outcome(run_context, f"opened {opened}", {"opened": opened})


POSTING_JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="accounting.open_months",
        handler="dotmac_accounting.posting_jobs:open_months_job",
        plane="tenant",
        interval_seconds=3600,
        description="Open the months whose time has come.",
        permissions=("accounting.period.open",),
    ),
    JobSpec(
        code="accounting.book_again",
        handler="dotmac_accounting.book_again:book_again_job",
        plane="tenant",
        interval_seconds=900,
        description="Book what was refused, where it can be booked now.",
        permissions=("accounting.total.book",),
    ),
    JobSpec(
        code="accounting.repeat_journals",
        handler="dotmac_accounting.repeats:repeat_journals_job",
        plane="tenant",
        interval_seconds=86400,
        description="Make the drafts of entries that repeat.",
        permissions=("accounting.journal.change",),
    ),
    JobSpec(
        code="accounting.follow_records",
        handler="dotmac_accounting.dimensions:follow_records_job",
        plane="tenant",
        interval_seconds=3600,
        description="Bring dimension values up to the records they follow.",
        permissions=("accounting.dimension.change",),
    ),
    JobSpec(
        code="accounting.money_checks",
        handler="dotmac_accounting.exceptions:money_checks_job",
        plane="tenant",
        interval_seconds=86400,
        description="Run the money checks.",
        permissions=("accounting.exception.check",),
    ),
)


__all__ = ["POSTING_JOBS", "JobOutcomeUnavailable", "open_months_job"]

"""The definitions of durable timers's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    removed_only,
    text,
)

from dotmac_durable_timers.models import JobState, TaskRun

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(JobState)
existing(
    JobState,
    kind(
        "scheduled_job",
        "Scheduled job",
        read="durable_timers.jobs.read",
        change="durable_timers.jobs.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="job_code",
        ends=kept("Written by the system: what a job did last."),
        made_note=(
            "dotmac_durable_timers.jobs:ensure_state; built through the "
            "plane's alias."
        ),
    ),
    job_code=text("Job code", 120),
)

existing(
    TaskRun,
    kind(
        "task_run",
        "Task run",
        read="durable_timers.jobs.read",
        change="durable_timers.jobs.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="task_code",
        ends=removed_only("past the days runs are kept"),
        made_note=(
            "dotmac_durable_timers.tasks:enqueue_task; built through the "
            "plane's alias, also by queue_job_run."
        ),
    ),
    task_code=text("Task code", 80),
)

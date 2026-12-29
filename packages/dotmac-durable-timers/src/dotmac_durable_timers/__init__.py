"""Durable timer mechanics composed independently into each application."""

from dotmac_durable_timers.health import JobDeadLetter, JobHealthSink, LoggingHealthSink
from dotmac_durable_timers.jobs import (
    OUTCOME_OK,
    JobOutcome,
    JobRunContext,
    get_state,
)
from dotmac_durable_timers.manifest import module
from dotmac_durable_timers.migrations import versions_dir
from dotmac_durable_timers.service import (
    AcceptanceOutcome,
    AcceptanceResult,
    CancelOutcome,
    CancelResult,
    ScheduleResult,
    TimerError,
    TimerIdentity,
    TimerOutput,
    TimerSnapshot,
    TimerTrigger,
    accept_trigger,
    cancel_timer,
    current_timer,
    purge_history,
    schedule_timer,
)
from dotmac_durable_timers.tasks import (
    TaskError,
    TaskRunView,
    cancel_run,
    enqueue_task,
    get_run,
    list_runs,
    list_unknown_outcomes,
    mark_outcome_checked,
    task_event_type,
)

__version__ = "0.1.0a6"

__all__ = [
    "OUTCOME_OK",
    "get_state",
    "AcceptanceOutcome",
    "AcceptanceResult",
    "CancelOutcome",
    "CancelResult",
    "JobDeadLetter",
    "JobHealthSink",
    "JobOutcome",
    "JobRunContext",
    "LoggingHealthSink",
    "ScheduleResult",
    "TaskError",
    "TaskRunView",
    "TimerError",
    "TimerIdentity",
    "TimerOutput",
    "TimerSnapshot",
    "TimerTrigger",
    "__version__",
    "accept_trigger",
    "cancel_run",
    "cancel_timer",
    "current_timer",
    "enqueue_task",
    "get_run",
    "list_runs",
    "list_unknown_outcomes",
    "mark_outcome_checked",
    "module",
    "purge_history",
    "schedule_timer",
    "task_event_type",
    "versions_dir",
]

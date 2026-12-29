"""That the job runner and the relay are alive, from what each must do anyway.

Every few minutes a job runs (only the runner can run it) and queues one event
(only a relay hands it on). The health page reads when each last happened, so no
table and no file shared between containers is needed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
    aware,
)
from dotmac_kernel.cache import Scope
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_durable_timers.jobs import JobOutcome, JobRunContext
from dotmac_durable_timers.models import JobState

#: Not under "durable_timers.": those types are the runner's own claim.
SIGN_EVENT: Final = "process_sign.relay.v1"
_JOB: Final = "process_sign"
EVERY_SECONDS: Final = 300
DOMAIN: Final = SettingDomain("durable_timers")
SILENT_MINUTES: Final = SettingSpec(
    domain=DOMAIN,
    key="silent_minutes",
    value_type=SettingValueType.integer,
    default=15,
    min_value=10,
    max_value=24 * 60,
    label="A background program is silent after (minutes)",
    description="A background program is silent after (minutes)",
)
register_specs([SILENT_MINUTES])

SIGN_JOB: Final = JobSpec(
    code=_JOB,
    handler="dotmac_durable_timers.signs:leave_sign",
    plane="tenant",
    interval_seconds=EVERY_SECONDS,
    switchable=False,
    max_interval_seconds=EVERY_SECONDS,
    description="Show that the job runner and the relay are alive.",
)


def leave_sign(
    session: Session, scope: Scope, run_context: JobRunContext
) -> JobOutcome:
    enqueue_event(
        session,
        tenant_id=run_context.tenant_id,  # type: ignore[arg-type]
        event_type=SIGN_EVENT,
    )
    return JobOutcome()


def seen(event: Any, tenant_db: Session) -> None:
    """Nothing to do: that the relay handed it on is the sign."""


def _line(name: str, at: datetime | None, limit: timedelta) -> HealthLine:
    if at is None:
        return HealthLine(name, "not seen yet", UNKNOWN)
    silent = datetime.now(UTC) - aware(at) > limit
    return HealthLine(
        name, "silent" if silent else "", NOT_WORKING if silent else WORKING, aware(at)
    )


def _programs(context: HealthContext) -> list[HealthLine]:
    limit = timedelta(
        minutes=resolve(context.db, SILENT_MINUTES, tenant_id=context.tenant_id)
    )
    ran = context.db.scalar(
        select(JobState.last_run_at).where(
            JobState.tenant_id == context.tenant_id,
            JobState.module_code == "durable_timers",
            JobState.job_code == _JOB,
        )
    )
    handed = context.db.scalar(
        select(func.max(OutboxEvent.sent_at)).where(
            OutboxEvent.tenant_id == context.tenant_id,
            OutboxEvent.event_type == SIGN_EVENT,
        )
    )
    runner = _line("job runner", ran, limit)
    relay = _line("relay worker", handed, limit)
    if runner.state != WORKING and relay.state == NOT_WORKING:
        # Nothing was queued for it to hand on.
        relay = HealthLine("relay worker", "not known", UNKNOWN, relay.since)
    return [runner, relay]


PROGRAMS: Final = HealthSection(
    "durable_timers.programs",
    LocalizedText("durable_timers.health.programs", "Background programs"),
    _programs,
    order=12,
    alarm="now",
)

__all__ = ["DOMAIN", "PROGRAMS", "SIGN_EVENT", "SIGN_JOB", "leave_sign", "seen"]

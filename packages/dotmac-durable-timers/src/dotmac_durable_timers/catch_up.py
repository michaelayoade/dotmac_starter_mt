"""A module that is back catches up with its own job, made due once."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.session_runtime import resolve_database_runtime
from sqlalchemy import select

from dotmac_durable_timers import admin
from dotmac_durable_timers.jobs import (
    OUTCOME_DEAD_LETTER,
    OUTCOME_FAILED,
    OUTCOME_OK,
    JobCatalogue,
    JobEntry,
)
from dotmac_durable_timers.models import PLATFORM, JobState, PlatformJobState
from dotmac_durable_timers.organisations import TENANT_IDS_PROVIDER_KEY, Organisations

_REASON = "the module is back"


def _entry(app: Any, module_code: str, job_code: str) -> JobEntry:
    spec = app.state.assembly_spec
    catalogue = JobCatalogue.from_registry(
        app.state.module_registry,
        set(spec.disabled_modules),
        module_planes=spec.module_planes,
    )
    entry = catalogue.get(module_code, job_code)
    if entry is None:
        raise LookupError("no such job here")
    return entry


@contextmanager
def _session(tenant_id: Any) -> Iterator[Any]:
    runtime = resolve_database_runtime()
    if tenant_id == PLATFORM:
        with runtime.platform_session() as db:
            yield db
            db.commit()
    else:
        with runtime.tenant_session(tenant_id) as db:
            yield db


def _organisations(app: Any, entry: JobEntry) -> list[Any]:
    """Those work is done for, as the runner picks them."""
    if entry.spec.plane == ModulePlane.PLATFORM:
        return [PLATFORM]
    supplier = app.state.assembly_spec.providers.get(TENANT_IDS_PROVIDER_KEY)
    return Organisations(resolve_database_runtime(), supplier).active()


def start(app: Any, module_code: str, job_code: str) -> dict[str, int]:
    """Due now for every organisation: by organisation, the run that was armed.
    One that has it paused raises."""
    entry = _entry(app, module_code, job_code)
    now = datetime.now(UTC)
    started = {}
    for tenant_id in _organisations(app, entry):
        with _session(tenant_id) as db:
            armed = admin.run_now(
                db, tenant_id=tenant_id, entry=entry, now=now, reason=_REASON
            )
            started[str(tenant_id)] = armed.generation
    return started


def state(app: Any, module_code: str, job_code: str, started: Mapping[str, int]) -> str:
    """How that run, or a later one, ended for the organisations it was started
    for and that are still active."""
    entry = _entry(app, module_code, job_code)
    states = PlatformJobState if entry.spec.plane == ModulePlane.PLATFORM else JobState
    found = "finished"
    for tenant_id in _organisations(app, entry):
        generation = started.get(str(tenant_id))
        if generation is None:  # made after the job was started
            continue
        with _session(tenant_id) as db:
            where = [states.module_code == module_code, states.job_code == job_code]
            if states is JobState:
                where.append(JobState.tenant_id == tenant_id)
            row = db.scalar(select(states).where(*where))
            if row is None or (row.last_generation or 0) < generation:
                found = "running"
            elif row.last_outcome in (OUTCOME_FAILED, OUTCOME_DEAD_LETTER):
                return "failed"
            elif row.last_outcome != OUTCOME_OK:
                found = "running"
    return found

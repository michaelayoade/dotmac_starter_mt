"""Run one harmless job here and undo it: the background check of a deploy.

    python -m app.frame.jobs app.erp --one-job

It loads what the job runner loads, finds the organisations as the runner does,
and calls the "process sign" job of the first one through the runner's own call.
What the job wrote is rolled back, so nothing is queued and no run is recorded.
An installation without an organisation has no job to run: its jobs are loaded and
its organisations read. It claims nothing, needs no app key and no dispatcher
login, so it runs beside the runner and on a copy of the database.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select

from dotmac_durable_timers.job_runs import idempotency_key, run_once
from dotmac_durable_timers.jobs import JobCatalogue, JobEntry, JobRunContext
from dotmac_durable_timers.organisations import (
    TENANT_IDS_PROVIDER_KEY,
    Organisations,
    legacy_tenant_settings,
    session_preparer,
)
from dotmac_durable_timers.signs import SIGN_JOB

OPTION = "--one-job"
_MODULE = "durable_timers"


class _Undo(Exception):
    """Takes back what the job did."""


def _run(
    runtime: Any,
    catalogue: JobCatalogue,
    entry: JobEntry,
    tenant_id: UUID,
    prepare: Any,
) -> None:
    try:
        with runtime.tenant_session(tenant_id) as db:
            if prepare is not None:
                prepare(db, tenant_id)
            now = db.execute(select(func.now())).scalar_one()
            run_once(
                catalogue,
                entry,
                tenant_id,
                db,
                JobRunContext(
                    tenant_id=tenant_id,
                    module_code=entry.module_code,
                    job_code=entry.spec.code,
                    generation=0,
                    timer_id=uuid4(),
                    idempotency_key=idempotency_key(entry, tenant_id, 0),
                    attempt=1,
                    scheduled_for=now,
                    started_at=now,
                ),
            )
            db.flush()
            raise _Undo
    except _Undo:
        return


def check(assembly: str, source_application: str, environ: Mapping[str, str]) -> str:
    """What was done, in words. Raises when the job did not work."""
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.module_choice import for_worker
    from dotmac_kernel.session_runtime import DatabaseRuntime

    from dotmac_durable_timers.run import load_assembly, prepare

    loaded = load_assembly(assembly)
    if not isinstance(loaded, ProductAssemblySpec):
        raise TypeError("the assembly must be a ProductAssemblySpec")
    spec = for_worker(loaded, wait=False)
    catalogue, _ = prepare(spec, source_application=source_application)
    entry = catalogue.get(_MODULE, SIGN_JOB.code)
    if entry is None:
        raise LookupError(f"no job {_MODULE}.{SIGN_JOB.code}")
    runtime = DatabaseRuntime.from_urls(
        database_url=environ["DATABASE_URL"],
        hide_parameters=True,
        pool_size=1,
        max_overflow=1,
        legacy_tenant_settings=legacy_tenant_settings(spec.providers),
    )
    try:
        # what it gives is judged by `Organisations`, id by id
        supplier: Any = spec.providers.get(TENANT_IDS_PROVIDER_KEY)
        found = Organisations(runtime, supplier).active()
        if not found:
            return "no organisation yet: the jobs load and the database answers"
        _run(runtime, catalogue, entry, found[0], session_preparer(spec.providers))
        return "one job run and undone"
    finally:
        runtime.engine.dispose()
        runtime.platform_engine.dispose()


def main(assembly: str, source_application: str, environ: Mapping[str, str]) -> int:
    from dotmac_kernel.logging import setup_logging

    setup_logging()
    try:
        print(check(assembly, source_application, environ))
    except Exception as error:  # a database's own text is not repeated
        print(f"failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


def asked(argv: Sequence[str]) -> bool:
    return list(argv) == [OPTION]


__all__ = ["OPTION", "asked", "check", "main"]

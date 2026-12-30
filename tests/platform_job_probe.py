"""An assembly with platform jobs, loaded by the runner and by each child."""

from __future__ import annotations

import os
import signal
import tempfile
from dataclasses import replace

import dotmac_ui
from dotmac_durable_timers.jobs import JobOutcome
from dotmac_durable_timers.manifest import module as timers_module
from dotmac_durable_timers.manifest import module_with_operator_pages
from dotmac_integration.manifest import module as integration_module
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.audit import write_platform_audit_event
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.models_platform import PlatformAuditEvent
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.surface_selection import SELECT_ALL, SurfaceSelection
from dotmac_kernel.web_surfaces import BrowserCapabilityProvision
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests import task_runner_probe as task_probe

EFFECT_ACTION = "durable_timers.job.run_now"


def effect(db: Session, what: str) -> None:
    write_platform_audit_event(
        db,
        actor_admin_id=None,
        action=EFFECT_ACTION,
        entity_type="effect",
        entity_id=what,
    )


def _first_time(db: Session, key: str) -> bool:
    """True once per ``key`` and test database, across processes."""
    database = db.execute(select(func.current_database())).scalar_one()
    name = f"platform-job-{database}-{key}".replace(":", "-")
    flag = os.path.join(tempfile.gettempdir(), name)
    try:
        os.close(os.open(flag, os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        return False
    return True


def beat(db: Session, scope: object, context) -> JobOutcome:
    effect(db, context.idempotency_key)
    return JobOutcome(detail="beat")


def flaky(db: Session, scope: object, context) -> JobOutcome:
    effect(db, context.idempotency_key)
    if _first_time(db, context.idempotency_key):
        raise RuntimeError("fails once")
    return JobOutcome(detail="done")


def halfway(sessions, scope: object, context) -> JobOutcome:
    """One part committed, then the process is killed; the repeat finds it."""
    with sessions.transaction() as db:
        found = db.scalar(
            select(PlatformAuditEvent.id).where(
                PlatformAuditEvent.entity_id == context.idempotency_key
            )
        )
        if found is None:
            effect(db, context.idempotency_key)
        first = _first_time(db, context.idempotency_key)
    if first:
        os.kill(os.getpid(), signal.SIGKILL)
    return JobOutcome(detail="found" if found else "made")


def _job(code: str, **extra: object) -> JobSpec:
    return JobSpec(
        code=code,
        handler=f"tests.platform_job_probe:{code}",
        plane="platform",
        interval_seconds=3600,
        lane="jobs",
        backoff_seconds=(1,),
        **extra,  # type: ignore[arg-type]
    )


# Platform jobs need a module with platform data and an allocated namespace; the
# probe borrows integration's, which this assembly does not compose.
probe_module = ModuleManifest(
    code="integration",
    version="1.0.0",
    job_package="tests",
    short_code="intg",
    migration_prefix="ig",
    migration_branch="integration",
    platform_tables=("platform_probe_marks",),
    jobs=(_job("beat"), _job("flaky"), _job("halfway", mode="own_session")),
)


def assembly() -> ProductAssemblySpec:
    return ProductAssemblySpec(
        name="platform-job-probe",
        api_documentation=api_documentation_policy("development"),
        web_enabled=False,
        surface_selection=SELECT_ALL,
        modules=[timers_module, probe_module],
        module_planes=(
            ModulePlaneSelection(
                module="durable_timers",
                planes=(ModulePlane.TENANT, ModulePlane.PLATFORM),
            ),
        ),
    )


def mixed_assembly() -> ProductAssemblySpec:
    """The platform's jobs beside an organisation's tasks."""
    return replace(
        assembly(),
        name="platform-and-organisation-work",
        modules=[timers_module, probe_module, task_probe.probe_module],
    )


def web_assembly() -> ProductAssemblySpec:
    """The same jobs, with the operator's job screens."""
    return replace(
        assembly(),
        name="platform-job-screens",
        web_enabled=True,
        modules=[module_with_operator_pages, probe_module],
        platform_web_modules=frozenset({"durable_timers"}),
        surface_selection=SurfaceSelection(surfaces=(("durable_timers", "operator"),)),
        ui_contract_version=dotmac_ui.UI_CONTRACT_VERSION,
        browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
        packaged_template_dirs=(dotmac_ui.template_dir(),),
        packaged_static_dirs=(dotmac_ui.static_dir(),),
        stylesheets=(dotmac_ui.stylesheet_url(),),
    )


def clearing_assembly() -> ProductAssemblySpec:
    """The integrator's real held-call clearing, as its module declares it."""
    return replace(
        assembly(),
        name="held-call-clearing",
        modules=[timers_module, integration_module],
    )

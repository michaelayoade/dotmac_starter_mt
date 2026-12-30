"""The standard import host, brought when imports, files and durable timers
run: files kept where the application keeps them, a run carried on by the job
runner."""

from __future__ import annotations

from uuid import UUID

from dotmac_durable_timers import enqueue_task
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_imports.host import HOST_POINT, STANDARD, ImportHost


def _queue_run(db: Session, tenant_id: UUID, run_id: UUID) -> UUID | None:
    """The job runner carries the import on; saved with the request."""
    return enqueue_task(
        db, tenant_id=tenant_id, task="imports.advance", args={"run_id": str(run_id)}
    )


module = ModuleManifest(
    code="imports_standard_host",
    version="0.1.0",
    joins=("imports", "files", "durable_timers"),
    effects=("none",),
    contributions=(
        Contribution(
            HOST_POINT, ImportHost(storage=None, start=_queue_run, code=STANDARD)
        ),
    ),
)

__all__ = ["module"]

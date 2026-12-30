"""The job that does what the rules have waiting."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome

from dotmac_workflow_runtime.automations import run_due


def run_due_job(sessions: Any, scope: TenantScope, run_context: Any) -> JobOutcome:
    settled = run_due(sessions.transaction, scope.tenant_id, now=datetime.now(UTC))
    return JobOutcome(detail=f"runs {settled}", counters={"runs": settled})

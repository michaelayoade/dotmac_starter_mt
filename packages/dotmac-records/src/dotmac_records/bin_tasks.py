"""The daily removal of what has had its days in the bin. A job of mode
``own_session``: one save for each entry."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome

from dotmac_records.bin import remove_due_saving_each


def remove_due_job(sessions: Any, scope: TenantScope, run_context: Any) -> JobOutcome:
    run = remove_due_saving_each(
        sessions.transaction, tenant_id=scope.tenant_id, now=datetime.now(UTC)
    )
    counts = asdict(run)
    return JobOutcome(
        detail=", ".join(f"{name} {count}" for name, count in counts.items()),
        counters=counts,
    )

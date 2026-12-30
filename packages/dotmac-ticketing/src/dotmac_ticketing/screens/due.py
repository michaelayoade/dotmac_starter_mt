"""Ticketing's timed work: a confirmation nobody answered is settled, where the
organisation asked for that."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome

from dotmac_ticketing import confirmation


def run_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        ran = confirmation.settle_due(
            db, scope=TenantScope(tenant_id), now=datetime.now(UTC)
        )
    return JobOutcome(
        counters={
            "settled": ran.settled,
            "blocked": ran.blocked,
            "failed": ran.failed,
        }
    )

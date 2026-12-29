"""Ending the sessions that have gone silent."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from dotmac_kernel.jobs import JobOutcome

from dotmac_network_access.service import end_silent


def end_silent_sessions(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        ended = end_silent(db, tenant_id, datetime.now(UTC))
    return JobOutcome(counters={"ended": ended})


__all__ = ["end_silent_sessions"]

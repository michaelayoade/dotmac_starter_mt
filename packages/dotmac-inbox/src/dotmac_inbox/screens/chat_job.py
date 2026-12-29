"""Web chat's timed work."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from dotmac_kernel.jobs import JobOutcome

from dotmac_inbox.screens.chat_keep import remove_old
from dotmac_inbox.webchat.answers import mail_unseen


def run_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """One organisation at a time."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        mailed = mail_unseen(db, tenant_id, now)
    with sessions.transaction() as db:
        removed = remove_old(db, tenant_id, now)
    return JobOutcome(counters={"mailed": mailed, "removed": removed})

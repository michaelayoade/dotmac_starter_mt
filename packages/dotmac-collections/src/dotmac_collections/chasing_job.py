"""The scheduled run: mark what was not kept, open and close cases, tell, ask
the stop."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.app_keys import last_restore, outside_paused
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.jobs import JobOutcome
from sqlalchemy import DateTime, func, select
from sqlalchemy.orm import Session

from dotmac_collections import chasing


def _now(db: Session) -> datetime:
    """The database's clock."""
    now = db.scalar(select(func.now(type_=DateTime(timezone=True))))
    assert now is not None
    return now if now.tzinfo else now.replace(tzinfo=UTC)


def chase_overdue(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    if running_job() is None:
        raise RuntimeError("this run is started by the job runner only")
    with sessions.transaction() as db:
        # restored: a payment made since the backup is not read back yet (D-1629)
        if outside_paused(db):
            return JobOutcome(detail="outside_paused", counters={})
        now = _now(db)
        restore = last_restore(db)
        if chasing.reading_back(db, tenant_id, restore, now):
            return JobOutcome(detail="reading_back", counters={})
        not_kept = chasing.mark_not_kept(db, tenant_id, now)
    with sessions.transaction() as db:
        accounts = set(chasing.accounts_with_open_case(db, tenant_id))
        if chasing.plan_of(db, tenant_id).on:
            accounts.update(chasing.accounts_owing(db, tenant_id))
    told, failed = 0, 0
    owed: dict[UUID, list[chasing.Line]] = {}
    for account_id in sorted(accounts):
        # one account's fault does not stop the others
        try:
            lines: list[chasing.Line] = []
            with sessions.transaction() as db:
                told += chasing.chase_account(
                    db,
                    tenant_id,
                    account_id,
                    now,
                    chasing.late_days(db, tenant_id),
                    lines,
                )
            for line in lines:
                debt = line.debt
                owed.setdefault(debt.customer_id or account_id, []).append(line)
        except Exception:
            failed += 1
    # one message a customer, over all their accounts
    for _customer, lines in sorted(owed.items()):
        try:
            with sessions.transaction() as db:
                told += chasing.tell_customer(
                    db, tenant_id, lines, now, restore=restore
                )
        except Exception:
            failed += 1
    if failed:
        raise RuntimeError(f"chasing failed for {failed} accounts or customers")
    return JobOutcome(counters={"messages": told, "not_kept": not_kept})


__all__ = ["chase_overdue"]

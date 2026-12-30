"""Close an account that never had anything.

A job's step only: no person has the right and no page offers it. It closes an
account that a road of the application made itself and that nobody ever used;
the account, its number and its history stay.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import acting, running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_customers import commands, service, standing
from dotmac_customers.contracts import AccountStatus
from dotmac_customers.models import (
    CLOSE_UNUSED,
    CLOSE_UNUSED_RIGHT,
    CustomerAccount,
    CustomerContact,
)


def _had(db: Session, tenant_id: UUID, account: CustomerAccount) -> str | None:
    """What the account ever had, in words; None: nothing at all."""
    second = db.scalar(
        select(CustomerContact.id)
        .where(
            CustomerContact.tenant_id == tenant_id,
            CustomerContact.account_id == account.id,
            CustomerContact.party_id != account.party_id,
        )
        .limit(1)
    )
    if second is not None:
        return "a second contact"
    return standing.ever_had(db, tenant_id, account.id)


def close_unused(
    db: Session, *, scope: TenantScope, account_id: UUID, reason: str
) -> str:
    """Asked by a running job that declares the right. "": closed. Otherwise why
    it stays as it is, in words; nothing is written then."""
    job = running_job()
    if job is None or CLOSE_UNUSED_RIGHT not in active_permissions().job_rights(job):
        raise ForbiddenError("Only the system records this.")
    if not reason.strip():
        raise ValueError("give the reason")
    with conflict_savepoint(db):
        account = service._locked_account(db, scope=scope, account_id=account_id)
        before = account.status
        if before is AccountStatus.CLOSED:
            return "it is closed already"
        if said := _had(db, scope.tenant_id, account):
            return f"the account is not empty: {said}"
        # imported here: the manifest stands on the services
        from dotmac_customers.manifest import module

        with acting(db, module, CustomerAccount, "close_unused", cause="never_used"):
            account.status = AccountStatus.CLOSED
        account.closed_unused = True
        service.dated_status(db, account)
        db.flush()
        write_audit_event(
            db,
            tenant_id=scope.tenant_id,
            actor_type="system",
            actor_id=None,
            action=commands.AUDIT_STATUS,
            entity_type="customer_account",
            entity_id=str(account.id),
            details={
                "from": before.value,
                "to": AccountStatus.CLOSED.value,
                "step": CLOSE_UNUSED,
                "reason": reason.strip(),
            },
        )
        commands.end_own_sign_in(db, scope.tenant_id, account.id)
    return ""


__all__ = ["close_unused"]

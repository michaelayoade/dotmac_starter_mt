"""Closes remote access whose time has run out, and records it."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.module_choice import switched_off
from sqlalchemy.orm import Session

from dotmac_remote_access.service import end_all, expire_grants, follow

AUDIT_EXPIRED = "remote_access.grant.expire"


def expire_due_job(session: Session, scope: Any, run_context: Any) -> JobOutcome:
    ended = ()
    if isinstance(scope, TenantScope):
        ended = expire_grants(
            session, tenant_id=scope.tenant_id, as_of=run_context.started_at
        )
        for intent in ended:
            write_audit_event(
                session,
                tenant_id=scope.tenant_id,
                actor_type="service",
                actor_id="remote_access.expiry",
                action=AUDIT_EXPIRED,
                entity_type="remote_access_grant",
                entity_id=str(intent.grant_id),
            )
    counts = {"ended": len(ended)}
    if isinstance(scope, TenantScope):
        if switched_off("mod_remoteaccess"):
            counts["switched_off"] = end_all(
                session, tenant_id=scope.tenant_id, at=run_context.started_at
            )
        counts |= follow(session, tenant_id=scope.tenant_id, now=run_context.started_at)
    return JobOutcome(
        detail=", ".join(f"{name} {count}" for name, count in counts.items()),
        counters=counts,
    )

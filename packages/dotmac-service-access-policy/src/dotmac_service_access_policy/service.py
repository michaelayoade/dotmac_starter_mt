"""The rules of desired access. Why a service is off is written in one place,
the services module's causes; this reads them and stores nothing."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy.orm import Session

from dotmac_service_access_policy.contracts import (
    AccessDecision,
    AccessSignal,
    DesiredAccess,
    OpenCause,
    ResolveDesiredAccess,
)

_DENY_PRECEDENCE = (
    AccessSignal.ADMIN_HOLD,
    AccessSignal.COLLECTIONS_HOLD,
    AccessSignal.PREPAID_DEPLETED,
    AccessSignal.LIMIT_REACHED,
)


class AccessCauses(Protocol):
    def open_causes(
        self, db: Session, tenant_id: UUID, service_reference: str
    ) -> Sequence[OpenCause] | None:
        """``None``: no such service."""
        ...


_PORT: list[AccessCauses] = []


def bind_causes(port: AccessCauses | None) -> None:
    _PORT[:] = [] if port is None else [port]


def signal_of(cause: OpenCause) -> AccessSignal:
    """A stop for money says who said it; a data limit is its own; every other
    cause is a hold by the organisation."""
    if cause.kind == "not_paid":
        return (
            AccessSignal.COLLECTIONS_HOLD
            if cause.source == "collections"
            else AccessSignal.PREPAID_DEPLETED
        )
    if cause.kind == "limit":
        return AccessSignal.LIMIT_REACHED
    return AccessSignal.ADMIN_HOLD


def decide(signals: Iterable[AccessSignal]) -> tuple[DesiredAccess, str]:
    """Deny before restrict; several causes give the first of the order."""
    held = set(signals)
    matched = next((signal for signal in _DENY_PRECEDENCE if signal in held), None)
    if matched is not None:
        return DesiredAccess.DENY, matched.value
    if AccessSignal.FUP_EXHAUSTED in held:
        return DesiredAccess.RESTRICT, AccessSignal.FUP_EXHAUSTED.value
    return DesiredAccess.ALLOW, "POLICY_CLEAR"


def resolve_desired_access(
    db: Session, *, scope: TenantScope, command: ResolveDesiredAccess
) -> AccessDecision:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-service-access-policy requires TenantScope")
    service = command.service_reference.strip()
    if not service:
        raise ValueError("service reference must not be empty")
    if not _PORT:
        raise LookupError("no causes are bound: access is not known")
    causes = _PORT[0].open_causes(db, scope.tenant_id, service)
    if causes is None:
        raise LookupError("no such service: access is not known")
    desired, reason = decide(signal_of(cause) for cause in causes)
    return AccessDecision(service, desired, reason, command.decided_at)


__all__ = [
    "AccessCauses",
    "bind_causes",
    "decide",
    "resolve_desired_access",
    "signal_of",
]

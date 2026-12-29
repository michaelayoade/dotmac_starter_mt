"""The two planes of the runner: an organisation's runs and the platform's.

There is one set of moves. Each takes a ``tenant_id``; ``PLATFORM`` there means
the deployment's own work, and ``plane_of`` says which tables, which outbox and
which kind of session go with it. The platform's rows carry no organisation:
their ``tenant_id`` is the constant ``PLATFORM``, so that a move reads both
planes with the same query. Organisation logins hold no right on any of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event, write_platform_audit_event
from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from sqlalchemy import true
from sqlalchemy.orm import Session

from dotmac_durable_timers.models import (
    PLATFORM,
    JobState,
    PlatformJobState,
    PlatformTaskRun,
    TaskRun,
)


class _Tenant:
    platform: Final = False
    runs: type[TaskRun] = TaskRun
    states: type[JobState] = JobState
    #: The kernel function that records what became of a claimed wake-up.
    settle: Final = "settle_outbox_event"

    # Function-local imports: the messaging package reaches the process DB
    # authority, which importing this module must not do.
    @property
    def events(self) -> Any:
        from dotmac_kernel.messaging.models import OutboxEvent

        return OutboxEvent

    def of_events(self, tenant_id: UUID) -> Any:
        """The outbox rows that are this organisation's."""
        return self.events.tenant_id == tenant_id

    def wakes(self) -> Any:
        """A run joined to the event that will wake it."""
        return (self.events.tenant_id == self.runs.tenant_id) & (
            self.events.id == self.runs.wake_event_id
        )

    def scope(self, tenant_id: UUID) -> Scope:
        return TenantScope(tenant_id)

    def enqueue(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str | None,
    ) -> Any:
        from dotmac_kernel.messaging.outbox import enqueue_event

        return enqueue_event(
            db,
            tenant_id=tenant_id,
            event_type=event_type,
            payload=payload,
            correlation_id=correlation_id,
        )

    def audit(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        action: str,
        entity_type: str,
        entity_id: str,
        details: dict[str, object],
        actor_id: str,
        **extra: Any,
    ) -> None:
        write_audit_event(
            db,
            tenant_id=tenant_id,
            # The runner itself writes here; a person's commands are recorded
            # by the page or API that has them signed in.
            actor_type="system",
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details,
            **extra,
        )


class _Platform(_Tenant):
    platform: Final = True  # type: ignore[misc]
    runs = PlatformTaskRun  # type: ignore[assignment]
    states = PlatformJobState  # type: ignore[assignment]
    settle: Final = "settle_platform_outbox_event"  # type: ignore[misc]

    @property
    def events(self) -> Any:
        from dotmac_kernel.messaging.models import PlatformOutboxEvent

        return PlatformOutboxEvent

    def of_events(self, tenant_id: UUID) -> Any:
        return true()

    def wakes(self) -> Any:
        return self.events.id == self.runs.wake_event_id

    def scope(self, tenant_id: UUID) -> Scope:
        return PlatformScope()

    def enqueue(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        event_type: str,
        payload: Mapping[str, object],
        correlation_id: str | None,
    ) -> Any:
        from dotmac_kernel.messaging.outbox import enqueue_platform_event

        return enqueue_platform_event(
            db,
            event_type=event_type,
            payload=payload,
            correlation_id=correlation_id,
        )

    def audit(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        action: str,
        entity_type: str,
        entity_id: str,
        details: dict[str, object],
        actor_id: str,
        **extra: Any,
    ) -> None:
        write_platform_audit_event(
            db,
            actor_admin_id=None,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details={**details, "actor": actor_id},
        )


Plane = _Tenant
_TENANT: Final = _Tenant()
_PLATFORM: Final = _Platform()


def plane_of(tenant_id: object) -> Plane:
    return _PLATFORM if tenant_id == PLATFORM else _TENANT


def open_session(runtime: Any, tenant_id: object) -> AbstractContextManager[Session]:
    """The session a run of this scope is moved and handled in."""
    session: AbstractContextManager[Session] = (
        runtime.platform_session()
        if tenant_id == PLATFORM
        else runtime.tenant_session(tenant_id)
    )
    return session


__all__ = ["PLATFORM", "Plane", "open_session", "plane_of"]

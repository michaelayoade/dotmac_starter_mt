"""The job runner loop: reconcile generations, then drain due events.

Two database identities, never mixed:

* the DISPATCHER session (``outbox_dispatcher``) only claims and settles
  outbox rows through the relay's SECURITY DEFINER functions.  It never reads
  tenant data;
* the TENANT runtime (``app_user``) does everything tenant-scoped: listing
  tenants (the non-RLS tenancy table), arming generations, and running the
  handler inside the event's tenant RLS session.

This module receives its sessions and runtime; it builds no engine.  The
entrypoint (``dotmac_durable_timers.run``) builds them.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from dotmac_kernel.messaging import platform_worker
from dotmac_kernel.messaging.platform_relay import ClaimedPlatformEvent
from dotmac_kernel.messaging.relay import RelayPolicy
from dotmac_kernel.messaging.worker import SessionFactory, run_once_by_type
from sqlalchemy.orm import Session

from dotmac_durable_timers.dispatch import JobDispatchTransport
from dotmac_durable_timers.execution import rewake_lost_runs
from dotmac_durable_timers.heartbeat import Heartbeat
from dotmac_durable_timers.jobs import (
    JOB_DUE_EVENT,
    JobCatalogue,
    arm_if_needed,
    jobs_to_arm,
)
from dotmac_durable_timers.limits import RunnerSettings
from dotmac_durable_timers.organisations import Organisations
from dotmac_durable_timers.planes import PLATFORM, open_session
from dotmac_durable_timers.runner_events import as_claimed
from dotmac_durable_timers.supervisor import Supervisor

logger = logging.getLogger("dotmac_durable_timers.runner")


class TenantRuntime(Protocol):
    """The slice of ``DatabaseRuntime`` the runner uses."""

    @property
    def session_factory(self) -> SessionFactory: ...

    def resolver_session(self) -> AbstractContextManager[Session]: ...

    def tenant_session(self, tenant_id: object) -> AbstractContextManager[Session]: ...

    # Used only where the platform's jobs run.
    def platform_session(self) -> AbstractContextManager[Session]: ...

    @property
    def platform_session_factory(self) -> SessionFactory: ...


class _PlatformDelivery:
    def __init__(self, transport: JobDispatchTransport) -> None:
        self._transport = transport

    def deliver(self, event: ClaimedPlatformEvent, platform_db: Session) -> None:
        self._transport.deliver(as_claimed(event), platform_db)

    def dead_letter(self, event: ClaimedPlatformEvent, platform_db: Session) -> None:
        self._transport.dead_letter(as_claimed(event), platform_db)


class JobRunner:
    def __init__(
        self,
        *,
        catalogue: JobCatalogue,
        transport: JobDispatchTransport,
        dispatcher_session_factory: SessionFactory,
        tenant_runtime: TenantRuntime,
        worker_id: str,
        clock: Callable[[], datetime],
        policy: RelayPolicy = RelayPolicy(),
        reconcile_interval_seconds: float = 30.0,
        poll_interval_seconds: float = 1.0,
        monotonic: Callable[[], float] = time.monotonic,
        heartbeat: Heartbeat | None = None,
        supervisor: Supervisor | None = None,
        organisations: Organisations | None = None,
        platform_dispatcher_session_factory: SessionFactory | None = None,
    ) -> None:
        self._catalogue = catalogue
        self._transport = transport
        self._dispatcher_sessions = dispatcher_session_factory
        self._runtime = tenant_runtime
        self._worker_id = worker_id
        self._clock = clock
        self._policy = policy
        self._reconcile_interval = reconcile_interval_seconds
        self._poll_interval = poll_interval_seconds
        self._monotonic = monotonic
        self._heartbeat = heartbeat
        self._supervisor = supervisor
        self._organisations = organisations or Organisations(tenant_runtime)
        # Given, the platform's jobs run too; without it nothing of theirs is
        # read or claimed.
        self._platform_dispatcher = platform_dispatcher_session_factory
        self.last_reconcile_failures = 0

    def reconcile(self) -> int:
        """Arm every unpaused declared job in every active tenant. A tenant or a
        job that fails is logged and skipped; it never blocks the others, and the
        round counts as failed. The platform's jobs are armed the same way, as
        one more scope.

        One job per transaction: holding the generations of several, it could
        deadlock with the history purge, which locks them by age. A round that
        stops halfway keeps what it armed; the next finds the rest."""
        platform = [PLATFORM] if self._platform_dispatcher is not None else []
        tenant_ids = [*platform, *self._organisations.active()]
        armed = 0
        failures = 0
        supervisor = self._supervisor
        settings = RunnerSettings() if supervisor is None else supervisor.settings
        for tenant_id in tenant_ids:
            if self._supervisor is not None:
                self._supervisor.keep_alive()
            try:
                with open_session(self._runtime, tenant_id) as db:
                    waiting = jobs_to_arm(
                        db, tenant_id=tenant_id, catalogue=self._catalogue
                    )
                    lost = rewake_lost_runs(db, tenant_id=tenant_id)
                if lost:
                    logger.warning(
                        "%s run(s) of %s had lost their wake-up", lost, tenant_id
                    )
            except Exception:
                failures += 1
                logger.exception("job reconcile failed for tenant %s", tenant_id)
                continue
            for entry in waiting:
                if self._supervisor is not None:
                    self._supervisor.keep_alive()
                try:
                    with open_session(self._runtime, tenant_id) as db:
                        planned = arm_if_needed(
                            db,
                            tenant_id=tenant_id,
                            entry=entry,
                            now=self._clock(),
                            retention=settings.retention,
                        )
                    armed += planned
                except Exception:
                    failures += 1
                    logger.exception(
                        "job %s of %s could not be armed for tenant %s",
                        entry.spec.code,
                        entry.module_code,
                        tenant_id,
                    )
        self.last_reconcile_failures = failures
        return armed

    def drain_once(self) -> int:
        """Claim and deliver one batch. Returns the number claimed.

        The claim is TYPE-SCOPED to ``durable_timers.job_due.v1`` (kernel
        ``outbox_typed_claim.v1``): a foreign event, pending or stale-claimed,
        is never leased and stays for its own relay. ``event_types`` is never
        ``None`` (that would claim every type) and never empty (the kernel
        refuses it).
        """
        platform = 0
        if self._platform_dispatcher is not None:
            # By itself: a fault there leaves the organisations' wake-ups moving.
            try:
                platform = self._drain_platform()
            except Exception as exc:
                logger.exception("platform job drain failed")
                self._platform_fault(type(exc).__name__)
            else:
                self._platform_fault(None)
        dispatcher_db: Session = self._dispatcher_sessions()
        try:
            return platform + run_once_by_type(
                dispatcher_db=dispatcher_db,
                tenant_session_factory=self._runtime.session_factory,
                transport=self._transport,
                worker_id=self._worker_id,
                policy=self._policy,
                event_types=(JOB_DUE_EVENT,),
            )
        finally:
            dispatcher_db.close()

    def _platform_fault(self, why: str | None) -> None:
        if self._supervisor is None:
            return
        if why is None:
            self._supervisor.health.platform_faults.pop("drain", None)
        else:
            self._supervisor.health.platform_faults["drain"] = why

    def _drain_platform(self) -> int:
        """The same job wake-ups on the platform outbox, by its own dispatcher."""
        assert self._platform_dispatcher is not None
        dispatcher_db: Session = self._platform_dispatcher()
        try:
            return platform_worker.run_once_by_type(
                dispatcher_db=dispatcher_db,
                platform_session_factory=self._runtime.platform_session_factory,
                transport=_PlatformDelivery(self._transport),
                worker_id=self._worker_id,
                policy=self._policy,
                event_types=(JOB_DUE_EVENT,),
            )
        finally:
            dispatcher_db.close()

    def run_forever(self, stop: threading.Event) -> None:
        """Loop until ``stop`` is set; an in-flight event finishes first, then
        runs in children are finished, stopped or handed back."""
        logger.info("job runner %s starting", self._worker_id)
        if self._heartbeat is not None:
            self._heartbeat.start(stop)
        next_reconcile = self._monotonic()
        while not stop.is_set():
            if self._monotonic() >= next_reconcile:
                try:
                    self.reconcile()
                    if self._heartbeat is not None and not self.last_reconcile_failures:
                        self._heartbeat.tick()
                except Exception:
                    logger.exception("job reconcile pass failed")
                next_reconcile = self._monotonic() + self._reconcile_interval
            try:
                claimed = self.drain_once()
                if self._heartbeat is not None:
                    self._heartbeat.drain_ok()
            except Exception:
                logger.exception("job drain pass failed")
                claimed = 0
            idle = self._poll_interval if claimed == 0 else 0.0
            if self._supervisor is None:
                stop.wait(idle)  # interruptible idle sleep
                continue
            try:
                # Waits for the children's messages, so this is the idle sleep.
                self._supervisor.step(min(idle, 1.0))
                if self._heartbeat is not None:
                    self._heartbeat.report(self._supervisor.report())
            except Exception:
                logger.exception("task pass failed")
                stop.wait(idle)
        if self._supervisor is not None:
            self._supervisor.shutdown()
        if self._heartbeat is not None:
            self._heartbeat.remove()
        logger.info("job runner %s stopped", self._worker_id)


__all__ = ["JobRunner", "TenantRuntime"]

"""The parent of the child processes: claim, start, watch, renew, recover.

One thread, one loop, and no module code. A wake-up is claimed only when its
lane has a free place; a run is started only when a child is ready for it; the
run is committed before the child is told. It writes the progress a child
reports, for the run's token only. The parent enforces time and memory limits,
renews the leases of its own runs, stops its own children when it cannot renew,
and recovers runs whose holder stopped renewing. Limits and timings are measured
on this process's steady clock; due times and leases only in the database.
"""

from __future__ import annotations

import json
import logging
import select
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from typing import Final, Protocol
from uuid import UUID

from dotmac_kernel.child_process import ChildError, ChildProcess
from dotmac_kernel.messaging.platform_relay import claim_platform_batch_by_type
from dotmac_kernel.messaging.relay import ClaimedEvent, RelayPolicy, claim_batch_by_type
from sqlalchemy import func
from sqlalchemy import select as sql_select
from sqlalchemy.orm import Session

from dotmac_durable_timers import worker
from dotmac_durable_timers.execution import (
    FAILED,
    STALE,
    CloseWakeUp,
    PushBack,
    RunPolicy,
    Started,
    close_wake_up,
    expired_runs,
    fail_run,
    lost_run,
    postpone_run,
    push_wake_up,
    record_progress,
    recover_expired,
    renew_runs,
    start_run,
    yield_turn,
)
from dotmac_durable_timers.health import JobHealthSink
from dotmac_durable_timers.job_runs import (
    raise_dead_letter,
    record_job_failure,
    settle_job_failure,
    unsettled_job_runs,
)
from dotmac_durable_timers.limits import RunnerSettings, SettingsProvider
from dotmac_durable_timers.organisations import Organisations
from dotmac_durable_timers.planes import PLATFORM, open_session, plane_of
from dotmac_durable_timers.runner_events import as_claimed
from dotmac_durable_timers.tasks import (
    QUEUED,
    SUCCEEDED,
    WAITING,
    task_event_type,
)
from dotmac_durable_timers.watchdog import Watchdog

logger = logging.getLogger("dotmac_durable_timers.supervisor")

CHILD_TARGET: Final[str] = "dotmac_durable_timers.worker:serve"
TIME_LIMIT: Final[str] = "TimeLimit"
CANCELLED_ON_REQUEST: Final[str] = "Cancelled"
_CLAIM_EVERY: Final[float] = 0.5
_MEMORY_EVERY: Final[float] = 1.0
_MAX_START_BACKOFF: Final[float] = 60.0
_REPLY_SECONDS: Final[float] = 5.0
#: How long one pass goes on claiming past wake-ups that could not start.
_REFILL_SECONDS: Final[float] = 0.5
_SLOW_PROGRESS_SECONDS: Final[float] = 0.5

# Why a run is being stopped.
_CANCEL, _SOFT, _HARD, _SHUTDOWN, _ABANDON, _MEMORY, _LOST = (
    "cancel",
    "soft",
    "hard",
    "shutdown",
    "abandon",
    "memory",
    "lost",
)


class TenantRuntime(Protocol):
    def resolver_session(self) -> AbstractContextManager[Session]: ...

    def tenant_session(self, tenant_id: object) -> AbstractContextManager[Session]: ...


@dataclass
class _Run:
    tenant_id: UUID
    started: Started
    began: float
    renewed: float
    reason: str | None = None
    stop_by: float | None = None


@dataclass(eq=False)
class _Slot:
    child: ChildProcess
    #: Which work it may be given; fixed when it is started.
    platform: bool = False
    ready: bool = False
    since: float = 0.0
    runs: int = 0
    memory: int = 0
    run: _Run | None = None


@dataclass(frozen=True)
class _Claim:
    event: ClaimedEvent
    worker_id: str
    lane: str
    run_id: UUID
    claimed: float


@dataclass
class _Move:
    """A state write that has not been made yet."""

    run: _Run
    write: Callable[[Session], str]
    until: float
    error: str | None


@dataclass
class LaneState:
    waiting: int = 0
    oldest_due_seconds: float = 0.0
    running: int = 0
    served: bool = False


@dataclass
class Health:
    lanes: dict[str, LaneState] = field(default_factory=dict)
    child_failures: int = 0
    settings_refused: str | None = None
    #: What of the platform's work last failed ("claim", "drain") and how; gone
    #: once it works again. The organisations' work does not wait for it.
    platform_faults: dict[str, str] = field(default_factory=dict)
    renewed: float | None = None


def _asked_for(header: Mapping[str, object]) -> datetime | timedelta:
    """When a child says its handler asked to be run. A time that cannot be
    read, or is beyond what a length of time can hold, is too far ahead."""
    try:
        if header.get("at") is not None:
            return datetime.fromisoformat(str(header["at"]))
        seconds = float(str(header["after"]))
        return timedelta(seconds=max(min(seconds, 1e10), 0.0))
    except (KeyError, ValueError, OverflowError):
        return timedelta.max


class Supervisor:
    def __init__(
        self,
        *,
        tenant_runtime: TenantRuntime,
        dispatcher_session_factory: Callable[[], Session],
        child_env: Mapping[str, str],
        child_load: Mapping[str, object],
        settings_provider: SettingsProvider,
        declared_lanes: Iterable[str],
        health_sink: JobHealthSink,
        organisations: Organisations | None = None,
        platform_dispatcher_session_factory: Callable[[], Session] | None = None,
        platform_child_load: Mapping[str, object] | None = None,
        runner_name: str,
        monotonic: Callable[[], float] = time.monotonic,
        child_target: str = CHILD_TARGET,
    ) -> None:
        self._runtime = tenant_runtime
        self._dispatcher = dispatcher_session_factory
        self._platform_dispatcher = platform_dispatcher_session_factory
        self._platform_first = False
        self._env = dict(child_env)
        self._load = dict(child_load)
        # What a child for the platform's work is told instead: its own login.
        if (platform_dispatcher_session_factory is None) != (
            platform_child_load is None
        ):
            raise ValueError(
                "platform work needs both the platform dispatcher and the load "
                "of its own children"
            )
        self._platform_load = dict(platform_child_load or {})
        self._provider = settings_provider
        self._declared = frozenset(declared_lanes) | {"default"}
        self._sink = health_sink
        self._name = runner_name
        self._now = monotonic
        self._target = child_target
        # Contradictory settings refuse the start; later ones are reported and
        # the last good ones kept.
        self.settings: RunnerSettings = settings_provider().with_declared(
            self._declared
        )
        self.health = Health()
        self._slots: list[_Slot] = []
        self._claims: list[_Claim] = []
        self._moves: list[_Move] = []
        self._stopping = False
        self._next_start = 0.0
        self._next_claim = 0.0
        self._next_renew = 0.0
        self._next_recover = 0.0
        self._next_reload = self._now() + self.settings.reload_seconds
        self._next_memory = 0.0
        self._next_progress = 0.0
        self._organisations = 1
        self._orgs = organisations or Organisations(tenant_runtime)
        self._watchdog = Watchdog(monotonic, hard=_HARD, abandon=_ABANDON)

    # ── one pass ────────────────────────────────────────────────────────────

    def step(self, timeout: float = 0.0) -> None:
        self._read(timeout)
        self._reload()
        self._write_moves()
        self._enforce()
        self._renew()
        self._recover()
        if not self._stopping:
            self._claim()
            until = self._now() + _REFILL_SECONDS
            while self._begin() and self._now() < until:
                self._next_claim = 0.0
                self._claim()
        self._retire()

    def keep_alive(self) -> None:
        """Limits and renewals, for a caller busy with something long."""
        self._enforce()
        self._renew()

    @property
    def busy(self) -> int:
        return sum(1 for slot in self._slots if slot.run is not None)

    @property
    def children(self) -> int:
        return len(self._slots)

    def _policy(self) -> RunPolicy:
        return RunPolicy(
            lease_seconds=self.settings.lease_seconds,
            crash_limit=self.settings.crash_limit,
            busy_retry_max_seconds=self.settings.busy_retry_max_seconds,
            max_postponements=self.settings.max_postponements,
            max_postpone_seconds=self.settings.max_postpone_seconds,
            min_postpone_seconds=self.settings.min_postpone_seconds,
            refused_after_seconds=self.settings.refused_after_seconds,
            lane_priority=self.settings.priorities(),
        )

    def _reload(self) -> None:
        if self._now() < self._next_reload:
            return
        self._next_reload = self._now() + self.settings.reload_seconds
        try:
            self.settings = self._provider().with_declared(self._declared)
            self.health.settings_refused = None
        except Exception as exc:
            self.health.settings_refused = str(exc) or type(exc).__name__
            logger.error("runner settings refused, keeping the last: %s", exc)

    def report(self) -> dict[str, object]:
        """What the health probe reads."""
        lanes = self.settings.lanes
        renewed = self.health.renewed
        return {
            "lanes": {
                name: {
                    "waiting": state.waiting,
                    "oldest_due_seconds": round(state.oldest_due_seconds),
                    "running": state.running,
                    "served": state.served,
                    "max_wait_seconds": lanes[name].max_wait_seconds
                    if name in lanes
                    else 0,
                }
                for name, state in self.health.lanes.items()
            },
            "child_failures": self.health.child_failures,
            "settings_refused": self.health.settings_refused,
            "platform_fault": ", ".join(
                f"{what}: {why}"
                for what, why in sorted(self.health.platform_faults.items())
            ),
            "renewal_age_seconds": None
            if renewed is None or not self.busy
            else round(self._now() - renewed),
        }

    # ── children ────────────────────────────────────────────────────────────

    def _spawn(self, platform: bool) -> None:
        child: ChildProcess | None = None
        try:
            child = ChildProcess.start(self._target, env=self._env, keep_output=True)
            load = self._platform_load if platform else self._load
            child.send({"op": "load", **load})
        except (OSError, ChildError, ValueError) as exc:
            if child is not None:
                child.kill()
            self._start_failed(type(exc).__name__)
            return
        self._slots.append(_Slot(child, platform=platform, since=self._now()))

    def _start_failed(self, why: str) -> None:
        self.health.child_failures += 1
        delay = min(2.0**self.health.child_failures, _MAX_START_BACKOFF)
        self._next_start = self._now() + delay
        logger.error("a child could not start (%s); next in %.0fs", why, delay)

    def _drop(self, slot: _Slot) -> None:
        self._watchdog.forget(slot.child.pid)
        slot.child.kill()
        if slot in self._slots:
            self._slots.remove(slot)

    def _read(self, timeout: float) -> None:
        if not self._slots:
            if timeout:
                time.sleep(timeout)
            return
        poller = select.poll()
        by_fd = {slot.child.fileno(): slot for slot in self._slots}
        for fd in by_fd:
            poller.register(fd, select.POLLIN)
        for fd, _ in poller.poll(timeout * 1000):
            slot = by_fd[fd]
            try:
                header, _body = slot.child.receive(
                    timeout=_REPLY_SECONDS, max_body=1 << 16
                )
            except ChildError:
                self._gone(slot)
                continue
            if header.get("op") == "ready" and not slot.ready:
                slot.ready = True
                slot.since = self._now()
                self.health.child_failures = 0
            elif header.get("op") == "progress" and slot.run is not None:
                self._progress(slot.run, header.get("done"), header.get("total"))
            elif header.get("op") == "done" and slot.run is not None:
                self._done(slot, header)
            else:
                logger.error("a child broke the protocol; replacing it")
                self._gone(slot)

    def _gone(self, slot: _Slot) -> None:
        """The child ended, or cannot be trusted."""
        run, slot.run = slot.run, None
        self._drop(slot)
        if not slot.ready:
            self._start_failed("it ended before it was ready")
        elif run is not None:
            self._apply(run, run.reason or "crash")

    def _done(self, slot: _Slot, header: Mapping[str, object]) -> None:
        run = slot.run
        assert run is not None
        self._watchdog.forget(slot.child.pid)
        slot.run = None
        slot.runs += 1
        slot.since = self._now()
        outcome = header.get("outcome")
        last = header.get("progress")
        # Before the move, while the token still holds the run.
        if isinstance(last, list) and len(last) == 2:
            self._progress(run, *last, final=True)
        if outcome == worker.FAILED:
            error = str(header.get("error_type"))
            self._fail(
                run,
                error,
                bool(header.get("retryable")),
                unknown=bool(header.get("unknown")),
            )
        elif outcome == worker.REFUSED:
            # The run is no longer ours: the write below finds that and changes nothing.
            self._fail(run, CANCELLED_ON_REQUEST, False)
        elif outcome == worker.POSTPONED:
            self._postpone(run, header)
        elif outcome == worker.INTERRUPTED:
            self._apply(run, run.reason or "crash")
        lane = self.settings.lanes.get(run.started.lane)
        # A run that failed or was stopped may have left anything behind.
        if (
            run.reason is not None
            or outcome != worker.SUCCEEDED
            or slot.runs >= self.settings.child_runs
            or (
                lane is not None
                and lane.child_memory_bytes is not None
                and slot.memory > lane.child_memory_bytes
            )
        ):
            self._drop(slot)
        self._next_claim = 0.0

    def _retire(self) -> None:
        now = self._now()
        for slot in list(self._slots):
            if not slot.ready:
                if now - slot.since > self.settings.child_start_seconds:
                    self._drop(slot)
                    self._start_failed("it did not report ready in time")
            elif (
                slot.run is None and now - slot.since > self.settings.child_idle_seconds
            ):
                self._drop(slot)

    # ── state writes ────────────────────────────────────────────────────────

    def _progress(
        self, run: _Run, done: object, total: object, *, final: bool = False
    ) -> None:
        """For display only: a write that fails is dropped, and after a failed
        or slow one the next waits, so that leases are renewed in time. The last
        value of a run is tried all the same: there is no next one."""
        if not isinstance(done, int) or not isinstance(total, int):
            return
        began = self._now()
        if began < self._next_progress and not final:
            return
        failed = False
        try:
            with open_session(self._runtime, run.tenant_id) as db:
                record_progress(
                    db,
                    tenant_id=run.tenant_id,
                    run_id=run.started.run_id,
                    token=run.started.token,
                    done=done,
                    total=total,
                )
        except Exception as exc:
            failed = True
            logger.warning(
                "could not record progress of run %s (%s)",
                run.started.run_id,
                type(exc).__name__,
            )
        now = self._now()
        if failed or now - began > _SLOW_PROGRESS_SECONDS:
            self._next_progress = now + self.settings.progress_seconds

    def _fail(
        self, run: _Run, error_type: str, retryable: bool, *, unknown: bool = False
    ) -> None:
        def write(db: Session) -> str:
            return fail_run(
                db,
                tenant_id=run.tenant_id,
                run_id=run.started.run_id,
                token=run.started.token,
                error_type=error_type,
                retryable=retryable,
                unknown=unknown,
                policy=self._policy(),
            )

        self._move(run, write, error_type)

    def _postpone(self, run: _Run, header: Mapping[str, object]) -> None:
        when = _asked_for(header)

        def write(db: Session) -> str:
            return postpone_run(
                db,
                tenant_id=run.tenant_id,
                run_id=run.started.run_id,
                token=run.started.token,
                when=when,
                policy=self._policy(),
            )

        self._move(run, write, None)

    def _lose(self, run: _Run, cause: str, *, never_handed: bool = False) -> None:
        def write(db: Session) -> str:
            return lost_run(
                db,
                tenant_id=run.tenant_id,
                run_id=run.started.run_id,
                token=run.started.token,
                cause="crash" if cause == "crash" else "interrupted",
                never_handed=never_handed,
                policy=self._policy(),
            )

        self._move(run, write, "Crashed" if cause == "crash" else None)

    def _apply(self, run: _Run, reason: str) -> None:
        """What becomes of a run stopped for ``reason``, or lost."""
        if reason in (_SOFT, _HARD):
            self._fail(run, TIME_LIMIT, False)
        elif reason == _CANCEL:
            self._fail(run, CANCELLED_ON_REQUEST, False)
        elif reason in (_SHUTDOWN, _ABANDON):
            self._lose(run, "interrupted")
        elif reason in (_MEMORY, "crash"):
            self._lose(run, "crash")

    def _move(
        self, run: _Run, write: Callable[[Session], str], error: str | None
    ) -> None:
        until = self._now() + self.settings.lease_seconds
        self._moves.append(_Move(run, write, until, error))
        self._write_moves()

    def _write_moves(self) -> None:
        for move in list(self._moves):
            try:
                with open_session(self._runtime, move.run.tenant_id) as db:
                    outcome = move.write(db)
            except Exception as exc:
                logger.error(
                    "could not record run %s (%s)",
                    move.run.started.run_id,
                    type(exc).__name__,
                )
                # Past this the lease has expired and recovery owns the run.
                if self._now() < move.until:
                    continue
                outcome = STALE
            self._moves.remove(move)
            self._after(
                move.run.tenant_id, move.run.started.run_id, outcome, move.error
            )

    def _after(
        self, tenant_id: UUID, run_id: UUID, outcome: str, error: str | None
    ) -> None:
        """A job's record of a move, written only once the move is committed: it
        cannot undo the run's state."""
        if outcome == FAILED:
            self._settle(tenant_id, run_id)
        elif outcome == WAITING and error is not None:
            try:
                with open_session(self._runtime, tenant_id) as db:
                    record_job_failure(
                        db,
                        tenant_id=tenant_id,
                        run_id=run_id,
                        outcome=outcome,
                        error=error,
                    )
            except Exception as exc:
                logger.error("could not record job %s (%s)", run_id, type(exc).__name__)

    def _settle(self, tenant_id: UUID, run_id: UUID) -> None:
        """Record a job failed for good. What cannot be written now is tried
        again at the next recovery."""
        try:
            with open_session(self._runtime, tenant_id) as db:
                dead = settle_job_failure(db, tenant_id=tenant_id, run_id=run_id)
        except Exception as exc:
            logger.error("could not settle run %s (%s)", run_id, type(exc).__name__)
            return
        if dead is not None:
            raise_dead_letter(self._sink, dead)

    # ── limits ──────────────────────────────────────────────────────────────

    def _stop(self, slot: _Slot, reason: str, *, wait: float | None) -> None:
        """Ask a run to stop, or with no ``wait`` kill it now."""
        run = slot.run
        assert run is not None
        run.reason = reason
        if wait is None:
            slot.run = None
            self._drop(slot)
            self._apply(run, reason)
            return
        run.stop_by = self._now() + wait
        slot.child.interrupt()

    def _enforce(self) -> None:
        now = self._now()
        if now >= self._next_memory:
            self._next_memory = now + _MEMORY_EVERY
            for slot in self._slots:
                slot.memory = slot.child.memory_used_bytes()
        for slot in list(self._slots):
            run = slot.run
            if run is None:
                continue
            lane = self.settings.lanes.get(run.started.lane)
            hard, soft = self._limits(run.started)
            if (
                lane is not None
                and lane.child_memory_bytes is not None
                and slot.memory > lane.child_memory_bytes
            ):
                self._stop(slot, _MEMORY, wait=None)
            elif now - run.began >= hard:
                self._stop(slot, run.reason or _HARD, wait=None)
            elif run.stop_by is not None and now >= run.stop_by:
                assert run.reason is not None
                self._stop(slot, run.reason, wait=None)
            elif run.reason is None and now - run.began >= soft:
                run.reason = _SOFT
                slot.child.interrupt()

    @property
    def memory_full(self) -> bool:
        ceiling = self.settings.total_memory_bytes
        # Idle children never block new work: they are ended first.
        busy = sum(s.memory for s in self._slots if s.run is not None)
        return ceiling is not None and busy >= ceiling

    def _make_room(self) -> None:
        """At the memory ceiling end the idle children no claim is waiting for."""
        ceiling = self.settings.total_memory_bytes
        if ceiling is None:
            return
        idle = [s for s in self._slots if s.ready and s.run is None]
        while (
            len(idle) > len(self._claims)
            and sum(s.memory for s in self._slots) >= ceiling
        ):
            self._drop(idle.pop(0))

    # ── leases ──────────────────────────────────────────────────────────────

    def _active(self) -> dict[UUID, list[_Slot]]:
        by_tenant: dict[UUID, list[_Slot]] = {}
        for slot in self._slots:
            if slot.run is not None:
                by_tenant.setdefault(slot.run.tenant_id, []).append(slot)
        return by_tenant

    def _renew(self) -> None:
        now = self._now()
        if now >= self._next_renew:
            self._next_renew = now + self.settings.renew_seconds
            for tenant_id, slots in self._active().items():
                self._renew_tenant(tenant_id, slots)
        # A cut-off runner is quiet before another may take its runs over.
        for slot in list(self._slots):
            run = slot.run
            if run and self._now() - run.renewed >= self.settings.abandon_seconds:
                logger.error(
                    "no renewal of run %s; stopping it here", run.started.run_id
                )
                self._stop(slot, run.reason or _ABANDON, wait=None)

    def _renew_tenant(self, tenant_id: UUID, slots: list[_Slot]) -> None:
        runs = {slot.run.started.token: slot for slot in slots if slot.run}
        sent = self._now()
        try:
            with open_session(self._runtime, tenant_id) as db:
                renewal = renew_runs(
                    db, tenant_id=tenant_id, tokens=runs, policy=self._policy()
                )
                finished = self._finished(db, tenant_id, runs, renewal.lost)
        except Exception as exc:
            logger.error("renewal failed (%s)", type(exc).__name__)
            return
        for token, slot in runs.items():
            run = slot.run
            if run is None:
                continue
            # A snapshot job holds its row's lock, so renewal passes over it:
            # still held is as good, nobody else can take it.
            locked = token in renewal.held and getattr(
                run.started.spec, "snapshot", False
            )
            if token in renewal.renewed or locked:
                run.renewed = sent
                self.health.renewed = sent
            if token in renewal.lost:
                # "Lost" also means "just finished": the child's answer may
                # still be on its way, and then there is nothing to stop.
                if token in finished:
                    run.renewed = sent
                else:
                    self._stop(slot, _LOST, wait=None)
            elif token in renewal.stop and run.reason is None:
                self._stop(slot, _CANCEL, wait=self.settings.stop_seconds)

    def _finished(
        self,
        db: Session,
        tenant_id: UUID,
        runs: Mapping[UUID, _Slot],
        lost: Iterable[UUID],
    ) -> frozenset[UUID]:
        """The lost tokens whose run its own child has ended as succeeded."""
        Runs = plane_of(tenant_id).runs
        by_id = {
            slot.run.started.run_id: token
            for token, slot in runs.items()
            if token in lost and slot.run is not None
        }
        if not by_id:
            return frozenset()
        done = db.scalars(
            sql_select(Runs.id).where(
                Runs.tenant_id == tenant_id,
                Runs.id.in_(by_id),
                Runs.status == SUCCEEDED,
            )
        )
        return frozenset(by_id[run_id] for run_id in done)

    def tenants(self) -> list[UUID]:
        """The scopes with runs: each organisation, and the platform if served."""
        platform = [PLATFORM] if self._platform_dispatcher is not None else []
        return [*platform, *self._orgs.kept()]

    def _recover(self) -> None:
        """Recover expired leases, and read how long due work has waited."""
        if self._now() < self._next_recover:
            return
        self._next_recover = self._now() + self.settings.recover_seconds
        lanes: dict[str, LaneState] = {}
        try:
            tenant_ids = self.tenants()
        except Exception as exc:
            logger.error("cannot list tenants (%s)", type(exc).__name__)
            return
        self._organisations = sum(1 for t in tenant_ids if t != PLATFORM)
        for tenant_id in tenant_ids:
            # A long pass must not let healthy runs lose their lease.
            self.keep_alive()
            try:
                self._recover_tenant(tenant_id, lanes)
            except Exception:
                logger.exception("recovery failed for tenant %s", tenant_id)
        running = self._running()
        for name, settings in self.settings.lanes.items():
            state = lanes.setdefault(name, LaneState())
            state.served = settings.slots > 0
            state.running = running.get(name, 0)
        self.health.lanes = lanes

    def _recover_tenant(self, tenant_id: UUID, lanes: dict[str, LaneState]) -> None:
        """One transaction per run: one that fails holds up no other."""
        with open_session(self._runtime, tenant_id) as db:
            expired = expired_runs(db, tenant_id=tenant_id)
        for run_id in expired:
            try:
                with open_session(self._runtime, tenant_id) as db:
                    moved = recover_expired(
                        db,
                        tenant_id=tenant_id,
                        policy=self._policy(),
                        run_ids=[run_id],
                    )
            except Exception as exc:
                logger.error(
                    "could not recover run %s (%s)", run_id, type(exc).__name__
                )
                continue
            for _, outcome in moved:
                self._after(tenant_id, run_id, outcome, "Crashed")
            self.keep_alive()
        with open_session(self._runtime, tenant_id) as db:
            self._measure(db, tenant_id, lanes)
            unsettled = unsettled_job_runs(db, tenant_id=tenant_id)
        for run_id in unsettled:
            self._settle(tenant_id, run_id)
            self.keep_alive()

    def _measure(
        self, db: Session, tenant_id: UUID, lanes: dict[str, LaneState]
    ) -> None:
        now = db.execute(sql_select(func.clock_timestamp())).scalar_one()
        Runs = plane_of(tenant_id).runs
        rows = db.execute(
            sql_select(Runs.lane, func.count(), func.min(Runs.due_at))
            .where(
                Runs.tenant_id == tenant_id,
                Runs.status.in_((QUEUED, WAITING)),
                Runs.due_at <= now,
            )
            .group_by(Runs.lane)
        )
        for lane, count, oldest in rows:
            state = lanes.setdefault(lane, LaneState())
            state.waiting += count
            state.oldest_due_seconds = max(
                state.oldest_due_seconds, (now - oldest).total_seconds()
            )

    # ── new work ────────────────────────────────────────────────────────────

    def _running(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for slot in self._slots:
            if slot.run is not None:
                lane = slot.run.started.lane
                counts[lane] = counts.get(lane, 0) + 1
        return counts

    def _held(self) -> dict[str, int]:
        counts = self._running()
        for claim in self._claims:
            counts[claim.lane] = counts.get(claim.lane, 0) + 1
        return counts

    def _claim(self) -> None:
        now = self._now()
        if now < self._next_claim or self.memory_full or now < self._next_start:
            return
        self._next_claim = now + _CLAIM_EVERY
        counts = self._held()
        ordered = sorted(
            self.settings.lanes.items(), key=lambda item: (-item[1].priority, item[0])
        )
        # An outbox that failed is left alone for the rest of this pass; the
        # other one is still asked, for every lane.
        failed: set[bool] = set()
        for lane, _settings in ordered:
            wanted = 0
            while self.settings.may_start(lane, counts):
                counts[lane] = counts.get(lane, 0) + 1
                wanted += 1
            if not wanted:
                continue
            counts[lane] -= wanted
            sources = [False] if self._platform_dispatcher is None else [False, True]
            self._platform_first = not self._platform_first
            if self._platform_first:
                sources.reverse()
            for platform in sources:
                if wanted <= 0:
                    break
                if platform in failed:
                    continue
                # New for each claim: a host and process number repeat.
                worker_id = f"{self._name}:{uuid.uuid4().hex}"
                events = self._claim_lane(platform, lane, wanted, worker_id)
                if events is None:
                    failed.add(platform)
                    continue
                for event in events:
                    try:
                        run_id = UUID(str(event.payload["run_id"]))
                    except (KeyError, ValueError):
                        self._close(event.tenant_id, event.id, worker_id)
                        continue
                    self._claims.append(_Claim(event, worker_id, lane, run_id, now))
                    counts[lane] = counts.get(lane, 0) + 1
                    wanted -= 1

    def _claim_lane(
        self, platform: bool, lane: str, wanted: int, worker_id: str
    ) -> list[ClaimedEvent] | None:
        """Claim one lane's wake-ups from one outbox; ``None`` if it failed."""
        dispatcher = self._platform_dispatcher if platform else self._dispatcher
        assert dispatcher is not None
        policy = RelayPolicy(
            batch_size=wanted, stale_lease_seconds=self.settings.claim_stale_seconds
        )
        try:
            with dispatcher() as db, db.begin():
                if platform:
                    claimed = [
                        as_claimed(event)
                        for event in claim_platform_batch_by_type(
                            db,
                            worker_id=worker_id,
                            event_types=(task_event_type(lane),),
                            policy=policy,
                        )
                    ]
                    self.health.platform_faults.pop("claim", None)
                    return claimed
                return claim_batch_by_type(
                    db,
                    worker_id=worker_id,
                    event_types=(task_event_type(lane),),
                    policy=policy,
                )
        except Exception as exc:
            if platform:
                self.health.platform_faults["claim"] = type(exc).__name__
            logger.error(
                "%s claim failed (%s)",
                "platform" if platform else "organisation",
                type(exc).__name__,
            )
            return None

    def _dispatch_session(self, tenant_id: UUID) -> Callable[[], Session]:
        if tenant_id != PLATFORM:
            return self._dispatcher
        assert self._platform_dispatcher is not None
        return self._platform_dispatcher

    def _close(self, tenant_id: UUID, event_id: UUID, worker_id: str) -> None:
        try:
            with self._dispatch_session(tenant_id)() as db, db.begin():
                close_wake_up(
                    db, event_id=event_id, worker_id=worker_id, tenant_id=tenant_id
                )
        except Exception as exc:
            # It is claimed again, finds the run no longer waits for it, closes.
            logger.warning("could not close a wake-up (%s)", type(exc).__name__)

    def _push(
        self, tenant_id: UUID, event_id: UUID, worker_id: str, until: datetime
    ) -> None:
        try:
            with self._dispatch_session(tenant_id)() as db, db.begin():
                push_wake_up(
                    db,
                    event_id=event_id,
                    worker_id=worker_id,
                    until=until,
                    tenant_id=tenant_id,
                )
        except Exception as exc:
            logger.warning("could not push a wake-up back (%s)", type(exc).__name__)

    def _limits(self, started: Started) -> tuple[float, float]:
        """The run's hard and soft limit in its lane."""
        lane = self.settings.lanes.get(started.lane)
        hard = float(started.spec.hard_limit_seconds)
        soft = float(started.spec.soft_limit_seconds)
        if lane is not None and lane.hard_limit_seconds is not None:
            hard = min(hard, lane.hard_limit_seconds)
            soft = min(soft, hard * 0.8)
        return hard, soft

    def _fits(self, slot: _Slot, lane: str) -> bool:
        """A fresh reading, so that a run never answers for the one before it. A
        child that has run something and is above the lane's limit is ended."""
        settings = self.settings.lanes.get(lane)
        slot.memory = slot.child.memory_used_bytes()
        limit = None if settings is None else settings.child_memory_bytes
        if limit is None or slot.runs == 0 or slot.memory <= limit:
            return True
        self._drop(slot)
        return False

    def _begin(self) -> bool:
        """Give claimed runs to ready children. True when a wake-up could not
        start, so that a place may still be filled by claiming again."""
        now = self._now()
        stale = self.settings.claim_stale_seconds * 0.8
        # A claim that waited too long is left to expire.
        self._claims = [c for c in self._claims if now - c.claimed < stale]
        self._make_room()
        if not self._claims or self.memory_full:
            return False
        idle = [s for s in self._slots if s.ready and s.run is None]
        if now >= self._next_start:
            self._fill()
        refused = False
        for slot in idle:
            while slot.run is None and slot in self._slots:
                running = self._running()
                claim = next(
                    (
                        c
                        for c in self._claims
                        if (c.event.tenant_id == PLATFORM) == slot.platform
                        and self.settings.may_start(c.lane, running)
                    ),
                    None,
                )
                if claim is None or not self._fits(slot, claim.lane):
                    break
                self._claims.remove(claim)
                refused = not self._start(slot, claim) or refused
        return refused

    def _fill(self) -> None:
        """Start the children the claims still wait for, of each kind, the
        longest waiting first. A full pool gives up an idle child of the other
        kind that nothing waits for."""
        wanted: dict[bool, int] = {}
        for claim in self._claims:
            kind = claim.event.tenant_id == PLATFORM
            wanted[kind] = wanted.get(kind, 0) + 1
        for kind, count in wanted.items():
            there = sum(
                1
                for s in self._slots
                if s.platform == kind and (not s.ready or s.run is None)
            )
            for _ in range(count - there):
                if len(self._slots) >= self.settings.total_slots:
                    spare = [
                        s
                        for s in self._slots
                        if s.platform != kind and s.ready and s.run is None
                    ]
                    if len(spare) <= wanted.get(not kind, 0):
                        break
                    self._drop(spare[0])
                self._spawn(kind)
                if self._now() < self._next_start:
                    return

    def _start(self, slot: _Slot, claim: _Claim) -> bool:
        """False when the wake-up could not start a run."""
        tenant_id = claim.event.tenant_id
        policy = self._policy()
        try:
            with open_session(self._runtime, tenant_id) as db:
                outcome = start_run(
                    db,
                    tenant_id=tenant_id,
                    run_id=claim.run_id,
                    event_id=claim.event.id,
                    event_lane=claim.lane,
                    oldest_first=tenant_id != PLATFORM and self._organisations > 1,
                    is_active=self._orgs.is_active,
                    runner=self._name,
                    policy=policy,
                )
                if (
                    isinstance(outcome, Started)
                    and tenant_id != PLATFORM
                    and self._organisations > 1
                ):
                    yield_turn(db, tenant_id=tenant_id)
        except Exception as exc:
            logger.error(
                "could not start run %s (%s)", claim.run_id, type(exc).__name__
            )
            return False
        if isinstance(outcome, CloseWakeUp):
            self._close(tenant_id, claim.event.id, claim.worker_id)
            return False
        if isinstance(outcome, PushBack):
            self._push(tenant_id, claim.event.id, claim.worker_id, outcome.until)
            return False
        # The row carries everything from here on.
        self._close(tenant_id, claim.event.id, claim.worker_id)
        now = self._now()
        run = _Run(tenant_id, outcome, began=now, renewed=now)
        hard, soft = self._limits(outcome)
        kept = self.settings.retention
        retention = replace(kept, purge_seconds=min(kept.purge_seconds, soft / 2))
        body = json.dumps(
            {
                "tenant_id": str(tenant_id),
                "run_id": str(outcome.run_id),
                "token": str(outcome.token),
                "attempt": outcome.attempt,
                "kind": outcome.kind,
                "task": outcome.task,
                "args": outcome.args,
                "priorities": dict(policy.lane_priority),
                "idle_seconds": self.settings.idle_transaction_seconds,
                "progress_seconds": self.settings.progress_seconds,
                "retention": asdict(retention),
            }
        ).encode()
        try:
            slot.child.send({"op": "run"}, body)
        except ChildError:
            self._drop(slot)
            self._lose(run, "interrupted", never_handed=True)
            return True
        slot.run = run
        self._watchdog.watch(
            slot.child.pid,
            run,
            hard_seconds=hard,
            abandon_seconds=self.settings.abandon_seconds,
        )
        return True

    # ── stopping ────────────────────────────────────────────────────────────

    def shutdown(self) -> None:
        """Claim no more; let runs finish for the grace, ask the rest to stop,
        then kill, and hand every unfinished run back."""
        self._stopping = True
        # Claimed, unstarted wake-ups are left to expire: nothing ran.
        self._claims = []
        self._drain_until(self._now() + self.settings.grace_seconds)
        for slot in list(self._slots):
            if slot.run is not None and slot.run.reason is None:
                self._stop(slot, _SHUTDOWN, wait=self.settings.stop_seconds)
        self._drain_until(self._now() + self.settings.stop_seconds)
        for slot in list(self._slots):
            if slot.run is not None:
                self._stop(slot, slot.run.reason or _SHUTDOWN, wait=None)
        self._write_moves()
        for slot in list(self._slots):
            self._drop(slot)

    def _drain_until(self, deadline: float) -> None:
        while self.busy and self._now() < deadline:
            self.step(0.1)


__all__ = [
    "CHILD_TARGET",
    "Health",
    "LaneState",
    "Supervisor",
    "TenantRuntime",
]

"""Settings of one runner: lanes, totals and timings.

Lanes are data: a lane is a name that tasks and jobs declare, and everything
about it is a setting with a default. An assembly supplies them through
``providers[LANES_PROVIDER_KEY]``, a callable returning ``RunnerSettings``,
which the runner calls again every ``reload_seconds``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Final

from dotmac_kernel.jobs import JobSpecError, validate_lane

LANES_PROVIDER_KEY: Final[str] = "durable_timers.lanes"


#: A child idles at about 115 MB on Linux; the default leaves a task some four
#: times that, and lets the default total (2 GiB) hold four full children.
DEFAULT_CHILD_MEMORY_BYTES: Final[int] = 512 * 1024**2


class SettingsError(ValueError):
    """The runner's settings contradict each other."""


@dataclass(frozen=True)
class Retention:
    """How long the built-in purges keep what has ended."""

    #: This module's own sent events.
    sent_events_seconds: int = 7 * 86_400
    #: Ended runs. One whose outcome is unknown stays until it is checked, and
    #: then as long again.
    ended_runs_seconds: int = 14 * 86_400
    #: Ended planned times. Written with each one when it is planned, so a new
    #: value counts from the next. One that an administrator causes (run now,
    #: resume, another schedule) keeps the default.
    timer_history_seconds: int = 14 * 86_400
    #: A purge stops itself after this long, or at half its run's time limit: a
    #: run ended by the limit loses its work, and a large backlog would never
    #: shrink.
    purge_seconds: float = 120.0

    def __post_init__(self) -> None:
        kept = (
            self.sent_events_seconds,
            self.ended_runs_seconds,
            self.timer_history_seconds,
        )
        if min(kept) < 1 or self.purge_seconds <= 0:
            raise SettingsError("retention must be positive")


@dataclass(frozen=True)
class Lane:
    #: Most runs of this lane at once on this runner; 0 means not served here.
    slots: int = 1
    #: Places inside the total that only this lane may fill.
    reserved: int = 0
    #: Higher is woken and claimed first, and goes first for a shared key.
    priority: int = 0
    #: A child above this is stopped mid-run and replaced; ``None`` is no limit.
    child_memory_bytes: int | None = DEFAULT_CHILD_MEMORY_BYTES
    #: Caps the hard limit of this lane's tasks.
    hard_limit_seconds: int | None = None
    #: Health warns when the oldest due run waits longer.
    max_wait_seconds: int = 900


@dataclass(frozen=True)
class RunnerSettings:
    lanes: Mapping[str, Lane] = field(default_factory=dict)
    total_slots: int = 4
    #: Nothing new starts while the children together use this much.
    total_memory_bytes: int | None = 2 * 1024**3
    renew_seconds: float = 20.0
    #: With no renewal for this long the runner stops its own children. It
    #: must be shorter than the lease.
    abandon_seconds: float = 60.0
    recover_seconds: float = 30.0
    reload_seconds: float = 30.0
    claim_stale_seconds: int = 60
    child_runs: int = 100
    child_idle_seconds: float = 300.0
    child_start_seconds: float = 60.0
    grace_seconds: float = 20.0
    stop_seconds: float = 5.0
    crash_limit: int = 3
    lease_seconds: int = 90
    #: A transaction of an ``own_session`` task left idle this long is ended by
    #: the database: no connection is held while it talks.
    idle_transaction_seconds: int = 30
    #: A run's reported progress is written at most this often.
    progress_seconds: float = 3.0
    #: How often, and how far ahead, a handler may ask to be run later.
    max_postponements: int = 20
    max_postpone_seconds: int = 30 * 86_400
    #: The shortest wait when a handler asks to be run again at once.
    min_postpone_seconds: int = 30
    #: A task run the runner does not accept ends ``refused`` after this long.
    refused_after_seconds: int = 900
    #: The longest a run far back in a busy key's queue waits to ask again.
    busy_retry_max_seconds: int = 600
    retention: Retention = field(default_factory=Retention)

    def __post_init__(self) -> None:
        for name, lane in self.lanes.items():
            try:
                validate_lane(name)
            except JobSpecError as exc:
                raise SettingsError(str(exc)) from None
            if lane.slots < 0 or lane.reserved < 0 or lane.max_wait_seconds <= 0:
                raise SettingsError(f"lane {name!r}: negative slots or wait")
            if lane.reserved > lane.slots:
                raise SettingsError(
                    f"lane {name!r} reserves {lane.reserved} places but may only "
                    f"run {lane.slots} at once"
                )
            for value in (lane.child_memory_bytes, lane.hard_limit_seconds):
                if value is not None and value <= 0:
                    raise SettingsError(f"lane {name!r}: limits must be positive")
        if self.busy_retry_max_seconds < 1:
            raise SettingsError("busy_retry_max_seconds must be at least 1")
        if self.idle_transaction_seconds < 1:
            raise SettingsError("idle_transaction_seconds must be at least 1")
        if self.progress_seconds <= 0:
            raise SettingsError("progress_seconds must be positive")
        if self.max_postponements < 1 or self.max_postpone_seconds < 1:
            raise SettingsError("postponement limits must be at least 1")
        if not 1 <= self.min_postpone_seconds <= self.max_postpone_seconds:
            raise SettingsError("min_postpone_seconds must be 1 to the maximum")
        if self.refused_after_seconds < 1:
            raise SettingsError("refused_after_seconds must be at least 1")
        if self.total_slots < 1:
            raise SettingsError("total_slots must be at least 1")
        reserved = {n: x.reserved for n, x in self.lanes.items() if x.reserved}
        if sum(reserved.values()) > self.total_slots:
            listed = ", ".join(f"{n}={v}" for n, v in sorted(reserved.items()))
            raise SettingsError(
                f"the lanes reserve {sum(reserved.values())} places ({listed}) but "
                f"the runner's total is {self.total_slots}"
            )
        if not 0 < self.renew_seconds < self.abandon_seconds < self.lease_seconds:
            raise SettingsError(
                "renew_seconds < abandon_seconds < lease_seconds must hold"
            )

    def with_declared(self, lanes: Iterable[str]) -> RunnerSettings:
        """The same settings with a default lane for each declared one."""
        missing = {name: Lane() for name in lanes if name not in self.lanes}
        return replace(self, lanes={**self.lanes, **missing}) if missing else self

    def priorities(self) -> dict[str, int]:
        """Of the lanes served here."""
        return {n: x.priority for n, x in self.lanes.items() if x.slots > 0}

    def may_start(self, lane: str, running: Mapping[str, int]) -> bool:
        """Whether one more run of ``lane`` fits, given runs held per lane."""
        settings = self.lanes.get(lane)
        if settings is None:
            return False
        mine = running.get(lane, 0)
        if mine >= settings.slots or sum(running.values()) >= self.total_slots:
            return False
        if mine < settings.reserved:
            return True
        shared = self.total_slots - sum(x.reserved for x in self.lanes.values())
        used = sum(
            max(count - (self.lanes[n].reserved if n in self.lanes else 0), 0)
            for n, count in running.items()
        )
        return used < shared


SettingsProvider = Callable[[], RunnerSettings]

__all__ = [
    "DEFAULT_CHILD_MEMORY_BYTES",
    "LANES_PROVIDER_KEY",
    "Lane",
    "RunnerSettings",
    "SettingsError",
    "SettingsProvider",
]

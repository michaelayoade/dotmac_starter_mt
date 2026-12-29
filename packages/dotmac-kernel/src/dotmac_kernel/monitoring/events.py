"""The outbox relay's numbers, wherever the relay runs: its own process or a job.

Every call does nothing until monitoring with metrics is set up. A relay process
shows every series from its start; elsewhere a series appears once it is used.
"""

from __future__ import annotations

import time
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_PREFIX = "outbox_relay_"
_instruments: dict[str, Any] = {}
_parked_types: set[str] = set()
_enabled = False
_in_pass: ContextVar[bool] = ContextVar("dotmac_relay_pass", default=False)


def enable_relay_metrics() -> None:
    """Count from the first use. For any process that may run a relay."""
    global _enabled
    _enabled = True


def install_relay_metrics() -> None:
    from dotmac_kernel.monitoring.metrics import metric

    def gauge(name: str, text: str, labels: tuple[str, ...] = ()) -> Any:
        # The last value written, by whichever process: a job worker has several,
        # and the highest would keep an old backlog after it has cleared.
        return metric(
            "Gauge", _PREFIX + name, text, labels, multiprocess_mode="mostrecent"
        )

    def counter(name: str, text: str) -> Any:
        return metric("Counter", _PREFIX + name, text, ())

    _instruments.update(
        polled=gauge("last_poll_timestamp_seconds", "Last completed pass"),
        age=gauge("oldest_pending_age_seconds", "Age of the oldest due event"),
        parked=gauge("parked_events", "Due events with no handler", ("event_type",)),
        seen=metric(
            "Counter",
            _PREFIX + "parked_total",
            "Due events with no handler, counted again at each look",
            ("event_type",),
        ),
        errors=counter("cycle_errors_total", "Passes that failed"),
        dead=counter("dead_lettered_total", "Events given up on"),
    )


def uninstall_relay_metrics() -> None:
    global _enabled
    _enabled = False
    _instruments.clear()
    _parked_types.clear()


def relay_metrics_enabled() -> bool:
    return _enabled or bool(_instruments)


def relay_metrics_installed() -> bool:
    return bool(_instruments)


def _on() -> bool:
    if _enabled and not _instruments:
        install_relay_metrics()
    return bool(_instruments)


@contextmanager
def relay_pass() -> Iterator[bool]:
    """One pass of a relay: counted as done, or as failed. Nested uses count once.
    Yields whether this is the outer one."""
    if _in_pass.get():
        yield False
        return
    token = _in_pass.set(True)
    try:
        yield True
    except Exception:
        cycle_failed()
        raise
    else:
        polled()
    finally:
        _in_pass.reset(token)


def polled() -> None:
    if _on():
        _instruments["polled"].set(time.time())


def cycle_failed() -> None:
    if _on():
        _instruments["errors"].inc()


def dead_lettered() -> None:
    if _on():
        _instruments["dead"].inc()


def oldest_pending(seconds: float) -> None:
    if _on():
        _instruments["age"].set(seconds)


def parked(counts: Mapping[str, int], declared: Collection[str]) -> None:
    """By event type. A type no manifest declares is counted as `other`, so a row
    in the table cannot make a new series."""
    if not _on():
        return
    # Zero too: another process may have written this type last.
    totals = dict.fromkeys({*_parked_types, *declared, "other"}, 0)
    for event_type, number in counts.items():
        label = event_type if event_type in declared else "other"
        totals[label] = totals.get(label, 0) + number
    for label, number in totals.items():
        _instruments["parked"].labels(label).set(number)
        # A counter, so `increase()` is above zero for as long as any wait.
        _instruments["seen"].labels(label).inc(number)
        _parked_types.add(label)


__all__ = [
    "cycle_failed",
    "dead_lettered",
    "enable_relay_metrics",
    "install_relay_metrics",
    "oldest_pending",
    "parked",
    "polled",
    "relay_metrics_enabled",
    "relay_metrics_installed",
    "relay_pass",
    "uninstall_relay_metrics",
]

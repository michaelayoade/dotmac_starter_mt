"""Database transaction time and pool use, from SQLAlchemy's own events.

Transaction spans are recorded in web processes only: the alerts on them have no
job filter, and a long job is normal. Pool gauges add up over processes.

Nothing is measured inside a checkout or checkin. The pools' numbers are read
when the metrics are asked for and, where several processes share them, by a
thread in each process. No listener raises.
"""

from __future__ import annotations

import os
import threading
import time
import weakref
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from dotmac_kernel.monitoring.metrics import (
    failed,
    metric,
    register_sampler,
    sample,
)
from dotmac_kernel.monitoring.settings import MonitoringSettings

SPAN_BUCKETS = (0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 45, 60, 90, 120)
_STARTED = "dotmac_monitoring_span"

_slow_after = 30.0
#: Weak: an engine that is dropped is freed with its connections.
_pools: weakref.WeakSet[Any] = weakref.WeakSet()
#: Around adding to the set and copying it: a set cannot change while it is read.
_lock = threading.Lock()
#: How often a process of several writes its pools' numbers.
_SAMPLE_SECONDS = 5.0
_sampling_process = 0
_stop = threading.Event()
_listeners: list[tuple[Any, str, Any]] = []


def _spans() -> tuple[Any, Any]:
    return (
        metric(
            "Histogram",
            "database_transaction_span_seconds",
            "Time a database transaction stays open",
            (),
            buckets=SPAN_BUCKETS,
        ),
        metric(
            "Counter",
            "database_transaction_spans_slow_total",
            "Transactions open longer than the limit",
            (),
        ),
    )


def _began(session: Session, transaction: Any) -> None:
    try:
        if transaction.parent is None:
            session.info[_STARTED] = time.perf_counter()
    except Exception as error:
        failed(error)


def _ended(session: Session, transaction: Any) -> None:
    try:
        if transaction.parent is not None:
            return
        started = session.info.pop(_STARTED, None)
        if started is None:
            return
        seconds = time.perf_counter() - started
        spans, slow = _spans()
        spans.observe(seconds)
        if seconds >= _slow_after:
            slow.inc()
    except Exception as error:
        failed(error)


def _gauge(name: str, documentation: str) -> Any:
    return metric("Gauge", name, documentation, (), multiprocess_mode="livesum")


def instrument_pool(pool: Any) -> None:
    """Remember a pool for the pool gauges, without keeping it alive."""
    if isinstance(pool, QueuePool):
        with _lock:
            _pools.add(pool)


def _read_pools() -> None:
    """Summed over the pools still alive: a dropped or disposed one stops counting."""
    with _lock:
        live = list(_pools)
    _gauge("sqlalchemy_pool_size", "Configured pool size").set(
        sum(pool.size() for pool in live)
    )
    _gauge("sqlalchemy_pool_checked_out", "Connections checked out").set(
        sum(pool.checkedout() for pool in live)
    )
    _gauge("sqlalchemy_pool_overflow", "Connections over the pool size").set(
        sum(max(pool.overflow(), 0) for pool in live)
    )


def _keep_sampling(stop: threading.Event) -> None:
    while not stop.wait(_SAMPLE_SECONDS):
        sample()


def _sample_in_this_process() -> None:
    """A thread per process, started at its first connection (so after a fork)."""
    global _sampling_process
    if not os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        return
    with _lock:
        if _sampling_process == os.getpid():
            return
        _sampling_process = os.getpid()
    threading.Thread(
        target=_keep_sampling, args=(_stop,), name="pool-metrics", daemon=True
    ).start()


def _connected(connection: Any, *_: object) -> None:
    try:
        instrument_pool(connection.engine.pool)
        _sample_in_this_process()
    except Exception as error:
        failed(error)


def install_database_metrics(settings: MonitoringSettings, component: str) -> None:
    """Measure every engine that connects and, in a web process, every
    transaction. Safe to repeat."""
    global _slow_after, _stop
    _slow_after = settings.slow_transaction_seconds
    register_sampler(_read_pools)
    if _listeners:
        return
    _stop = threading.Event()
    # On the classes, so nothing is hung on any one engine or pool.
    wanted: list[tuple[Any, str, Any]] = [(Engine, "engine_connect", _connected)]
    if component == "web":
        _spans()
        wanted += [
            (Session, "after_transaction_create", _began),
            (Session, "after_transaction_end", _ended),
        ]
    for target, name, listener in wanted:
        event.listen(target, name, listener)
        _listeners.append((target, name, listener))


def uninstall_database_metrics() -> None:
    global _sampling_process
    for target, name, listener in _listeners:
        event.remove(target, name, listener)
    _listeners.clear()
    _stop.set()
    _sampling_process = 0
    with _lock:
        _pools.clear()


__all__ = [
    "SPAN_BUCKETS",
    "install_database_metrics",
    "instrument_pool",
    "uninstall_database_metrics",
]

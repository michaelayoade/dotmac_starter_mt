"""Calls the app makes to outside providers: who was called and how it ended.

Never an address. Every call does nothing until monitoring with metrics is set up.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_PREFIX = "integration_request"
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_enabled = False


def enable_outbound_metrics(on: bool = True) -> None:
    global _enabled
    _enabled = on


def _label(value: str) -> str:
    """A short name. Anything that could be an address or free text is `other`."""
    return value if _NAME.fullmatch(value) else "other"


def record_outbound_call(provider: str, status: str, seconds: float) -> None:
    if not _enabled:
        return
    from dotmac_kernel.monitoring.metrics import metric

    labels = ("provider", "status")
    requests: Any = metric(
        "Counter", f"{_PREFIX}s_total", "Calls to outside providers", labels
    )
    duration: Any = metric(
        "Histogram",
        f"{_PREFIX}_duration_seconds",
        "Time a call to an outside provider takes",
        labels,
    )
    values = (_label(provider), _label(status))
    requests.labels(*values).inc()
    duration.labels(*values).observe(max(seconds, 0.0))


@contextmanager
def outbound_call(provider: str) -> Iterator[None]:
    """Count the call made inside: `succeeded`, or `raised`."""
    started = time.perf_counter()
    status = "raised"
    try:
        yield
        status = "succeeded"
    finally:
        record_outbound_call(provider, status, time.perf_counter() - started)


__all__ = ["enable_outbound_metrics", "outbound_call", "record_outbound_call"]

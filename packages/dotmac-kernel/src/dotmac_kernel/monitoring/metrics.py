"""Metrics: one registry, the shared names, and the build information.

`prometheus-client` is an optional extra. Nothing here imports it until a metric
is used, so an app with metrics off never needs it.

With `PROMETHEUS_MULTIPROC_DIR` set, the values of all worker processes are
served together. Without it, several web processes each serve their own numbers,
whichever answers. A collector of an app's own must be given to
`register_collector`: the multi-process registry is not the default one, and it
reads each collector once per scrape.

Measuring never changes or breaks what it measures: a metric call that fails,
making the metric included, is counted in `monitoring_metric_errors_total`,
logged once and forgotten.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from dotmac_kernel.config import SettingsError
from dotmac_kernel.monitoring.redaction import is_sensitive_name

_MULTIPROCESS = "PROMETHEUS_MULTIPROC_DIR"
_metrics: dict[str, Any] = {}
_collectors: list[Any] = []


def prometheus() -> Any:
    if os.environ.get(_MULTIPROCESS) == "":
        raise SettingsError(f"{_MULTIPROCESS} is empty: name a folder or unset it")
    try:
        import prometheus_client
    except ImportError:
        raise SettingsError(
            "MONITORING_METRICS_ENABLED is on but prometheus-client is not "
            "installed (extra: dotmac-kernel[metrics])"
        ) from None
    return prometheus_client


def _multiprocess() -> bool:
    return bool(os.environ.get(_MULTIPROCESS))


_failures = 0


def failed(error: BaseException) -> None:
    """Count a measurement that failed. Never raises."""
    global _failures
    _failures += 1
    try:
        if _failures == 1:
            # The type only: the text of an error can carry anything.
            logging.getLogger("dotmac.monitoring").error(
                "measuring failed: %s", type(error).__name__
            )
        counter = _metrics.get(_ERRORS)
        if counter is None:
            counter = _metrics[_ERRORS] = _Safe(
                prometheus().Counter(_ERRORS, "Measurements that failed")
            )
        inner = counter.inner
        if inner is not None:
            inner.inc()
    except Exception:  # noqa: S110 - the counter of failures has nowhere to go
        pass


def failure_count() -> int:
    return _failures


_ERRORS = "monitoring_metric_errors_total"


class _Safe:
    """A metric whose calls cannot raise. Without an `inner` they do nothing."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        try:
            if self.inner is not None:
                return getattr(self.inner, method)(*args, **kwargs)
        except Exception as error:
            failed(error)
        return None

    def inc(self, *args: Any, **kwargs: Any) -> None:
        self._call("inc", *args, **kwargs)

    def dec(self, *args: Any, **kwargs: Any) -> None:
        self._call("dec", *args, **kwargs)

    def set(self, *args: Any, **kwargs: Any) -> None:
        self._call("set", *args, **kwargs)

    def observe(self, *args: Any, **kwargs: Any) -> None:
        self._call("observe", *args, **kwargs)

    def labels(self, *args: Any, **kwargs: Any) -> _Safe:
        return _Safe(self._call("labels", *args, **kwargs))

    @contextmanager
    def time(self) -> Iterator[None]:
        started = time.perf_counter()
        try:
            yield
        finally:
            self.observe(time.perf_counter() - started)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


_samplers: list[Callable[[], None]] = []


def register_sampler(sampler: Callable[[], None]) -> None:
    """Called when the numbers are asked for, to set gauges read from elsewhere."""
    if sampler not in _samplers:
        _samplers.append(sampler)


def sample() -> None:
    for sampler in list(_samplers):
        try:
            sampler()
        except Exception as error:
            failed(error)


def metric(
    kind: str, name: str, documentation: str, labels: tuple[str, ...], **options: Any
) -> Any:
    """A counter, histogram or gauge, made once per process. Label values must
    come from closed sets: never a tenant, a person, an address or a raw path.
    A gauge must state how the values of several processes combine."""
    for label in labels:
        if label.endswith("_id") or is_sensitive_name(label):
            raise ValueError(f"{label!r} cannot be a metric label")
    if kind == "Gauge" and "multiprocess_mode" not in options:
        raise ValueError(f"gauge {name!r} states no multiprocess_mode")
    if name not in _metrics:
        try:
            made = getattr(prometheus(), kind)(name, documentation, labels, **options)
        except Exception as error:
            # The name may be an app's own already: nothing is measured under it.
            failed(error)
            made = None
        _metrics[name] = _Safe(made)
    return _metrics[name]


_tenant_cap = 0
_tenants: set[str] = set()


def set_tenant_label_limit(limit: int) -> None:
    global _tenant_cap
    _tenant_cap = limit
    _tenants.clear()


def tenant_label_names() -> tuple[str, ...]:
    """Add to a module metric's labels. Empty unless this deployment asks for
    tenant labels."""
    return ("tenant",) if _tenant_cap else ()


def tenant_label_values(tenant_id: object) -> tuple[str, ...]:
    """The values that go with `tenant_label_names`: the organisation's id for
    the first ones seen up to the limit, `other` after that."""
    if not _tenant_cap:
        return ()
    value = str(tenant_id)
    if value not in _tenants:
        if len(_tenants) >= _tenant_cap:
            return ("other",)
        _tenants.add(value)
    return (value,)


class _Collectors:
    """The apps' own collectors, each on its own: one that fails is reported as
    down and the rest of the scrape is served."""

    def describe(self) -> list[Any]:
        return []

    def collect(self) -> Any:
        from prometheus_client.core import GaugeMetricFamily

        up = GaugeMetricFamily(
            "monitoring_collector_up",
            "1 when the collector answered this scrape",
            labels=["collector"],
        )
        for collector in list(_collectors):
            name = type(collector).__name__
            try:
                families = list(collector.collect())
            except Exception:
                logging.getLogger("dotmac.monitoring").exception("collector failed")
                up.add_metric([name], 0)
                continue
            yield from families
            up.add_metric([name], 1)
        if _collectors:
            yield up


_guard = _Collectors()
_guard_registered = False


def register_collector(collector: Any) -> None:
    global _guard_registered
    if collector not in _collectors:
        _collectors.append(collector)
    if not _multiprocess() and not _guard_registered:
        prometheus().REGISTRY.register(_guard)
        _guard_registered = True


def unregister_collector(collector: Any) -> None:
    if collector in _collectors:
        _collectors.remove(collector)


def clear_stale_files() -> None:
    """At the start of a container, before any worker: remove the metric files
    of processes of an earlier start. Without it their gauges stay and their
    files pile up. Each container needs its own folder."""
    folder = os.environ.get(_MULTIPROCESS)
    if not folder:
        return
    own = str(os.getpid())
    for path in Path(folder).glob("*.db"):
        if path.stem.rsplit("_", 1)[-1] != own:
            path.unlink(missing_ok=True)


def set_build_info(
    app: str, component: str, version: str, revision: str, environment: str
) -> None:
    metric(
        "Gauge",
        "app_build_info",
        "What is running",
        ("app", "component", "version", "revision", "environment"),
        multiprocess_mode="max",
    ).labels(app, component, version, revision, environment).set(1)


def render() -> tuple[bytes, str]:
    """The scrape body and its content type."""
    client = prometheus()
    sample()
    registry = client.REGISTRY
    if _multiprocess():
        from prometheus_client import multiprocess

        registry = client.CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        registry.register(_Collectors())
    return client.generate_latest(registry), client.CONTENT_TYPE_LATEST


__all__ = [
    "clear_stale_files",
    "failed",
    "failure_count",
    "metric",
    "prometheus",
    "register_collector",
    "register_sampler",
    "render",
    "sample",
    "set_build_info",
    "set_tenant_label_limit",
    "tenant_label_names",
    "tenant_label_values",
    "unregister_collector",
]

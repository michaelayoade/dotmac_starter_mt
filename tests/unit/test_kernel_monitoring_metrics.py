"""Kernel monitoring M2: metrics, the endpoint, health and build information.

The token and the secrets below are invented.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from types import SimpleNamespace

import httpx
import pytest
from dotmac_kernel.config import SettingsError
from dotmac_kernel.middleware.tenant import TenantResolverMiddleware
from dotmac_kernel.monitoring import (
    MonitoringSettings,
    register_check,
    setup_monitoring,
    unregister_check,
)
from dotmac_kernel.monitoring.screen import monitoring_values
from dotmac_kernel.public_probes import PublicProbe
from fastapi import FastAPI

from tests.unit.log_wait import written

prometheus_client = pytest.importorskip("prometheus_client")

TOKEN = "scrape-" + "token-0123456789"
SECRET = "Sunny-" + "Lagos-88"
BEARER = {"authorization": f"Bearer {TOKEN}"}


def _settings(**values: object) -> MonitoringSettings:
    values.setdefault("required_checks", "")
    return MonitoringSettings(service_name="svc", **values)  # type: ignore[arg-type]


def _app(**values: object) -> FastAPI:
    app = FastAPI()

    @app.get("/item/{item}")
    def item(item: str) -> dict[str, str]:
        return {}

    @app.get("/broken")
    def broken() -> None:
        raise ValueError(SECRET)

    setup_monitoring(app, _settings(**values))
    return app


def _get(
    app: FastAPI,
    *paths: str,
    client: str = "127.0.0.1",
    headers: dict[str, str] | None = None,
) -> list[httpx.Response]:
    async def run() -> list[httpx.Response]:
        transport = httpx.ASGITransport(
            app=app, client=(client, 4000), raise_app_exceptions=False
        )
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1"
        ) as c:
            return [await c.get(path, headers=headers) for path in paths]

    return asyncio.run(run())


def _value(name: str, **labels: str) -> float:
    return prometheus_client.REGISTRY.get_sample_value(name, labels) or 0.0


@pytest.fixture
def check() -> Iterator[list[str]]:
    names: list[str] = []
    yield names
    for name in names:
        unregister_check(name)


def test_nothing_is_added_while_metrics_are_off():
    app = _app()
    assert _get(app, "/metrics")[0].status_code == 404
    assert _get(app, "/health/live")[0].json() == {"status": "ok"}


def test_requests_are_counted_by_route_template():
    app = _app(metrics_enabled=True, unmeasured_paths="/health/live")
    served = {"method": "GET", "path": "/item/{item}", "status": "200"}
    unknown = {"method": "GET", "path": "<unmatched>", "status": "404"}
    broken = {"method": "GET", "path": "/broken", "status": "500"}
    before = [
        _value("http_requests_total", **served),
        _value("http_requests_total", **unknown),
        _value("http_request_errors_total", **broken),
        _value("http_request_duration_seconds_count", **served),
    ]
    _get(app, f"/item/{SECRET}", f"/nowhere/{SECRET}", "/broken", "/health/live")
    after = [
        _value("http_requests_total", **served),
        _value("http_requests_total", **unknown),
        _value("http_request_errors_total", **broken),
        _value("http_request_duration_seconds_count", **served),
    ]
    assert [b - a for a, b in zip(before, after, strict=True)] == [1, 1, 1, 1]
    body = _get(app, "/metrics")[0].text
    assert SECRET not in body and "/health/live" not in body
    assert (
        'app_build_info{app="svc",component="web",environment="unknown",'
        'revision="unknown",version="unknown"} 1.0' in body
    )


def test_the_endpoint_needs_its_token_and_says_nothing_otherwise():
    app = _app(metrics_enabled=True, metrics_token=TOKEN)
    for headers in (None, {"authorization": "Bearer " + "x" * 24}, {"x": "y"}):
        (answer,) = _get(app, "/metrics", headers=headers)
        assert (answer.status_code, answer.text) == (404, "Not Found")
    (answer,) = _get(app, "/metrics", client="192.0.2.9", headers=BEARER)
    assert answer.status_code == 200 and "app_build_info" in answer.text
    assert TOKEN not in answer.text


def test_without_a_token_only_a_direct_loopback_connection_is_answered():
    app = _app(metrics_enabled=True)
    assert _get(app, "/metrics")[0].status_code == 200
    assert _get(app, "/metrics", client="::1")[0].status_code == 200
    assert _get(app, "/metrics", client="192.0.2.9")[0].status_code == 404
    forwarded = {"x-forwarded-for": "192.0.2.9"}
    assert _get(app, "/metrics", headers=forwarded)[0].status_code == 404


def test_open_access_is_a_named_setting_and_is_warned(capsys):
    app = _app(metrics_enabled=True, metrics_open=True)
    written()
    assert "open to anyone" in capsys.readouterr().out
    assert _get(app, "/metrics", client="192.0.2.9")[0].status_code == 200


def test_a_short_token_is_refused_without_repeating_it(monkeypatch):
    monkeypatch.setenv("MONITORING_METRICS_TOKEN", SECRET)
    monkeypatch.setenv("MONITORING_SERVICE_NAME", "svc")
    with pytest.raises(SettingsError, match="METRICS_TOKEN") as caught:
        MonitoringSettings.load()
    assert SECRET not in str(caught.value)


def test_the_token_is_never_shown():
    settings = _settings(metrics_token=TOKEN)
    assert TOKEN not in repr(settings)
    assert TOKEN not in str(monitoring_values(settings))


def test_an_app_that_has_the_path_already_is_refused():
    app = FastAPI()

    @app.get("/health/ready")
    def own() -> dict[str, str]:
        return {}

    with pytest.raises(RuntimeError, match="MONITORING_HEALTH_ENABLED"):
        setup_monitoring(app, _settings())
    setup_monitoring(app, _settings(health_enabled=False))


def test_a_probe_says_only_ok_or_failed(check):
    def failing() -> bool:
        raise ConnectionError(SECRET)

    register_check("storage", failing)
    check.append("storage")
    for required, status in (("", 200), ("storage", 503), ("unknown", 503)):
        app = _app(required_checks=required, metrics_token=TOKEN)
        for headers in (None, BEARER):
            (ready,) = _get(app, "/health/ready", headers=headers)
            assert ready.status_code == status
            assert ready.json() == {"status": "ok" if status == 200 else "failed"}
        assert _get(app, "/health/live")[0].json() == {"status": "ok"}


def test_a_hung_check_has_a_time_limit_and_is_not_started_twice(check):
    release = threading.Event()
    started: list[int] = []

    def hung() -> bool:
        started.append(1)
        return release.wait(10)

    register_check("hung", hung)
    check.append("hung")
    app = _app(required_checks="hung", check_timeout_seconds=0.05)
    try:
        first, second = _get(app, "/health/ready", "/health/ready")
        assert (first.status_code, second.status_code) == (503, 503)
        assert started == [1]
    finally:
        release.set()


def test_a_module_declares_its_own_probe_with_a_reason():
    probe = PublicProbe("/health/thing", "the load balancer asks", lambda: False)
    manifest = SimpleNamespace(code="thing", public_probes=(probe,))
    app = FastAPI()
    app.state.module_registry = SimpleNamespace(startup_order=lambda: (manifest,))
    app.state.module_inventory = (SimpleNamespace(code="thing", enabled=True),)
    setup_monitoring(app, _settings())
    (answer,) = _get(app, "/health/thing")
    assert (answer.status_code, answer.json()) == (503, {"status": "failed"})
    for path, reason in (("/thing", "x"), ("/health/{x}", "x"), ("/health/x", " ")):
        with pytest.raises(ValueError, match="probe"):
            PublicProbe(path, reason, lambda: True)


def test_the_database_check_is_required_by_default():
    assert MonitoringSettings(service_name="svc").required_check_set == {"database"}


def test_the_tenant_resolver_lets_the_installed_paths_through(monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(TenantResolverMiddleware, "_resolve", lambda self, host: None)
    app.add_middleware(TenantResolverMiddleware)
    setup_monitoring(app, _settings(metrics_enabled=True))
    live, metrics, other = _get(app, "/health/live", "/metrics", "/elsewhere")
    assert (live.status_code, metrics.status_code) == (200, 200)
    assert other.status_code == 404


def test_the_start_up_line_carries_the_release(capsys):
    setup_monitoring(
        None,
        _settings(version="1.2.3", revision="abc1234", environment="staging"),
        "worker",
    )
    written()
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["message"] == "monitoring started"
    assert (line["version"], line["revision"], line["environment"]) == (
        "1.2.3",
        "abc1234",
        "staging",
    )


def test_a_missing_extra_stops_the_start_and_off_never_imports_it():
    code = """
import sys
sys.modules["prometheus_client"] = None
from dotmac_kernel.config import SettingsError
from dotmac_kernel.monitoring import MonitoringSettings, setup_monitoring
from fastapi import FastAPI
setup_monitoring(FastAPI(), MonitoringSettings(service_name="svc"))
try:
    setup_monitoring(
        FastAPI(), MonitoringSettings(service_name="svc", metrics_enabled=True)
    )
except SettingsError:
    print("refused")
"""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == "refused"


def test_processes_are_added_together_and_collectors_are_served(tmp_path):
    code = """
from prometheus_client.core import GaugeMetricFamily
from dotmac_kernel.monitoring import metrics

class Snapshot:
    def collect(self):
        yield GaugeMetricFamily("observability_state", "s", value=7)

metrics.register_collector(Snapshot())
counter = metrics.metric("Counter", "jobs_total", "jobs", ())
counter.inc()
import os
if os.fork() == 0:
    counter.inc()
    os._exit(0)
os.wait()
print(metrics.render()[0].decode())
"""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        env={
            **os.environ,
            "PROMETHEUS_MULTIPROC_DIR": str(tmp_path),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert "jobs_total 2.0" in done.stdout
    assert "observability_state 7.0" in done.stdout

"""Error reports and traces: off by default, and nothing personal in what leaves.

The addresses and secrets below are invented.
"""

from __future__ import annotations

import json
import sys

import pytest
from dotmac_kernel.config import SettingsError
from dotmac_kernel.monitoring import MonitoringSettings, setup_monitoring
from dotmac_kernel.monitoring.context import bind_context
from dotmac_kernel.monitoring.errors import scrub_event
from dotmac_kernel.monitoring.screen import monitoring_values
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

SECRET = "Sunny-" + "Lagos-88"
DSN = "http://" + "key@127.0.0.1:9/1"


def _settings(**values: object) -> MonitoringSettings:
    values.setdefault("required_checks", "")
    return MonitoringSettings(service_name="svc", **values)  # type: ignore[arg-type]


def _event() -> dict:
    frame = {"filename": "a.py", "function": "pay", "lineno": 3}
    return {
        "event_id": "e1",
        "level": "error",
        "request": {"data": SECRET, "cookies": SECRET},
        "breadcrumbs": [{"message": SECRET}],
        "extra": {"password": SECRET},
        "user": {"email": "ada@example.com"},
        "exception": {
            "values": [
                {
                    "type": "ValueError",
                    "value": f"password={SECRET}",
                    "stacktrace": {"frames": [{**frame, "vars": {"password": SECRET}}]},
                }
            ]
        },
    }


def test_neither_is_on_unless_set(monkeypatch):
    for name in ("sentry_sdk", "opentelemetry", "opentelemetry.sdk.resources"):
        monkeypatch.setitem(sys.modules, name, None)

    setup_monitoring(None, _settings(), component="worker")


def test_switched_on_without_its_package_stops_the_start(monkeypatch):
    monkeypatch.setitem(sys.modules, "opentelemetry", None)

    with pytest.raises(SettingsError, match="missing"):
        setup_monitoring(None, _settings(tracing_enabled=True), component="worker")


@pytest.mark.parametrize("messages", [False, True])
def test_a_report_holds_the_places_and_no_values(messages):
    settings = _settings(log_exception_messages=messages)

    with bind_context(request_id="req-1"):
        report = scrub_event(_event(), settings, "web")

    assert report is not None
    assert SECRET not in str(report) and "ada@example.com" not in str(report)
    value = report["exception"]["values"][0]
    assert value["type"] == "ValueError"
    assert value["stacktrace"]["frames"][0]["function"] == "pay"
    assert report["tags"]["request_id"] == "req-1"
    assert scrub_event({"message": SECRET}, settings, "web") is None


def _address_file(tmp_path, address: str) -> str:
    path = tmp_path / "error-reports.json"
    path.write_text(json.dumps({"address": address, "key": "key"}))
    return str(path)


def test_an_exception_is_reported_through_the_real_client(tmp_path):
    sentry_sdk = pytest.importorskip("sentry_sdk")
    given = _address_file(tmp_path, "https://errors.example.com/1")
    setup_monitoring(None, _settings(errors_address_file=given), component="worker")
    sent: list[str] = []
    transport = sentry_sdk.get_client().transport
    transport.capture_envelope = lambda envelope: sent.append(
        envelope.serialize().decode()
    )

    try:
        password = SECRET
        raise ValueError(f"password={password}")
    except ValueError as error:
        sentry_sdk.capture_exception(error)

    assert len(sent) == 1
    assert "ValueError" in sent[0] and SECRET not in sent[0]


def test_a_bad_address_does_not_stop_the_start(tmp_path, caplog):
    given = _address_file(tmp_path, SECRET)

    setup_monitoring(None, _settings(errors_address_file=given), component="worker")

    assert SECRET not in caplog.text


def test_the_screen_never_shows_the_addresses():
    shown = str(monitoring_values(_settings(tracing_endpoint=DSN)))

    assert "key@" not in shown


@pytest.fixture()
def spans(monkeypatch):
    pytest.importorskip("opentelemetry.sdk")
    from dotmac_kernel.monitoring import tracing
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    monkeypatch.setattr(tracing, "_exporter", lambda settings, otel: exporter)
    return exporter


def test_a_statement_leaves_as_a_fingerprint(spans):
    from dotmac_kernel.monitoring.tracing import flush

    setup_monitoring(None, _settings(tracing_enabled=True), component="worker")
    engine = create_engine("sqlite://")

    with bind_context(tenant_id="4b0f6f0e-0000-4000-8000-000000000001"):
        with engine.connect() as connection:
            connection.execute(text("select :p"), {"p": SECRET})
    with pytest.raises(OperationalError), engine.connect() as connection:
        connection.execute(text("select * from nowhere_at_all"))
    flush()

    found = spans.get_finished_spans()
    assert [span.name for span in found] == ["SELECT", "SELECT"]
    assert found[0].attributes["tenant_id"].startswith("4b0f")
    assert found[0].attributes["db.statement_fingerprint"]
    told = "".join(s.to_json() for s in found)
    assert SECRET not in told and "nowhere_at_all" not in told


def test_a_request_is_traced_by_its_route(spans):
    from dotmac_kernel.monitoring.tracing import flush
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    setup_monitoring(app, _settings(tracing_enabled=True))

    @app.get("/people/{person}")
    def person(person: str) -> None:
        raise ValueError(f"password={SECRET}")

    client = TestClient(app, raise_server_exceptions=False)
    client.get(f"/people/{SECRET}?token={SECRET}")
    client.get("/health/live")
    flush()

    found = spans.get_finished_spans()
    told = "".join(s.to_json() for s in found)
    assert "/people/{person}" in told
    assert SECRET not in told
    assert "health" not in told


def test_a_job_is_traced(spans):
    celery = pytest.importorskip("celery")
    from dotmac_kernel.monitoring.tracing import flush

    app = celery.Celery("t", broker="memory://")

    @app.task(name="billing.close_period")
    def close(secret: str) -> None:
        pass

    setup_monitoring(None, _settings(tracing_enabled=True), component="worker")
    close.apply(args=(SECRET,))
    flush()

    told = "".join(s.to_json() for s in spans.get_finished_spans())
    assert "billing.close_period" in told and SECRET not in told


def test_an_unreachable_collector_does_not_stop_anything():
    pytest.importorskip("opentelemetry.sdk")
    settings = _settings(
        tracing_enabled=True, tracing_endpoint="http://127.0.0.1:9/v1/traces"
    )

    setup_monitoring(None, settings, component="worker")
    with create_engine("sqlite://").connect() as connection:
        connection.execute(text("select 1"))

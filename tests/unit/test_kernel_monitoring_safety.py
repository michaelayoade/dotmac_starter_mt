"""Measuring never changes or breaks what it measures; figures a job worker of
several processes writes can fall again."""

from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
from dotmac_kernel.messaging import worker
from dotmac_kernel.monitoring import (
    MonitoringSettings,
    database,
    events,
    setup_monitoring,
    workers,
)
from dotmac_kernel.monitoring.metrics import failure_count, metric, render
from dotmac_kernel.testing.stand_ins import stand_in
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

pytest.importorskip("prometheus_client")


def _settings(**values: object) -> MonitoringSettings:
    values.setdefault("required_checks", "")
    return MonitoringSettings(service_name="svc", metrics_enabled=True, **values)  # type: ignore[arg-type]


def _engine(path):
    return create_engine(
        f"sqlite:///{path}",
        poolclass=QueuePool,
        pool_size=2,
        max_overflow=0,
        pool_timeout=1,
    )


def _relay_arguments() -> dict:
    return {
        "dispatcher_db": SimpleNamespace(commit=lambda: None),
        "tenant_session_factory": lambda: None,
        "transport": worker.LoggingTransport(),
        "worker_id": "w",
    }


def _every_metric_call_raises(monkeypatch) -> None:
    from prometheus_client import Counter, Gauge, Histogram
    from prometheus_client.metrics import MetricWrapperBase

    def fail(*_: object, **__: object) -> None:
        raise RuntimeError("metric broke")

    monkeypatch.setattr(MetricWrapperBase, "labels", fail)
    for kind, methods in (
        (Counter, ("inc",)),
        (Gauge, ("set", "inc", "dec")),
        (Histogram, ("observe",)),
    ):
        for name in methods:
            monkeypatch.setattr(kind, name, fail)


def test_when_every_metric_call_raises_nothing_else_notices(tmp_path, monkeypatch):
    celery = pytest.importorskip("celery")
    app = FastAPI()

    @app.get("/fine")
    def fine() -> dict:
        return {"ok": True}

    jobs = celery.Celery("t", broker="memory://")
    ran: list[int] = []

    @jobs.task(name="billing.close_period")
    def close() -> int:
        ran.append(1)
        return 7

    setup_monitoring(app, _settings(), component="web")
    engine = _engine(tmp_path / "db")
    monkeypatch.setattr(
        worker, "claim_batch", stand_in(worker.claim_batch, lambda db, **_: [])
    )
    before = failure_count()
    _every_metric_call_raises(monkeypatch)

    assert TestClient(app).get("/fine").status_code == 200
    assert close.apply().get() == 7 and ran == [1]
    for _ in range(10):
        with Session(engine) as db:
            assert db.execute(text("select 1")).scalar() == 1
            db.commit()
    assert engine.pool.checkedout() == 0
    assert worker.run_once(**_relay_arguments()) == 0
    events.dead_lettered()
    events.parked({"a.b": 2}, {"a.b"})
    events.oldest_pending(5)
    workers._ready(sender=SimpleNamespace(app=SimpleNamespace(tasks=["x.y"])))
    render()
    assert failure_count() > before


def test_a_pool_that_cannot_be_noted_still_connects(tmp_path, monkeypatch):
    setup_monitoring(None, _settings())
    engine = _engine(tmp_path / "db")

    def fail(pool: object) -> None:
        raise RuntimeError("set changed size during iteration")

    monkeypatch.setattr(database, "instrument_pool", fail)
    for _ in range(5):
        engine.connect().close()

    assert engine.pool.checkedout() == 0


def test_nothing_is_measured_inside_a_checkout(tmp_path, monkeypatch):
    setup_monitoring(None, _settings(), component="worker")
    engine = _engine(tmp_path / "db")
    engine.connect().close()
    asked: list[str] = []
    monkeypatch.setattr(
        database, "metric", lambda kind, name, *a, **k: asked.append(name)
    )

    engine.pool.connect().close()

    assert asked == []


def test_a_name_an_app_already_owns_is_left_to_the_app():
    from prometheus_client import REGISTRY, Counter

    setup_monitoring(None, _settings())
    own = Counter("apps_own_requests_total", "the app's", ("provider",))
    try:
        ours = metric("Counter", "apps_own_requests_total", "ours", ("provider",))
        ours.labels("x").inc()
    finally:
        REGISTRY.unregister(own)


def test_every_declared_job_starts_at_zero():
    setup_monitoring(None, _settings(), component="worker")
    app = SimpleNamespace(tasks={"payroll.draft": None, "celery.chord": None})

    workers._ready(sender=SimpleNamespace(app=app))

    page = render()[0].decode()
    for status in ("success", "failure"):
        line = f'job_runs_total{{status="{status}",task="payroll.draft"}} 0.0'
        assert line in page
    assert 'task="celery.chord"' not in page


_PRELUDE = """
from dotmac_kernel.monitoring import MonitoringSettings, database, setup_monitoring
from dotmac_kernel.monitoring import events
from dotmac_kernel.monitoring.metrics import render
database._SAMPLE_SECONDS = 0.05
setup_monitoring(None, MonitoringSettings(service_name="svc", required_checks="",
                 metrics_enabled=True), component="worker")
"""


def _process(folder, code: str) -> str:
    env = dict(os.environ, PROMETHEUS_MULTIPROC_DIR=str(folder))
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    done = subprocess.run(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", _PRELUDE + code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return done.stdout


def test_a_cleared_backlog_falls_again_across_job_processes(tmp_path):
    _process(
        tmp_path, 'events.oldest_pending(4000); events.parked({"a.b": 3}, {"a.b"})'
    )
    _process(tmp_path, 'events.oldest_pending(0); events.parked({}, {"a.b"})')

    page = _process(tmp_path, "print(render()[0].decode())")

    assert "outbox_relay_oldest_pending_age_seconds 0.0" in page
    assert 'outbox_relay_parked_events{event_type="a.b"} 0.0' in page


def test_a_process_of_several_writes_its_pool_numbers_itself(tmp_path):
    page = _process(
        tmp_path,
        f"""
import time
from sqlalchemy import create_engine
from sqlalchemy.pool import QueuePool
engine = create_engine("sqlite:///{tmp_path}/db", poolclass=QueuePool)
held = engine.connect()
time.sleep(0.5)
from prometheus_client import CollectorRegistry, generate_latest, multiprocess
registry = CollectorRegistry()
multiprocess.MultiProcessCollector(registry)
print(generate_latest(registry).decode())
""",
    )

    assert "sqlalchemy_pool_checked_out 1.0" in page

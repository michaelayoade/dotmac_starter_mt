"""Jobs, the worker's port, the database, the relay's numbers.

The tokens below are invented.
"""

from __future__ import annotations

import gc
import io
import json
import logging
import sys
import time
import weakref
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from dotmac_kernel.messaging.relay import (
    RelayPolicy,
    record_dead_letter,
    record_deferral,
    record_failure,
)
from dotmac_kernel.monitoring import (
    MonitoringSettings,
    events,
    setup_monitoring,
    workers,
    writer,
)
from dotmac_kernel.monitoring.metrics import render, tenant_label_names
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from tests.unit.log_wait import written

TOKEN = "scrape-" + "token-0123456789"
SECRET = "Sunny-" + "Lagos-88"


def _settings(**values: object) -> MonitoringSettings:
    values.setdefault("required_checks", "")
    values.setdefault("metrics_enabled", True)
    return MonitoringSettings(service_name="svc", **values)  # type: ignore[arg-type]


def _value(sample: str) -> float:
    for line in render()[0].decode().splitlines():
        name, _, value = line.rpartition(" ")
        if name == sample:
            return float(value)
    return 0.0


def test_a_job_is_counted_and_timed_and_its_lines_say_which():
    celery = pytest.importorskip("celery")
    app = celery.Celery("t", broker="memory://")
    seen: list[dict] = []

    @app.task(name="billing.close_period")
    def close() -> None:
        from dotmac_kernel.monitoring.context import current_context

        seen.append(current_context())

    @app.task(name="billing.fails")
    def fails() -> None:
        raise ValueError("boom")

    setup_monitoring(None, _settings(), component="worker")
    done = 'job_runs_total{status="success",task="billing.close_period"}'
    failed = 'job_runs_total{status="failure",task="billing.fails"}'
    before, failures = _value(done), _value(failed)
    close.apply(headers={workers.HEADER: "req-123"})
    fails.apply()

    assert _value(done) == before + 1
    assert _value(failed) == failures + 1
    assert "job_duration_seconds_count" in render()[0].decode()
    assert seen[0]["correlation_id"] == "req-123"
    assert seen[0]["task_name"] == "billing.close_period"

    from dotmac_kernel.monitoring.context import current_context

    assert "task_name" not in current_context()


def test_the_id_of_the_request_travels_with_a_published_job():
    celery = pytest.importorskip("celery")
    from celery.signals import before_task_publish
    from dotmac_kernel.monitoring.context import bind_context

    app = celery.Celery("t", broker="memory://")

    @app.task(name="billing.close_period")
    def close() -> None:
        pass

    carried: list[object] = []

    def note(headers=None, **_):
        carried.append(headers.get(workers.HEADER))

    setup_monitoring(None, _settings(), component="web")
    before_task_publish.connect(note, weak=False)
    try:
        with bind_context(request_id="req-77"):
            close.apply_async()
    finally:
        before_task_publish.disconnect(note)

    assert carried == ["req-77"]


def test_a_worker_opens_no_port_unless_one_is_set():
    setup_monitoring(None, _settings(), component="worker")

    assert workers.serve_metrics(_settings()) is None


def test_the_worker_port_follows_the_rule_of_the_app():
    settings = _settings(worker_metrics_port=0, metrics_token=TOKEN)
    setup_monitoring(None, settings, component="worker")
    port = workers.serve_metrics(settings)
    url = f"http://127.0.0.1:{port}"

    assert httpx.get(f"{url}/metrics").status_code == 404
    bearer = {"Authorization": f"Bearer {TOKEN}"}
    assert httpx.get(f"{url}/other", headers=bearer).status_code == 404
    answer = httpx.get(f"{url}/metrics", headers=bearer)
    assert answer.status_code == 200
    assert "worker_metrics_exporter_up 1.0" in answer.text


def test_a_relay_serves_from_the_start():
    pytest.importorskip("prometheus_client")
    setup_monitoring(None, _settings(worker_metrics_port=0), component="relay")

    assert events.relay_metrics_installed()
    assert workers._server is not None


def test_transactions_are_timed_in_a_web_process():
    engine = create_engine("sqlite://")
    setup_monitoring(None, _settings(slow_transaction_seconds=0.01))
    count = _value("database_transaction_span_seconds_count")
    slow = _value("database_transaction_spans_slow_total")

    with Session(engine) as db:
        db.execute(text("select 1"))
        with db.begin_nested():
            db.execute(text("select 1"))
        time.sleep(0.02)
        db.commit()

    assert _value("database_transaction_span_seconds_count") == count + 1
    assert _value("database_transaction_spans_slow_total") == slow + 1


def test_transactions_are_not_timed_in_a_worker():
    engine = create_engine("sqlite://")
    setup_monitoring(None, _settings(), component="worker")
    count = _value("database_transaction_span_seconds_count")

    with Session(engine) as db:
        db.execute(text("select 1"))
        db.commit()

    assert _value("database_transaction_span_seconds_count") == count


def test_pool_gauges_follow_checkouts(tmp_path):
    setup_monitoring(None, _settings())
    engine = create_engine(
        f"sqlite:///{tmp_path}/db", poolclass=QueuePool, pool_size=1, max_overflow=2
    )
    size = _value("sqlalchemy_pool_size")
    first = engine.connect()
    second = engine.connect()

    assert _value("sqlalchemy_pool_size") == size + 1
    # The first checkout came before the pool was known.
    assert _value("sqlalchemy_pool_checked_out") >= 1
    second.close()
    first.close()
    assert _value("sqlalchemy_pool_checked_out") == 0
    third = engine.connect()
    fourth = engine.connect()
    assert _value("sqlalchemy_pool_checked_out") == 2
    assert _value("sqlalchemy_pool_overflow") == 1
    third.close()
    fourth.close()
    assert _value("sqlalchemy_pool_checked_out") == 0


def test_every_way_of_giving_up_on_an_event_is_counted():
    setup_monitoring(None, _settings(), component="relay")
    db = SimpleNamespace(execute=lambda *a, **k: None)
    policy = RelayPolicy(max_attempts=2, max_deferrals=1)
    sample = "outbox_relay_dead_lettered_total"
    before = _value(sample)
    common = {"event_id": uuid4(), "worker_id": "w"}

    record_failure(db, attempts=0, error="x", policy=policy, **common)
    record_deferral(db, attempts=0, deferrals=0, reason="x", policy=policy, **common)
    assert _value(sample) == before
    record_failure(db, attempts=1, error="x", policy=policy, **common)
    record_deferral(db, attempts=0, deferrals=1, reason="x", policy=policy, **common)
    record_dead_letter(db, attempts=0, error="x", **common)

    assert _value(sample) == before + 3


def test_parked_events_of_unknown_types_share_one_series():
    setup_monitoring(None, _settings(), component="relay")

    events.parked({"a.b": 2, "made.up": 3, "also.made_up": 4}, {"a.b"})

    assert _value('outbox_relay_parked_events{event_type="a.b"}') == 2
    assert _value('outbox_relay_parked_events{event_type="other"}') == 7
    events.parked({}, {"a.b"})
    assert _value('outbox_relay_parked_events{event_type="a.b"}') == 0


def test_an_unhandled_exception_is_counted_by_type():
    import asyncio

    from fastapi import FastAPI

    app = FastAPI()
    setup_monitoring(app, _settings())

    @app.get("/broken")
    def broken() -> None:
        raise KeyError("x")

    sample = 'application_exceptions_total{exception_type="KeyError",surface="http"}'
    before = _value(sample)

    async def run() -> int:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return (await c.get("/broken")).status_code

    assert asyncio.run(run()) == 500
    assert _value(sample) == before + 1


def test_lines_that_could_not_be_written_are_counted(monkeypatch):
    class Broken(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError("gone")

    setup_monitoring(None, _settings())
    monkeypatch.setattr(sys, "stdout", Broken())
    before = _value("loki_logs_dropped_total")

    logging.getLogger("app.x").warning("lost")
    writer.drain()
    written()

    assert _value("loki_logs_dropped_total") == before + 1


def test_tenant_labels_follow_the_setting():
    setup_monitoring(None, _settings())
    assert tenant_label_names() == ()

    setup_monitoring(None, _settings(metrics_tenant_labels=3))
    assert tenant_label_names() == ("tenant",)


def test_a_job_line_shows_its_task(capsys):
    celery = pytest.importorskip("celery")
    app = celery.Celery("t", broker="memory://")
    settings = _settings()

    @app.task(name="billing.close_period")
    def close() -> None:
        logging.getLogger("app.x").warning("working")

    setup_monitoring(None, settings, component="worker")
    result = close.apply()
    writer.drain()

    written()
    out = capsys.readouterr().out
    lines = [json.loads(line) for line in out.splitlines()]
    line = next(line for line in lines if line["logger"] == "app.x")
    assert line["task_name"] == "billing.close_period"
    assert line["task_id"] == result.id


def test_a_dropped_engine_is_freed_with_its_connections(tmp_path):
    setup_monitoring(None, _settings())
    with create_engine("sqlite://").connect():
        before = _value("sqlalchemy_pool_size")
    pools = []
    for number in range(5):
        engine = create_engine(f"sqlite:///{tmp_path}/{number}", poolclass=QueuePool)
        with engine.connect() as connection:
            connection.execute(text("select 1"))
        pools.append(weakref.ref(engine.pool))
        engine.dispose()
        del engine, connection
    gc.collect()

    assert [pool for pool in pools if pool() is not None] == []
    with create_engine("sqlite://").connect():
        pass
    assert _value("sqlalchemy_pool_size") == before


def test_a_failing_scrape_prints_no_traceback(monkeypatch, capfd):
    settings = _settings(worker_metrics_port=0)

    def broken() -> None:
        raise ValueError("password=" + SECRET)

    # Before the port opens: it takes `render` as it starts.
    monkeypatch.setattr("dotmac_kernel.monitoring.metrics.render", broken)
    setup_monitoring(None, settings, component="worker")
    port = workers.serve_metrics(settings)

    answer = httpx.get(f"http://127.0.0.1:{port}/metrics")

    assert answer.status_code == 500 and answer.content == b""
    try:
        raise OSError(SECRET)
    except OSError:
        workers._server.handle_error(None, ("127.0.0.1", 1))
    writer.drain()
    written()
    out, err = capfd.readouterr()
    assert SECRET not in out + err
    assert "Traceback" not in out + err


def test_parked_events_keep_the_counter_the_alerts_read():
    setup_monitoring(None, _settings(), component="relay")
    sample = 'outbox_relay_parked_total{event_type="c.d"}'
    seen = []
    for _ in range(3):
        events.parked({"c.d": 3}, {"c.d"})
        seen.append(_value(sample))

    assert seen[1] - seen[0] == 3 and seen[2] - seen[1] == 3
    assert _value('outbox_relay_parked_events{event_type="c.d"}') == 3
    assert "# TYPE outbox_relay_parked_total counter" in render()[0].decode()
    events.parked({}, {"c.d"})
    assert _value(sample) == seen[2]


def test_job_times_reach_past_the_longest_alert():
    celery = pytest.importorskip("celery")
    app = celery.Celery("t", broker="memory://")

    @app.task(name="billing.long_job")
    def long_job() -> None:
        pass

    setup_monitoring(None, _settings(), component="worker")
    long_job.apply()

    assert 'le="600.0",status="success",task="billing.long_job"' in (
        render()[0].decode()
    )
    with pytest.raises(ValueError):
        _settings(job_buckets="1,10")

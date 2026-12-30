"""The review's points before joining: health, the endpoint, collectors, logs.

The token and the secrets below are invented.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import logging
import sys
import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace

import anyio
import httpx
import pytest
from dotmac_kernel.config import SettingsError
from dotmac_kernel.monitoring import (
    MonitoringSettings,
    register_check,
    setup_monitoring,
    unregister_check,
)
from dotmac_kernel.public_probes import ReadinessCheck, columns_readable
from fastapi import FastAPI
from sqlalchemy import Column, Integer, String, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase

from tests.unit.log_wait import written

TOKEN = "scrape-" + "token-0123456789"
SECRET = "Sunny-" + "Lagos-88"


def _settings(**values: object) -> MonitoringSettings:
    values.setdefault("required_checks", "")
    return MonitoringSettings(service_name="svc", **values)  # type: ignore[arg-type]


def _app(**values: object) -> FastAPI:
    app = FastAPI()
    setup_monitoring(app, _settings(**values))
    return app


def _get(
    app: FastAPI,
    *paths: str,
    headers: dict[str, str] | None = None,
    base: str = "http://127.0.0.1",
) -> list[httpx.Response]:
    async def run() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 4000))
        async with httpx.AsyncClient(transport=transport, base_url=base) as c:
            return [await c.get(path, headers=headers) for path in paths]

    return asyncio.run(run())


@pytest.fixture
def check() -> Iterator[list[str]]:
    names: list[str] = []
    yield names
    for name in names:
        unregister_check(name)


def _together(app: FastAPI, path: str, number: int) -> list[int]:
    async def run() -> list[int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            answers = await asyncio.gather(*(c.get(path) for _ in range(number)))
        return [answer.status_code for answer in answers]

    return asyncio.run(run())


def test_callers_together_share_one_answer_and_it_is_reused(check):
    runs: list[int] = []

    def healthy() -> bool:
        runs.append(1)
        time.sleep(0.05)
        return True

    register_check("storage", healthy)
    check.append("storage")
    app = _app(required_checks="storage")
    assert _together(app, "/health/ready", 20) == [200] * 20
    assert _get(app, "/health/ready")[0].status_code == 200
    assert len(runs) == 1


def test_the_reuse_time_is_a_setting(check):
    runs: list[int] = []
    register_check("storage", lambda: runs.append(1) is None)
    check.append("storage")
    assert _settings().health_reuse_seconds == 2.0
    app = _app(required_checks="storage", health_reuse_seconds=0)
    _get(app, "/health/ready", "/health/ready")
    assert len(runs) == 2


def test_optional_checks_do_not_delay_the_answer(check):
    for name in ("one", "two", "three"):
        register_check(name, lambda: time.sleep(1.5) is None)
        check.append(name)
    started = time.perf_counter()
    _get(_app(), "/health/ready")
    assert time.perf_counter() - started < 1.0


def test_live_answers_when_every_worker_thread_is_busy():
    app = _app()

    async def run() -> int:
        limiter = anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = 1
        release = threading.Event()
        async with anyio.create_task_group() as group:
            group.start_soon(anyio.to_thread.run_sync, release.wait, 5)
            await anyio.sleep(0.05)
            transport = httpx.ASGITransport(app=app)
            try:
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://t"
                ) as client:
                    with anyio.fail_after(1):
                        answer = await client.get("/health/live")
            finally:
                release.set()
        return answer.status_code

    assert asyncio.run(run()) == 200


class _Base(DeclarativeBase):
    pass


class _Credential(_Base):
    __tablename__ = "credential"
    id = Column(Integer, primary_key=True)
    password_hash = Column(String)


def test_a_sign_in_check_notices_a_missing_column(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/x.db")
    _Base.metadata.create_all(engine)
    monkeypatch.setattr(
        "dotmac_kernel.session_runtime.resolve_database_runtime",
        lambda: SimpleNamespace(engine=engine, platform_engine=engine),
    )
    probe = columns_readable(_Credential)
    assert probe() is True
    with engine.begin() as db:
        db.execute(text("ALTER TABLE credential ADD COLUMN extra INTEGER"))
    assert probe() is True
    with engine.begin() as db:
        db.execute(text("ALTER TABLE credential RENAME COLUMN password_hash TO old"))
    with pytest.raises(OperationalError, match="password_hash"):
        probe()


def test_a_module_brings_its_own_readiness_check():
    failing = ReadinessCheck("thing.sign_in", lambda: False)
    manifest = SimpleNamespace(
        code="thing", public_probes=(), readiness_checks=(failing,)
    )
    app = FastAPI()
    app.state.module_registry = SimpleNamespace(startup_order=lambda: (manifest,))
    app.state.module_inventory = (SimpleNamespace(code="thing", enabled=True),)
    setup_monitoring(app, _settings())
    assert _get(app, "/health/ready")[0].status_code == 503


def test_the_login_module_declares_its_sign_in_check():
    from dotmac_staff_workspace.manifest import module

    assert [c.name for c in module.readiness_checks] == ["staff_workspace.sign_in"]


def test_the_scrape_token_has_one_name(monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", f"  {TOKEN}  ")
    monkeypatch.setenv("MONITORING_SERVICE_NAME", "svc")
    settings = MonitoringSettings.load()
    assert settings.metrics_token is not None
    assert settings.metrics_token.get_secret_value() == TOKEN
    monkeypatch.setenv("METRICS_TOKEN", " " * 20 + "x")
    with pytest.raises(SettingsError, match="METRICS_TOKEN") as caught:
        MonitoringSettings.load()
    assert "MONITORING_METRICS_TOKEN" not in str(caught.value)


@pytest.mark.parametrize(
    "headers",
    [
        {"host": "app.example.test"},
        {"via": "1.1 proxy"},
        {"x-forwarded-proto": "https"},
        {"x-forwarded-host": "app.example.test"},
        {"cf-connecting-ip": "192.0.2.9"},
    ],
)
def test_a_proxy_on_the_same_machine_does_not_open_the_metrics(headers):
    pytest.importorskip("prometheus_client")
    app = _app(metrics_enabled=True)
    assert _get(app, "/metrics")[0].status_code == 200
    assert _get(app, "/metrics", base="http://localhost:8000")[0].status_code == 200
    assert _get(app, "/metrics", headers=headers)[0].status_code == 404


def test_one_failing_collector_does_not_take_the_others_with_it():
    client = pytest.importorskip("prometheus_client")
    from dotmac_kernel.monitoring import metrics
    from prometheus_client.core import GaugeMetricFamily

    class Broken:
        def collect(self):
            raise ConnectionError(SECRET)

    class Working:
        def collect(self):
            yield GaugeMetricFamily("working_value", "w", value=3)

    broken, working = Broken(), Working()
    metrics.register_collector(broken)
    metrics.register_collector(working)
    try:
        body = metrics.render()[0].decode()
    finally:
        metrics.unregister_collector(broken)
        metrics.unregister_collector(working)
    assert "working_value 3.0" in body and SECRET not in body
    assert 'monitoring_collector_up{collector="Broken"} 0.0' in body
    assert 'monitoring_collector_up{collector="Working"} 1.0' in body
    assert client


def test_files_of_an_earlier_start_are_cleared(tmp_path, monkeypatch):
    from dotmac_kernel.monitoring import metrics

    old = tmp_path / "gauge_max_999999.db"
    old.write_bytes(b"x")
    (tmp_path / "keep.txt").write_text("x")
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    metrics.clear_stale_files()
    assert [p.name for p in tmp_path.iterdir()] == ["keep.txt"]


def test_an_empty_process_folder_is_refused_and_gauges_state_how_to_combine(
    monkeypatch,
):
    pytest.importorskip("prometheus_client")
    from dotmac_kernel.monitoring import metrics

    with pytest.raises(ValueError, match="multiprocess_mode"):
        metrics.metric("Gauge", "some_gauge", "x", ())
    for label in ("email", "tenant_id", "password"):
        with pytest.raises(ValueError, match="label"):
            metrics.metric("Counter", "some_total", "x", (label,))
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "")
    with pytest.raises(SettingsError, match="PROMETHEUS_MULTIPROC_DIR"):
        setup_monitoring(None, _settings(metrics_enabled=True))


class _Stuck(io.StringIO):
    """An output nobody reads."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def write(self, data: str) -> int:
        self.release.wait(10)
        return super().write(data)


def test_queued_lines_keep_their_message_and_drops_are_reported(monkeypatch):
    from dotmac_kernel.monitoring.logs import dropped_lines_total

    stuck = _Stuck()
    setup_monitoring(None, _settings(log_queue_lines=10))
    monkeypatch.setattr(sys, "stdout", stuck)
    started = time.perf_counter()
    for number in range(30):
        logging.getLogger("t").info("queued line %d", number)
    assert time.perf_counter() - started < 1.0
    assert dropped_lines_total() > 0
    stuck.release.set()
    logging.getLogger().handlers[-1].flush()
    written()
    lines = [json.loads(line) for line in stuck.getvalue().splitlines()]
    messages = [line.get("message") for line in lines]
    assert "queued line 5" in messages
    assert "log lines were dropped" in messages


def test_dates_are_hidden_in_messages_and_shown_in_declared_fields(capsys):
    setup_monitoring(None, _settings(log_fields="due_date"))
    born = datetime.date(1990, 1, 2)
    logging.getLogger("t").info(
        "customer %s at %s",
        born,
        datetime.datetime(1990, 1, 2, 3),
        extra={"due_date": born},
    )
    written()
    line = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert line["message"] == "customer [hidden] at [hidden]"
    assert line["due_date"] == "1990-01-02"
    with pytest.raises(ValueError, match="always redacted"):
        _settings(log_fields="birth_date")


def test_a_migration_run_names_its_revisions(capsys):
    from dotmac_kernel.migrations.revisions import report_revisions

    setup_monitoring(None, _settings())
    applied = report_revisions()
    step = SimpleNamespace(up_revision_ids=("0007_add_column",), is_upgrade=True)
    applied(step=step, ctx=None)
    logging.getLogger("t").info("seen %s", "0007_add_column")
    written()
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [x.get("message") for x in lines][-2:] == [
        "upgraded to revision 0007_add_column",
        "seen 0007_add_column",
    ]

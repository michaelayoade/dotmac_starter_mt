"""The health lines read on PostgreSQL, with the reference assembly's registry,
its real roles and row security; and the backlog a relay inside a job writes."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from dotmac_integration.health import CONNECTIONS
from dotmac_integration.models import ConnectorInstallation, DeliveryAttempt
from dotmac_kernel import session_runtime
from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthSection,
    read_sections,
)
from dotmac_kernel.messaging.worker import run_once_by_type
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_kernel.monitoring import MonitoringSettings, events
from dotmac_kernel.monitoring.metrics import render
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.tenancy import bind_single_tenant, clear_single_tenant_binding
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi import FastAPI
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from tests.test_integration_isolation import migrated_scratch  # noqa: F401


def _url_as(user: str) -> str:
    base = os.getenv("TEST_DATABASE_URL")
    if not base:
        pytest.skip("TEST_DATABASE_URL not set — these tests need Postgres")
    start, _, name = base.rpartition("/")
    scheme, _, userhost = start.partition("://")
    return f"{scheme}://{user}@{userhost.rpartition('@')[2]}/{name}"


@pytest.fixture
def runtime(monkeypatch) -> Generator[DatabaseRuntime, None, None]:
    built = DatabaseRuntime.from_urls(
        database_url=_url_as("app_user"),
        platform_database_url=_url_as("platform_api"),
    )
    monkeypatch.setattr(session_runtime, "resolve_database_runtime", lambda: built)
    yield built
    built.engine.dispose()
    built.platform_engine.dispose()


@pytest.fixture
def settings() -> MonitoringSettings:
    return MonitoringSettings(service_name="svc", required_checks="database")


@pytest.fixture(autouse=True)
def _tenancy():
    clear_single_tenant_binding()
    yield
    clear_single_tenant_binding()


def test_the_reference_assembly_answers_every_part_with_its_real_roles(
    tenant_a, runtime, settings
) -> None:
    from app.main import app

    app.state.monitoring_settings = settings
    bind_single_tenant(tenant_a.slug, tenant_a.id)

    read = read_sections(app, tenant_a.id)

    assert not [r.section.code for r in read if r.elsewhere]
    assert {
        "kernel.parts",
        "kernel.backups",
        "kernel.messages",
        "kernel.undelivered",
    } <= {
        r.section.code for r in read
    }
    unanswered = [
        (r.section.code, line.value)
        for r in read
        for line in r.lines
        if line.name == "read"
    ]
    assert unanswered == []


def test_a_connection_works_only_on_a_recent_successful_call(
    migrated_scratch,  # noqa: F811
) -> None:
    admin_url = migrated_scratch[0]
    now = datetime.now(UTC)
    admin = create_engine(admin_url)
    platform = create_engine(
        make_url(admin_url).set(username="platform_api", password="platform_api")
    )
    with Session(admin) as db:
        made = {}
        for name, state in (
            ("answers", "enabled"),
            ("silent", "enabled"),
            ("unreachable", "enabled"),
            ("off", "disabled"),
        ):
            row = ConnectorInstallation(
                connector_key="health.pay",
                connector_version="1",
                spi_range=">=1",
                manifest_digest="0" * 64,
                name=name,
                state=state,
            )
            db.add(row)
            db.flush()
            made[name] = row.id
        for name, key, state, column in (
            ("answers", "a", "delivered", "delivered_at"),
            ("unreachable", "b", "delivered", "delivered_at"),
            ("unreachable", "c", "retryable", "next_attempt_at"),
        ):
            db.add(
                DeliveryAttempt(
                    installation_id=made[name],
                    event_type="a.b",
                    idempotency_key=key,
                    payload_digest="0" * 64,
                    state=state,
                    **{column: now},
                )
            )
        db.commit()
    app = FastAPI()
    app.state.monitoring_settings = MonitoringSettings(service_name="svc")
    try:
        with Session(platform) as db:
            lines = CONNECTIONS.read(HealthContext(app, db, None))
    finally:
        admin.dispose()
        platform.dispose()

    assert {line.name.split(": ")[1]: line.state for line in lines} == {
        "answers": WORKING,
        "silent": UNKNOWN,
        "unreachable": NOT_WORKING,
        "off": NOT_WORKING,
    }


def test_a_hung_query_ends_with_its_part(tenant_a, runtime, admin_session) -> None:
    def hang(context):
        context.db.execute(text("SELECT pg_sleep(30) AS health_hang"))
        return []

    manifest = ModuleManifest(
        code="slow",
        version="1",
        health_sections=(HealthSection("slow.one", LocalizedText("s", "S"), hang),),
    )
    app = FastAPI()
    app.state.module_registry = ModuleRegistry((manifest,))
    app.state.monitoring_settings = MonitoringSettings(
        service_name="svc", health_section_timeout_seconds=0.5
    )

    started = time.monotonic()
    read = read_sections(app, tenant_a.id)

    assert time.monotonic() - started < 3
    (line,) = next(r for r in read if r.section.code == "slow.one").lines
    assert line.state == UNKNOWN
    time.sleep(1)
    still = admin_session.scalar(
        text(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
            "AND query LIKE 'SELECT pg_sleep%'"
        )
    )
    assert still == 0


def _age() -> float:
    for line in render()[0].decode().splitlines():
        if line.startswith("outbox_relay_oldest_pending_age_seconds "):
            return float(line.split()[1])
    return -1.0


def test_a_relay_inside_a_job_writes_the_backlog_after_each_run(
    admin_session: Session, tenant_a, runtime
) -> None:
    pytest.importorskip("prometheus_client")
    dispatcher = create_engine(_url_as("outbox_dispatcher"))
    eid = uuid.uuid4()
    admin_session.execute(
        text(
            "INSERT INTO outbox_events (id, tenant_id, event_type, status, created_at) "
            "VALUES (:i, :t, 'health.unclaimed', 'pending', "
            "now() - interval '90 seconds')"
        ),
        {"i": str(eid), "t": str(tenant_a.id)},
    )
    admin_session.commit()

    def run() -> None:
        with sessionmaker(bind=dispatcher)() as db:
            run_once_by_type(
                dispatcher_db=db,
                tenant_session_factory=runtime.session_factory,
                transport=None,  # type: ignore[arg-type] - nothing is claimed
                worker_id="w",
                event_types=["health.nothing"],
            )

    events.enable_relay_metrics()
    try:
        run()
        assert _age() >= 89
        admin_session.execute(
            text("DELETE FROM outbox_events WHERE id = :i"), {"i": str(eid)}
        )
        admin_session.commit()
        run()
        assert _age() == 0
    finally:
        admin_session.rollback()
        admin_session.execute(
            text("DELETE FROM outbox_events WHERE id = :i"), {"i": str(eid)}
        )
        admin_session.commit()
        dispatcher.dispose()

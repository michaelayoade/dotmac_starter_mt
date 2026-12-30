"""The module's own tests. They need the kernel, this package and a PostgreSQL
named by TEST_DATABASE_URL (a superuser connection to a throwaway server)."""

from __future__ import annotations

import os

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://unit-test:unit-test@localhost:59999/unit-test"
)

from collections.abc import Iterator  # noqa: E402

import pytest  # noqa: E402
from dotmac_kernel.cache import TenantScope  # noqa: E402
from dotmac_operational_escalations import (  # noqa: E402
    EscalationPorts,
    clear_escalation_ports,
    install_escalation_ports,
)
from oe_support import (  # noqa: E402
    add_tenant,
    alembic_config,
    scratch_database,
    setup_lock,
    tenant_session,
)
from sqlalchemy import create_engine  # noqa: E402

from alembic import command  # noqa: E402


@pytest.fixture(scope="session")
def engines() -> Iterator[tuple[object, object]]:
    with scratch_database("oet", shared=True) as (_, admin_url, app_url):
        with setup_lock():
            command.upgrade(alembic_config(admin_url), "heads")
        admin = create_engine(admin_url)
        app = create_engine(app_url)
        try:
            yield admin, app
        finally:
            admin.dispose()
            app.dispose()


class RecordingEvents:
    def __init__(self) -> None:
        self.events: list = []

    def emit(self, db, scope, event) -> None:  # type: ignore[no-untyped-def]
        self.events.append(event)


@pytest.fixture(autouse=True)
def events() -> Iterator[RecordingEvents]:
    recorder = RecordingEvents()
    install_escalation_ports(EscalationPorts(recorder))
    yield recorder
    clear_escalation_ports()


@pytest.fixture
def tenant(engines) -> tuple[object, TenantScope]:  # type: ignore[no-untyped-def]
    admin, _ = engines
    tenant_id = add_tenant(admin, "escalations")
    return tenant_id, TenantScope(tenant_id)


@pytest.fixture
def db(engines, tenant):  # type: ignore[no-untyped-def]
    """A tenant session that is rolled back after each test."""
    _, app = engines
    tenant_id, _ = tenant
    session = tenant_session(app, tenant_id)
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def scope(tenant) -> TenantScope:  # type: ignore[no-untyped-def]
    return tenant[1]

"""A renderer's database error on PostgreSQL, where it aborts the transaction.

SQLite carries on after a failed statement, so only this shows that the gate's
savepoint leaves a transaction that can still take the "failed" line.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.datasets import SourceColumn
from dotmac_kernel.list_export import (
    ExportRefused,
    export_csv_sections,
    export_rendered_file,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.tabular import CsvSection
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session, sessionmaker

from tests.unit.test_export_gate_host_boundary import boundary

ALICE = uuid.UUID(int=1)


@pytest.fixture
def app_db(tenant_a) -> Iterator[Session]:
    """A connection as ``app_user`` for one tenant, as a request has it."""
    engine = create_engine(os.environ["TEST_DATABASE_URL"], future=True)
    session = sessionmaker(bind=engine, autoflush=False)()
    session.execute(
        text("SELECT set_config('app.current_tenant', :t, false)"),
        {"t": str(tenant_a.id)},
    )
    session.commit()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def test_a_database_error_in_the_renderer_still_leaves_the_failed_line(
    app_db, admin_session, tenant_a, kept_catalogues
) -> None:
    ctx = ListContext(
        db=app_db,
        tenant_id=tenant_a.id,
        actor=SimpleNamespace(id=ALICE),
        actor_id=str(ALICE),
        now=datetime.now(UTC),
        permissions=frozenset({"probe.read", "probe.export"}),
        audience="staff",
    )

    def render() -> tuple[bytes, int]:
        app_db.execute(text("SELECT 1 / 0"))  # aborts what it runs in
        raise AssertionError("the statement above must fail")

    with pytest.raises(DataError, match="division by zero"):
        export_rendered_file(
            ctx,
            render,
            code="probe.report",
            read="probe.read",
            permission="probe.export",
            row_count=3,
            max_rows=10,
            filename="probe",
            csv_available=False,
        )
    app_db.commit()  # what keeps the line; see export_rendered_file

    rows = admin_session.execute(
        text(
            "SELECT actor_id, details::text FROM audit_events "
            "WHERE tenant_id = :t AND entity_id = 'probe.report'"
        ),
        {"t": str(tenant_a.id)},
    ).all()
    assert len(rows) == 1
    actor, details = rows[0]
    assert actor == str(ALICE)
    assert '"refused": "failed"' in details and "division" not in details


def test_a_failed_read_inside_a_host_boundary_keeps_its_line(
    app_db, admin_session, tenant_a, kept_catalogues
) -> None:
    ctx = ListContext(
        db=app_db,
        tenant_id=tenant_a.id,
        actor=SimpleNamespace(id=ALICE),
        actor_id=str(ALICE),
        now=datetime.now(UTC),
        permissions=frozenset({"probe.read", "probe.export"}),
        audience="staff",
    )

    def rows():
        app_db.execute(text("SELECT 1 / 0"))  # aborts what it runs in
        yield ("never",)

    with boundary(app_db) as broken, pytest.raises(ExportRefused):
        export_csv_sections(
            ctx,
            [CsvSection([SourceColumn("a")], rows())],
            code="probe.rows",
            read="probe.read",
            permission="probe.export",
            filename="probe",
        )
    assert broken == []
    app_db.commit()  # the host's commit of the refusal

    [details] = admin_session.execute(
        text(
            "SELECT details::text FROM audit_events "
            "WHERE tenant_id = :t AND entity_id = 'probe.rows'"
        ),
        {"t": str(tenant_a.id)},
    ).scalars()
    assert '"refused": "content"' in details and "division" not in details

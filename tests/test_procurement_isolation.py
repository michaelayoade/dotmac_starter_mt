"""Real-PostgreSQL RLS and immutability canaries for Procurement."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from dotmac_kernel.migrations.catalog import audit_live_schemas
from dotmac_kernel.namespaces import NamespaceRegistry
from dotmac_procurement import sources
from dotmac_procurement.documents import record_evidence
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    ALL_MODELS,
    ProcurementEvidence,
    PurchaseOrderChange,
    PurchaseRequisition,
    PurchaseRequisitionLine,
)
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parent.parent
KERNEL_VERSIONS = (
    REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)
PROCUREMENT_VERSIONS = (
    REPO_ROOT / "packages/dotmac-procurement/src/dotmac_procurement/migrations/versions"
)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — procurement RLS needs PostgreSQL")
    return url


def _url_for(base_url: str, dbname: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        host = userhost.rpartition("@")[2]
        scheme_userhost = f"{scheme}://{user}@{host}"
    return f"{scheme_userhost}/{dbname}"


@pytest.fixture
def migrated_procurement() -> Iterator[tuple[str, str]]:
    superuser = _superuser_url()
    name = f"procurement_rls_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as conn:
        conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    admin_url = _url_for(superuser, name, user="app_admin")
    try:
        from alembic.config import Config

        from alembic import command

        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations", f"{KERNEL_VERSIONS} {PROCUREMENT_VERSIONS}"
        )
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(cfg, "heads")
        yield admin_url, _url_for(superuser, name, user="app_user")
    finally:
        with server.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


def _seed_tenants(admin_url: str) -> tuple[uuid.UUID, uuid.UUID]:
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        for tenant_id, slug in ((tenant_a, "alpha"), (tenant_b, "bravo")):
            conn.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) "
                    "VALUES (:id, :slug, :name)"
                ),
                {"id": tenant_id, "slug": slug, "name": slug.title()},
            )
    engine.dispose()
    return tenant_a, tenant_b


def _requisition(db: Session, tenant_id: uuid.UUID, number: str) -> PurchaseRequisition:
    """A draft request with one line, as the forms road writes it."""
    row = PurchaseRequisition(
        tenant_id=tenant_id,
        requisition_number=number,
        requested_on=date(2026, 8, 18),
        requester_ref="people:employee:ada",
        created_by_ref="identity:user:ada",
        currency_code="NGN",
        total_estimated_amount=Decimal("15000"),
    )
    with sources.own_lines():
        db.add(row)
        db.flush()
        db.add(
            PurchaseRequisitionLine(
                tenant_id=tenant_id,
                requisition_id=row.id,
                line_number=1,
                description="Fibre cable",
                quantity=Decimal("100"),
                unit="m",
                estimated_unit_cost=Decimal("150"),
            )
        )
        db.flush()
    record_evidence(
        db,
        tenant_id=tenant_id,
        aggregate_kind="requisition",
        aggregate_id=row.id,
        event_type="procurement.requisition_created.v1",
        occurred_at=datetime(2026, 8, 19, tzinfo=UTC),
        actor_ref="identity:user:ada",
        details={"requisition_number": number},
    )
    return row


def _tenant_session(app_url: str, tenant_id: uuid.UUID) -> Session:
    db = Session(create_engine(app_url))
    db.execute(
        text("SELECT set_config('app.current_tenant', :tenant, false)"),
        {"tenant": str(tenant_id)},
    )
    return db


def test_live_catalog_proves_the_declared_forced_rls_contract(
    migrated_procurement: tuple[str, str],
) -> None:
    admin_url, _ = migrated_procurement
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        assert (
            audit_live_schemas(conn, NamespaceRegistry.from_manifests([module])) == ()
        )
        facts = list(
            conn.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='mod_procurement' AND c.relkind='r'"
                )
            )
        )
    engine.dispose()
    assert {row[0] for row in facts} == set(module.tables)
    assert all(row[1] and row[2] for row in facts)


def test_online_role_cannot_read_or_write_another_tenant(
    migrated_procurement: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_procurement
    tenant_a, tenant_b = _seed_tenants(admin_url)
    with _tenant_session(app_url, tenant_a) as db:
        created = _requisition(db, tenant_a, "REQ-001")
        assert created.tenant_id == tenant_a
        db.commit()
    with _tenant_session(app_url, tenant_b) as db:
        for model in ALL_MODELS:
            assert db.scalar(select(func.count()).select_from(model)) == 0
        with pytest.raises(DBAPIError):
            _requisition(db, tenant_a, "FORGED")


def test_online_role_has_no_platform_plane_privileges(
    migrated_procurement: tuple[str, str],
) -> None:
    admin_url, _ = migrated_procurement
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        assert conn.scalar(
            text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema='mod_procurement'"
            )
        ) == len(module.tables)
        assert conn.scalar(
            text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema='mod_procurement' "
                "AND column_name='tenant_id'"
            )
        ) == len(module.tables)
    engine.dispose()


def test_database_refuses_snapshot_and_evidence_mutation(
    migrated_procurement: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_procurement
    tenant_id, _ = _seed_tenants(admin_url)
    with _tenant_session(app_url, tenant_id) as db:
        requisition = _requisition(db, tenant_id, "REQ-IMMUTABLE")
        db.flush()
        db.execute(
            text(
                "UPDATE mod_procurement.purchase_requisitions SET status = "
                "'submitted', submitted_at = now(), content_sha256 = :digest "
                "WHERE id = :id"
            ),
            {"digest": "a" * 64, "id": requisition.id},
        )
        requisition_id = requisition.id
        requisition_line_id = db.scalar(
            select(PurchaseRequisitionLine.id).where(
                PurchaseRequisitionLine.requisition_id == requisition.id
            )
        )
        assert requisition_line_id is not None
        draft_requisition = _requisition(db, tenant_id, "REQ-DRAFT-TARGET")
        draft_requisition_id = draft_requisition.id
        db.commit()

    with _tenant_session(app_url, tenant_id) as db:
        requisition = db.get(PurchaseRequisition, requisition_id)
        assert requisition is not None
        requisition.total_estimated_amount = Decimal("1")
        with pytest.raises(DBAPIError, match="submitted requisition content"):
            db.flush()

    with _tenant_session(app_url, tenant_id) as db:
        line = db.get(PurchaseRequisitionLine, requisition_line_id)
        assert line is not None
        line.requisition_id = draft_requisition_id
        with pytest.raises(DBAPIError, match="submitted requisition lines"):
            db.flush()

    with _tenant_session(app_url, tenant_id) as db:
        evidence = db.scalar(select(ProcurementEvidence))
        assert evidence is not None
        evidence.details_json = "{}"
        with pytest.raises(DBAPIError, match="procurement evidence is append-only"):
            db.flush()


def test_only_a_named_change_order_writes_an_approved_order(
    migrated_procurement: tuple[str, str],
) -> None:
    """A line of an order that left draft is refused; the change order's command
    names the order, and only then, with such a change waiting, is it taken."""
    admin_url, app_url = migrated_procurement
    tenant_id, _ = _seed_tenants(admin_url)
    order_id, change_id = uuid.uuid4(), uuid.uuid4()
    order = text(
        "INSERT INTO mod_procurement.purchase_orders (id, tenant_id, "
        "order_number, supplier_ref, ordered_on, currency_code, subtotal, "
        "tax_amount, total_amount, status, created_by_ref) VALUES (:id, :tenant, "
        "'PO-GUARD', 'supplier:a', :day, 'NGN', 0, 0, 0, 'approved', 'person')"
    )
    line = text(
        "INSERT INTO mod_procurement.purchase_order_lines (id, tenant_id, "
        "order_id, line_number, description, quantity_ordered, "
        "quantity_received, unit, unit_price, line_amount, tax_amount) VALUES "
        "(:id, :tenant, :order, 1, 'Cable', 1, 0, 'each', 1, 1, 0)"
    )
    said = {"tenant": tenant_id, "order": order_id}
    with _tenant_session(app_url, tenant_id) as db:
        db.execute(order, {**said, "id": order_id, "day": date(2026, 12, 26)})
        db.add(
            PurchaseOrderChange(
                id=change_id,
                tenant_id=tenant_id,
                number="CO-GUARD",
                purchase_order=order_id,
                explanation="more cable",
            )
        )
        db.flush()
        db.execute(
            text(
                "UPDATE mod_procurement.purchase_order_changes "
                "SET status = 'waiting' WHERE id = :id"
            ),
            {"id": change_id},
        )
        db.commit()

    with _tenant_session(app_url, tenant_id) as db:
        with pytest.raises(DBAPIError):
            db.execute(line, {**said, "id": uuid.uuid4()})

    with _tenant_session(app_url, tenant_id) as db:
        db.execute(
            text("SELECT set_config('dotmac.purchase_order_change', :order, true)"),
            {"order": str(order_id)},
        )
        db.execute(line, {**said, "id": uuid.uuid4()})

    # the order itself too: raised only under its change (pc_0012 keeps the way)
    raised = text(
        "UPDATE mod_procurement.purchase_orders SET subtotal = 2, "
        "total_amount = 2 WHERE id = :order"
    )
    with _tenant_session(app_url, tenant_id) as db:
        with pytest.raises(DBAPIError, match="submitted purchase order is immutable"):
            db.execute(raised, said)

    with _tenant_session(app_url, tenant_id) as db:
        db.execute(
            text("SELECT set_config('dotmac.purchase_order_change', :order, true)"),
            {"order": str(order_id)},
        )
        db.execute(raised, said)

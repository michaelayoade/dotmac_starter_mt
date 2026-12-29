"""Payee and Item category from their class: made with Banking and Inventory
alone (no Accounting), held apart by organisation, and guarded in the database."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from dotmac_banking.manifest import module as banking
from dotmac_banking.models import Payee, PayeeType
from dotmac_inventory.manifest import module as inventory
from dotmac_inventory.models import ItemCategory
from dotmac_kernel.permissions import PermissionCatalogue
from dotmac_kernel.planes import ModulePlaneSelection, declared_planes
from sqlalchemy import create_engine, text

from alembic import command
from alembic.config import Config
from tests.owner_scratch import owner_scratch_database


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with owner_scratch_database("payee") as scratch:
        old = os.environ.get("MIGRATION_DATABASE_URL")
        os.environ["MIGRATION_DATABASE_URL"] = scratch
        try:
            config = Config("alembic.ini")
            config.set_main_option(
                "version_locations",
                "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions "
                "alembic/versions "
                "packages/dotmac-banking/src/dotmac_banking/migrations/versions "
                "packages/dotmac-inventory/src/dotmac_inventory/migrations/versions",
            )
            config.attributes["module_plane_selections"] = tuple(
                ModulePlaneSelection(
                    module=module.code, planes=tuple(declared_planes(module))
                )
                for module in (banking, inventory)
            )
            command.upgrade(config, "heads")
            yield scratch
        finally:
            if old is None:
                del os.environ["MIGRATION_DATABASE_URL"]
            else:
                os.environ["MIGRATION_DATABASE_URL"] = old


def _run(url: str, table: str, rows: list[dict[str, object]]) -> None:
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            raw = conn.connection.dbapi_connection
            tenant = rows[0]["tenant_id"]
            raw.execute(
                "INSERT INTO public.tenants (id, slug, name) VALUES (%s, %s, %s)",
                (tenant, f"t{tenant.hex[:10]}", "Made up"),
            )
            for row in rows:
                raw.execute(
                    f"INSERT INTO {table} ({', '.join(row)}) "  # noqa: S608
                    f"VALUES ({', '.join(['%s'] * len(row))})",
                    tuple(row.values()),
                )
    finally:
        engine.dispose()


def test_no_accounting_is_needed(url: str) -> None:
    assert "accounting" not in (*banking.dependencies, *inventory.dependencies)
    engine = create_engine(url)
    with engine.connect() as conn:
        assert not conn.scalar(text("SELECT to_regnamespace('mod_accounting')"))
        kept = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                "FROM pg_class c WHERE c.oid IN (to_regclass('mod_banking.payees'), "
                "to_regclass('mod_inventory.item_categories')) ORDER BY 1"
            )
        ).all()
    engine.dispose()
    assert [tuple(row) for row in kept] == [
        ("item_categories", True, True),
        ("payees", True, True),
    ]


def test_a_payee_name_stands_once_and_the_type_is_other(url: str) -> None:
    tenant = uuid4()
    one = {"id": uuid4(), "tenant_id": tenant, "name": "Made Up Supplies"}
    _run(url, "mod_banking.payees", [one])
    engine = create_engine(url)
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT payee_type FROM mod_banking.payees")) == (
            PayeeType.OTHER.value
        )
    engine.dispose()
    other = uuid4()
    with pytest.raises(psycopg.errors.UniqueViolation):
        _run(
            url,
            "mod_banking.payees",
            [{**one, "id": uuid4(), "tenant_id": other} for _ in range(2)],
        )


def test_a_category_never_belongs_to_itself_through_others(url: str) -> None:
    tenant, a, b = uuid4(), uuid4(), uuid4()
    rows = [
        {"id": a, "tenant_id": tenant, "code": "A", "name": "A", "parent": None},
        {"id": b, "tenant_id": tenant, "code": "B", "name": "B", "parent": a},
    ]
    _run(url, "mod_inventory.item_categories", rows)
    engine = create_engine(url)
    with pytest.raises(psycopg.DatabaseError), engine.begin() as conn:
        conn.connection.dbapi_connection.execute(
            "UPDATE mod_inventory.item_categories SET parent = %s WHERE id = %s",
            (b, a),
        )
    engine.dispose()


def test_the_code_is_fixed_once_saved(url: str) -> None:
    from sqlalchemy.orm import Session

    tenant = uuid4()
    row = {"id": uuid4(), "tenant_id": tenant, "code": "F", "name": "Fixed"}
    _run(url, "mod_inventory.item_categories", [row])
    engine = create_engine(url)
    with Session(engine) as session:
        found = session.get(ItemCategory, row["id"])
        assert found is not None
        found.code = "G"
        with pytest.raises(ValueError, match="fixed"):
            session.flush()
    engine.dispose()


def test_who_may_change_may_also_open_the_page() -> None:
    catalogue = PermissionCatalogue.from_manifests([banking, inventory])
    for module, code in ((banking, Payee), (inventory, ItemCategory)):
        kind = code.__kind__
        assert catalogue.openers(kind.read) == (kind.change,)
        assert module.datasets[0].permission == kind.read

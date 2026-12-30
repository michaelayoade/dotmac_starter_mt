"""The database gives a credit back from the rows, and no other way. Not run."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.test_accounting_payables_isolation import (
    _superuser_url,
    _url_for,
    migrated_finance,  # noqa: F401
)

_NOTE = "mod_payables.credit_notes"


def _super(admin_url: str) -> str:
    """Seeding skips triggers, which only the superuser may do."""
    return _url_for(_superuser_url(), admin_url.rsplit("/", 1)[1])


def _seed(admin_url: str) -> dict[str, uuid.UUID]:
    """An approved credit of 100, 60 of it set against a bill."""
    ids = {
        name: uuid.uuid4()
        for name in ("tenant", "note", "invoice", "obligation", "application")
    }
    statements = (
        "INSERT INTO public.tenants (id, slug, name) "
        "VALUES (:tenant, 'tb-' || left(cast(:tenant as text), 8), 'T')",
        "SET LOCAL session_replication_role = replica",
        "INSERT INTO mod_payables.credit_notes (id, tenant_id, number, "
        "supplier_ref, supplier_name_snapshot, supplier_document_number, "
        "credit_date, currency_code, exchange_rate, liability_account_ref, "
        "status, subtotal_amount, tax_amount, total_amount, available_amount, "
        "created_at, updated_at) VALUES (:note, :tenant, 'C1', 's', 'S', 'D', "
        "current_date, 'NGN', 1, 'l', 'APPROVED', 100, 0, 100, 40, now(), now())",
        "INSERT INTO mod_payables.credit_applications (id, tenant_id, "
        "credit_note_id, obligation_id, amount, applied_by, applied_at) "
        "VALUES (:application, :tenant, :note, :obligation, 60, 'u', now())",
    )
    engine = create_engine(_super(admin_url))
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement), ids)
    engine.dispose()
    return ids


def _take_back(connection: object, ids: dict[str, uuid.UUID]) -> None:
    connection.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO mod_payables.credit_application_reversals "
            "(id, tenant_id, application_id, reason, reversed_by, reversed_at) "
            "VALUES (gen_random_uuid(), :tenant, :application, 'r', 'u', now())"
        ),
        ids,
    )


def _app(database: tuple[str, str], ids: dict[str, uuid.UUID]):
    engine = create_engine(database[1])
    connection = engine.connect()
    connection.execute(
        text("SELECT set_config('app.current_tenant_id', :t, false)"),
        {"t": str(ids["tenant"])},
    )
    return engine, connection


def test_the_row_gives_the_credit_back_once(migrated_finance) -> None:  # noqa: F811
    ids = _seed(migrated_finance[0])
    engine, connection = _app(migrated_finance, ids)
    _take_back(connection, ids)
    available = connection.execute(
        text(f"SELECT available_amount FROM {_NOTE} WHERE id = :note"),  # noqa: S608
        ids,
    ).scalar_one()
    assert available == Decimal(100)
    with pytest.raises(DBAPIError, match="uq_credit_application_reversals"):
        _take_back(connection, ids)
    engine.dispose()


def test_fault_the_app_raises_the_figure_itself(migrated_finance) -> None:  # noqa: F811
    ids = _seed(migrated_finance[0])
    engine, connection = _app(migrated_finance, ids)
    with pytest.raises(DBAPIError, match="immutable"):
        connection.execute(
            text(f"UPDATE {_NOTE} SET available_amount = 100 WHERE id = :note"),  # noqa: S608
            ids,
        )
    engine.dispose()


def test_fault_rows_that_do_not_add_up_are_refused(migrated_finance) -> None:  # noqa: F811
    ids = _seed(migrated_finance[0])
    admin = create_engine(_super(migrated_finance[0]))
    with admin.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text(f"UPDATE {_NOTE} SET available_amount = 70 WHERE id = :note"),  # noqa: S608
            ids,
        )
    admin.dispose()
    engine, connection = _app(migrated_finance, ids)
    with pytest.raises(DBAPIError, match="do not add up"):
        _take_back(connection, ids)
    engine.dispose()

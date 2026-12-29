"""Database test: a customer reads only their own allowance, bought data and
credits, and another organisation reads none of them."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import DatasetQuery, Viewer, install_accounts
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_usage_rating.pages import ALLOWANCE, BOUGHT, CREDIT
from sqlalchemy import create_engine, literal, select, text
from sqlalchemy.orm import Session

from tests.past_the_orm import write_past_the_orm

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"
LINEAGES = (
    "dotmac-kernel/src/dotmac_kernel",
    "dotmac-customers/src/dotmac_customers",
    "dotmac-usage-rating/src/dotmac_usage_rating",
)


def _url(base: str, database: str, user: str | None = None) -> str:
    prefix, _, _ = base.rpartition("/")
    if user:
        scheme, _, host = prefix.partition("://")
        prefix = f"{scheme}://{user}@{host.rpartition('@')[2]}"
    return f"{prefix}/{database}"


@pytest.fixture
def migrated() -> Iterator[tuple[str, str]]:
    superuser = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv(
        "TEST_DATABASE_URL"
    )
    if not superuser:
        pytest.skip("PostgreSQL URL required")
    name = f"rating_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    admin = _url(superuser, name, "app_admin")
    try:
        from alembic import command
        from alembic.config import Config

        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations",
            " ".join(str(PACKAGES / one / "migrations/versions") for one in LINEAGES),
        )
        os.environ["MIGRATION_DATABASE_URL"] = admin
        command.upgrade(cfg, "heads")
        yield admin, _url(superuser, name, "app_user")
    finally:
        with server.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


def _seed(connection: object, tenant: uuid.UUID, slug: str) -> list[uuid.UUID]:
    """One organisation with two customers, each with one row of each kind."""
    run = connection.execute  # type: ignore[attr-defined]
    run(
        text("INSERT INTO public.tenants (id, slug, name) VALUES (:t, :s, :s)"),
        {"t": tenant, "s": slug},
    )
    rule = uuid.uuid4()
    write_past_the_orm(
        connection,
        text(
            "INSERT INTO mod_usage_rate.rating_rules (id, tenant_id, code, meter_code, "
            "unit, unit_price, currency, effective_from) "
            "VALUES (:r, :t, 'extra', 'data', 'GB', 1, 'NGN', now())"
        ),
        {"r": rule, "t": tenant},
    )
    customers = []
    for number in (1, 2):
        values = {
            "t": tenant,
            "c": uuid.uuid4(),
            "s": uuid.uuid4(),
            "r": rule,
            "o": uuid.uuid4(),
            "n": f"{slug}-{number}",
        }
        for statement in (
            "INSERT INTO mod_customers.customer_accounts "
            "(id, tenant_id, account_number, display_name) VALUES (:c, :t, :n, :n)",
            "INSERT INTO mod_usage_rate.usage_allowances (id, tenant_id, service_id, "
            "customer_id, included_bytes, rule_id, effective_from, "
            "price_per_gigabyte, currency) VALUES "
            "(gen_random_uuid(), :t, :s, :c, 1, :r, DATE '2030-01-01', 1, 'NGN')",
            "INSERT INTO mod_usage_rate.usage_top_ups (id, tenant_id, service_id, "
            "customer_id, period_start, bytes, source_ref, price, currency, "
            "ordered_at) VALUES (gen_random_uuid(), :t, :s, :c, DATE '2030-01-01', "
            "1, :n, 1, 'NGN', now())",
            "INSERT INTO mod_usage_rate.rated_usage_obligations (id, tenant_id, "
            "usage_reference, service_reference, rule_id, quantity, unit_price, "
            "net_amount, currency, usage_occurred_at, rated_at) VALUES "
            "(:o, :t, :n, :n, :r, 1, 1, 1, 'NGN', now(), now())",
            "INSERT INTO mod_usage_rate.usage_credits (id, tenant_id, service_id, "
            "customer_id, period_start, obligation_id, gigabytes, price, currency, "
            "raised_at) VALUES (gen_random_uuid(), :t, :s, :c, DATE '2030-01-01', "
            ":o, 1, 1, 'NGN', now())",
        ):
            write_past_the_orm(connection, text(statement), values)
        customers.append(values["c"])
    return customers


def test_each_customer_reads_their_own_rows_only(migrated: tuple[str, str]) -> None:
    admin_url, app_url = migrated
    mine, theirs = uuid.uuid4(), uuid.uuid4()
    admin = create_engine(admin_url)
    with admin.begin() as connection:
        customers = _seed(connection, mine, "a")
        _seed(connection, theirs, "b")
    admin.dispose()
    app = create_engine(app_url)
    try:
        with Session(app) as db:
            db.execute(
                text("SELECT set_config('app.current_tenant_id', :t, true)"),
                {"t": str(mine)},
            )
            for customer in customers:
                install_accounts(
                    {CUSTOMER: lambda _p, own=customer: select(literal(own))}
                )
                viewer = Viewer(uuid.uuid4(), lambda _code: True, CUSTOMER)
                for item in (ALLOWANCE, BOUGHT, CREDIT):
                    query = item.data.reader.filtered_query(
                        TenantScope(mine),
                        DatasetQuery(viewer, ("id",), {}, None, 10),
                    )
                    assert len(db.execute(query).all()) == 1, item.code
    finally:
        install_accounts({})
        app.dispose()

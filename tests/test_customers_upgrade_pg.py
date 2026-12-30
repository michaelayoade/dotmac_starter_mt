"""The upgrade of existing accounts: status words, category, and one person or
company each. Real PostgreSQL. Written with the code; not yet run."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text

from tests.test_customers_isolation import (
    CUSTOMER_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    _url_for,
)

_BEFORE = "cu_0004_tenant_settings"
_OLD = (
    # number, old status, segment, new status, category, party type, to check
    ("A-1", "PROSPECT", "RESIDENTIAL", "new", "residential", "person", False),
    ("A-2", "ACTIVE", "SME", "active", "business", "organization", False),
    ("A-3", "SUSPENDED", "GOLD", "suspended", None, "person", True),
    ("A-4", "CLOSED", None, "closed", None, "person", True),
    ("A-5", "ACTIVE", "home", "active", "residential", "person", False),
)


def test_existing_accounts_get_new_words_and_one_party_each() -> None:
    superuser = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv(
        "TEST_DATABASE_URL"
    )
    if not superuser:
        pytest.skip("TEST_DATABASE_URL not set — the upgrade needs PostgreSQL")
    from alembic import command
    from alembic.config import Config

    name = f"customers_up_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        setup.dispose()
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations", f"{KERNEL_VERSIONS} {CUSTOMER_VERSIONS}"
        )
        admin_url = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(cfg, _BEFORE)

        tenant = uuid.uuid4()
        admin = create_engine(admin_url)
        setting = text("SELECT set_config('app.current_tenant', :t, true)")
        with admin.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) "
                    "VALUES (:id, 'alpha', 'Alpha')"
                ),
                {"id": tenant},
            )
            connection.execute(setting, {"t": str(tenant)})
            for number, status, segment, *_ in _OLD:
                account = uuid.uuid4()
                connection.execute(
                    text(
                        "INSERT INTO mod_customers.customer_accounts "
                        "(id, tenant_id, account_number, display_name, status) "
                        "VALUES (:id, :t, :n, 'Same Name', :s)"
                    ),
                    {"id": account, "t": tenant, "n": number, "s": status},
                )
                connection.execute(
                    text(
                        "INSERT INTO mod_customers.customer_profiles "
                        "(id, tenant_id, account_id, segment) "
                        "VALUES (:id, :t, :a, :s)"
                    ),
                    {"id": uuid.uuid4(), "t": tenant, "a": account, "s": segment},
                )

        command.upgrade(cfg, "heads")

        with admin.begin() as connection:
            connection.execute(setting, {"t": str(tenant)})
            rows = connection.execute(
                text(
                    "SELECT a.account_number, a.status, a.category, p.party_type, "
                    "p.id, p.email, a.kind_to_check "
                    "FROM mod_customers.customer_accounts a "
                    "JOIN public.parties p ON p.id = a.party_id "
                    "ORDER BY a.account_number"
                )
            ).all()
        admin.dispose()
        assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
            (number, new, category, kind) for number, _, _, new, category, kind in _OLD
        ]
        # the same name is not the same person: nothing is merged
        assert len({r[4] for r in rows}) == len(_OLD)
        assert all(r[5] is None for r in rows)
    finally:
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()

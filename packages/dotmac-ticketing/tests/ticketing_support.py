"""Shared PostgreSQL helpers for the ticket-core tests (no tests here).

Needs ``TEST_DATABASE_URL`` pointing at a superuser connection to a throwaway
server; each test database is created and dropped by the fixtures.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

HERE = Path(__file__).resolve().parent


def url_for(base_url: str, database: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        scheme_userhost = f"{scheme}://{user}@{userhost.rpartition('@')[2]}"
    return f"{scheme_userhost}/{database}"


def superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set; the ticket core needs PostgreSQL")
    return url


def alembic_config(admin_url: str):
    """The module's OWN composition: the kernel lineage the installed kernel
    ships plus this module's lineage, nothing of any assembly. The same call
    works on kernel a107 and on a newer kernel."""
    import dotmac_kernel
    import dotmac_ticketing
    from alembic.config import Config

    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    kernel_versions = Path(dotmac_kernel.__file__).parent / "migrations" / "versions"
    module_versions = Path(dotmac_ticketing.__file__).parent / "migrations" / "versions"
    cfg = Config()
    cfg.set_main_option("script_location", str(HERE / "migration_env"))
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option(
        "version_locations",
        os.pathsep.join((str(kernel_versions), str(module_versions))),
    )
    return cfg


@contextmanager
def scratch_database(prefix: str) -> Iterator[tuple[str, str, str]]:
    """A new database with the application roles set up: (name, admin, app)."""
    superuser = superuser_url()
    name = f"{prefix}_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO platform_api'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    try:
        yield (
            name,
            url_for(superuser, name, user="app_admin"),
            url_for(superuser, name, user="app_user"),
        )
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


def add_tenant(admin: Engine, slug: str) -> uuid.UUID:
    tenant = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, :n)"),
            {"i": tenant, "s": f"{slug}-{tenant.hex[:8]}", "n": slug},
        )
    return tenant


def tenant_session(engine: Engine, tenant: uuid.UUID) -> Session:
    """A session whose transaction is scoped to one tenant for row security."""
    session = Session(engine, expire_on_commit=False)
    session.execute(
        text("SELECT set_config('app.current_tenant', :tenant, true)"),
        {"tenant": str(tenant)},
    )
    session.execute(text("SET LOCAL lock_timeout = '20s'"))
    return session


class core:
    """The private service commands, with the one time each command is given."""

    @staticmethod
    def _call(name: str, db, kw):  # type: ignore[no-untyped-def]
        from datetime import UTC, datetime

        from dotmac_ticketing import service

        kw.setdefault("at", datetime.now(UTC))
        return getattr(service, name)(db, **kw)

    @staticmethod
    def create_ticket(db, **kw):  # type: ignore[no-untyped-def]
        return core._call("_create_ticket", db, kw)

    @staticmethod
    def update_ticket(db, **kw):  # type: ignore[no-untyped-def]
        return core._call("_update_ticket", db, kw)

    @staticmethod
    def transition_ticket(db, **kw):  # type: ignore[no-untyped-def]
        return core._call("_transition_ticket", db, kw)

    @staticmethod
    def assign_ticket(db, **kw):  # type: ignore[no-untyped-def]
        return core._call("_assign_ticket", db, kw)

    @staticmethod
    def take_ticket(db, **kw):  # type: ignore[no-untyped-def]
        return core._call("_take_ticket", db, kw)

    @staticmethod
    def add_comment(db, **kw):  # type: ignore[no-untyped-def]
        return core._call("_add_comment", db, kw)


def clear_new_data(connection) -> None:
    """Empty what the later revisions made, so a downgrade is allowed: each
    downgrade refuses while that data exists."""
    from sqlalchemy import text

    # A settled confirmation may not be deleted (a trigger says so); a test's
    # clean-up, as the owner, switches that one trigger off for the delete only.
    connection.execute(
        text(
            "ALTER TABLE mod_tkt.ticket_confirmations "
            "DISABLE TRIGGER ticket_confirmations_settled"
        )
    )
    for table in (
        "ticket_confirmations", "ticket_mentions", "ticket_relations", "ticket_links",
        "ticket_people", "ticket_settings", "ticket_reasons", "ticket_category_links",
    ):  # fmt: skip
        connection.execute(text(f"DELETE FROM mod_tkt.{table}"))  # noqa: S608
    connection.execute(
        text(
            "ALTER TABLE mod_tkt.ticket_confirmations "
            "ENABLE TRIGGER ticket_confirmations_settled"
        )
    )
    connection.execute(
        text(
            "UPDATE mod_tkt.tickets SET category_id = NULL, "
            "description_internal = true, close_count = 0, quiet = false, "
            "priority_source = 'chosen', team_source = 'chosen', "
            "assignee_source = 'person'"
        )
    )
    connection.execute(text("DELETE FROM mod_tkt.ticket_categories"))
    connection.execute(
        text("UPDATE mod_tkt.ticket_comments SET edited_at = NULL, deleted_at = NULL")
    )

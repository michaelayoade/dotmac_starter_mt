"""PostgreSQL: an access server that already has sessions gets one counting
connection at the upgrade, in every organisation, once (nac_0011)."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.past_the_orm import write_past_the_orm

ROOT = Path(__file__).resolve().parent.parent
LOCATIONS = [
    ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
    ROOT / "packages/dotmac-customers/src/dotmac_customers/migrations/versions",
    ROOT
    / "packages/dotmac-network-access/src/dotmac_network_access/migrations/versions",
]
BEFORE = "nac_0010_report_withheld"
STEP = "nac_0011_counting_at_upgrade"

_SESSION = text(
    "INSERT INTO mod_netaccess.sessions (id, tenant_id, subject_ref, nas_ref,"
    " session_ref, state, started_at, last_seen_at, input_octets, output_octets,"
    " connection_ref) VALUES (gen_random_uuid(), :tenant, :login, :nas, :number,"
    " :state, now() - make_interval(days => :days + 90),"
    " now() - make_interval(days => :days), 1, 1, :via)"
)
# server, connection, state, days since heard
ROWS = [
    # "dead" has more open sessions, none heard lately: "live" counts
    ("two", "dead", "active", 30),
    ("two", "dead", "active", 31),
    ("two", "live", "active", 1),
    # nothing open: the one heard last
    ("closed", "a", "closed", 20),
    ("closed", "b", "closed", 10),
    # heard later than "live" by a connection with nothing open: still the
    # newest report of that server
    ("two", "late", "closed", 0),
    # kept with no connection: nothing is chosen, the first report does
    ("empty", "", "active", 0),
]


def _url(base: str, database: str, user: str | None = None) -> str:
    prefix, _, _ = base.rpartition("/")
    if user:
        scheme, _, host = prefix.partition("://")
        prefix = f"{scheme}://{user}@{host.rpartition('@')[2]}"
    return f"{prefix}/{database}"


@pytest.fixture
def upgrading() -> Iterator[tuple[str, object]]:
    superuser = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv(
        "TEST_DATABASE_URL"
    )
    if not superuser:
        pytest.skip("PostgreSQL URL required")
    name = f"counting_{uuid.uuid4().hex[:12]}"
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
        from alembic.config import Config

        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        cfg.set_main_option("version_locations", " ".join(map(str, LOCATIONS)))
        os.environ["MIGRATION_DATABASE_URL"] = admin
        yield admin, cfg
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


def test_each_server_of_each_organisation_gets_one_counting_connection(
    upgrading,
) -> None:
    from alembic import command

    url, cfg = upgrading
    command.upgrade(cfg, BEFORE)
    tenants = (uuid.uuid4(), uuid.uuid4())
    admin = create_engine(url)
    with admin.begin() as connection:
        for index, tenant in enumerate(tenants):
            connection.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) "
                    "VALUES (:id, :slug, :slug)"
                ),
                {"id": tenant, "slug": f"c-{index}"},
            )
            for number, (nas, via, state, days) in enumerate(ROWS):
                said = {"tenant": tenant, "login": f"l{number}", "number": str(number)}
                said.update({"nas": nas, "via": via, "state": state, "days": days})
                write_past_the_orm(connection, _SESSION, said)

    def chosen() -> list[tuple[object, ...]]:
        found = []
        for tenant in tenants:
            with admin.begin() as connection:
                connection.execute(
                    text("SELECT set_config('app.current_tenant', :t, true)"),
                    {"t": str(tenant)},
                )
                found += [
                    (tenant, *row)
                    for row in connection.execute(
                        text(
                            "SELECT nas_ref, connection_ref, chosen_by, counts_from,"
                            " from_at = (SELECT max(s.last_seen_at)"
                            "  FROM mod_netaccess.sessions s"
                            "  WHERE s.tenant_id = c.tenant_id"
                            "  AND s.nas_ref = c.nas_ref)"
                            " FROM mod_netaccess.counting_connections c"
                            " WHERE tenant_id = :t ORDER BY 1"
                        ),
                        {"t": tenant},
                    )
                ]
        return found

    command.upgrade(cfg, STEP)
    expected = [
        # the choice is dated at the server's newest report, heard by another
        # connection or not
        (tenant, nas, via, "upgrade", None, True)
        for tenant in tenants
        for nas, via in (("closed", "b"), ("two", "live"))
    ]
    assert chosen() == expected
    # taken back and run again, as after a stop halfway: the same, once
    command.downgrade(cfg, BEFORE)
    assert chosen() == []
    command.upgrade(cfg, STEP)
    assert chosen() == expected
    admin.dispose()


def test_an_upgrade_stopped_halfway_leaves_nothing(upgrading) -> None:
    """A12 for who counts: the second organisation's row is refused."""
    from alembic import command

    url, cfg = upgrading
    command.upgrade(cfg, BEFORE)
    tenants = (uuid.uuid4(), uuid.uuid4())
    admin = create_engine(url)
    with admin.begin() as connection:
        for index, tenant in enumerate(tenants):
            connection.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) "
                    "VALUES (:id, :slug, :slug)"
                ),
                {"id": tenant, "slug": f"h-{index}"},
            )
            said = {"tenant": tenant, "login": "l", "number": "1", "nas": "two"}
            said.update({"via": "live", "state": "active", "days": 0})
            write_past_the_orm(connection, _SESSION, said)
        connection.execute(
            text(
                "CREATE FUNCTION public.refuse_one() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN "
                f"IF NEW.tenant_id = '{tenants[1]}' THEN RAISE 'refused'; END IF; "
                "RETURN NEW; END $$"
            )
        )
        connection.execute(
            text(
                "CREATE TRIGGER refuse_one BEFORE INSERT ON "
                "mod_netaccess.counting_connections FOR EACH ROW "
                "EXECUTE FUNCTION public.refuse_one()"
            )
        )

    def state() -> tuple[object, ...]:
        with admin.begin() as connection:
            at = connection.scalars(
                text("SELECT version_num FROM public.alembic_version")
            ).all()
            forced = connection.scalars(
                text(
                    "SELECT relforcerowsecurity FROM pg_class WHERE oid IN ("
                    "'mod_netaccess.sessions'::regclass, "
                    "'mod_netaccess.counting_connections'::regclass)"
                )
            ).all()
        rows = 0
        for tenant in tenants:
            with admin.begin() as connection:
                connection.execute(
                    text("SELECT set_config('app.current_tenant', :t, true)"),
                    {"t": str(tenant)},
                )
                rows += connection.scalar(
                    text(
                        "SELECT count(*) FROM mod_netaccess.counting_connections"
                        " WHERE tenant_id = :t"
                    ),
                    {"t": tenant},
                )
        return BEFORE in at, STEP in at, forced, rows

    with pytest.raises(DBAPIError, match="refused"):
        command.upgrade(cfg, STEP)
    assert state() == (True, False, [True, True], 0)
    with admin.begin() as connection:
        connection.execute(
            text("DROP TRIGGER refuse_one ON mod_netaccess.counting_connections")
        )
    command.upgrade(cfg, STEP)
    assert state() == (False, True, [True, True], 2)
    admin.dispose()

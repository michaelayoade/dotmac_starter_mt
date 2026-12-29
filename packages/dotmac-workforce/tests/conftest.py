"""The module's own tests: the kernel and this package, plus a throwaway
PostgreSQL named by TEST_DATABASE_URL (a superuser URL; the database
`w1_test` is created here and dropped at the end)."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://unit-test:unit-test@127.0.0.1:59999/unit-test"
)
HERE = Path(__file__).resolve().parent
DB_NAME = os.environ.get("WORKFORCE_TEST_DB", "w1_test")
#: Roles are shared by the whole server, so migrations run under this lock.
LOCK_DIR = Path(
    os.environ.get(
        "WORKFORCE_MIGRATION_LOCK",
        "/private/tmp/claude-501/s/006397042439/scratchpad/j1.lock",
    )
)


def _url(base: str, database: str, user: str | None = None) -> str:
    head, _, _ = base.rpartition("/")
    if user is not None:
        scheme, _, rest = head.partition("://")
        host = rest.rpartition("@")[2]
        head = f"{scheme}://{user}@{host}"
    return f"{head}/{database}"


def _stale(lock: Path) -> bool:
    """A lock whose owner process is gone (a lock naming no owner is not stale)."""
    try:
        pid = int((lock / "pid").read_text())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _drop(lock: Path) -> None:
    for child in lock.glob("*"):
        child.unlink(missing_ok=True)
    with suppress(OSError):
        lock.rmdir()


@contextmanager
def _migration_lock() -> Iterator[None]:
    """Held only around a migration. The owner's pid is written inside; a lock
    whose owner is dead is taken over."""
    deadline = time.monotonic() + 600
    while True:
        try:
            LOCK_DIR.mkdir()
            (LOCK_DIR / "pid").write_text(str(os.getpid()))
            break
        except FileExistsError:
            if _stale(LOCK_DIR):
                _drop(LOCK_DIR)
                continue
            if time.monotonic() > deadline:
                raise RuntimeError(
                    "the migration lock is held; not forcing it"
                ) from None
            time.sleep(1)
    try:
        yield
    finally:
        _drop(LOCK_DIR)


def alembic_config(admin_url: str):  # type: ignore[no-untyped-def]
    import dotmac_kernel
    import dotmac_workforce
    from alembic.config import Config

    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    kernel_versions = Path(dotmac_kernel.__file__).parent / "migrations" / "versions"
    module_versions = Path(dotmac_workforce.__file__).parent / "migrations" / "versions"
    cfg = Config()
    cfg.set_main_option("script_location", str(HERE / "migration_env"))
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option(
        "version_locations",
        os.pathsep.join((str(kernel_versions), str(module_versions))),
    )
    return cfg


def superuser_url() -> str:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set; the assignment tests need PostgreSQL")
    return url


def make_database(name: str, superuser: str) -> tuple[str, str]:
    """A new database with the application roles set up: (admin, app) URLs."""
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    server.dispose()
    setup = create_engine(_url(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    return _url(superuser, name, "app_admin"), _url(superuser, name, "app_user")


def drop_database(name: str, superuser: str) -> None:
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    server.dispose()


@pytest.fixture(scope="session")
def databases() -> Iterator[tuple[Engine, Engine]]:
    """(admin engine, app_user engine) on a migrated, throwaway database."""
    from alembic import command

    superuser = superuser_url()
    admin_url, app_url = make_database(DB_NAME, superuser)
    with _migration_lock():
        command.upgrade(alembic_config(admin_url), "heads")
    admin = create_engine(admin_url)
    app = create_engine(app_url, pool_size=10)
    try:
        yield admin, app
    finally:
        admin.dispose()
        app.dispose()
        drop_database(DB_NAME, superuser)


@pytest.fixture
def admin_engine(databases: tuple[Engine, Engine]) -> Engine:
    return databases[0]


@pytest.fixture
def app_engine(databases: tuple[Engine, Engine]) -> Engine:
    return databases[1]


def add_tenant(admin: Engine, slug: str = "t") -> uuid.UUID:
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


@pytest.fixture
def tenant(admin_engine: Engine) -> uuid.UUID:
    return add_tenant(admin_engine)

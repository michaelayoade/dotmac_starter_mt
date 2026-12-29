"""A restored database passes every catalogue check a new one passes.

PostgreSQL prints some expressions differently after ``pg_dump`` and
``pg_restore``. A check that compares the printed text would then stop a restored
database at the next migration that runs it. Made-up data only.

The tools are ``pg_dump`` and ``pg_restore`` from the path, or those inside the
container named by ``TEST_PG_CONTAINER``.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_kernel import identity_provisioning
from dotmac_kernel.migrations import verify
from dotmac_kernel.migrations.catalog import audit_live_schemas
from dotmac_kernel.migrations.verify import PrerequisiteNotSatisfiedError
from dotmac_kernel.namespaces import NamespaceRegistry
from dotmac_kernel.prerequisites import (
    install_prerequisite_bindings,
    installed_bindings,
)
from dotmac_kernel.recycle_bin import require_hiding
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from app.assembly import assembly
from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

ROOT = Path(__file__).resolve().parents[1]
CONTAINER = os.environ.get("TEST_PG_CONTAINER", "")


def _server() -> URL:
    url = os.environ.get("TEST_MIGRATION_DATABASE_URL", "")
    if not url:
        pytest.skip("TEST_MIGRATION_DATABASE_URL is not set")
    return make_url(url)


def _tool(name: str, *arguments: str) -> list[str]:
    if CONTAINER:
        return ["docker", "exec", "-i", CONTAINER, name, "-U", "postgres", *arguments]
    if not shutil.which(name):
        pytest.fail(f"{name} is needed: put it on the path or set TEST_PG_CONTAINER")
    server = _server()
    connect = ["-h", server.host or "localhost", "-p", str(server.port or 5432)]
    return [name, *connect, "-U", server.username or "postgres", *arguments]


def _copy(source: str, target: str) -> None:
    env = {**os.environ, "PGPASSWORD": _server().password or ""}
    dumped = subprocess.run(  # noqa: S603 - fixed tools, made-up databases
        _tool("pg_dump", "-Fc", source), capture_output=True, check=True, env=env
    )
    subprocess.run(  # noqa: S603
        _tool("pg_restore", "--exit-on-error", "-d", target),
        input=dumped.stdout,
        check=True,
        env=env,
    )


@pytest.fixture(scope="module")
def databases() -> Iterator[tuple[str, str, str]]:
    """A new database at head, its restored copy, and a copy of the copy."""
    server = _server()
    names = tuple(f"restore_{part}_{uuid.uuid4().hex[:8]}" for part in "abc")
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            for name in names:
                connection.execute(
                    text(f'CREATE DATABASE "{name}" TEMPLATE template0 OWNER app_admin')
                )
        url = server.set(database=names[0]).render_as_string(hide_password=False)
        subprocess.run(  # noqa: S603 - this interpreter
            [sys.executable, "-m", "alembic", "upgrade", "heads"],
            cwd=ROOT,
            env={**os.environ, "MIGRATION_DATABASE_URL": url, "DATABASE_URL": url},
            check=True,
            capture_output=True,
        )
        _copy(names[0], names[1])
        _copy(names[1], names[2])
        yield names
    finally:
        with admin.connect() as connection:
            for name in names:
                connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()


def _registry(connection) -> NamespaceRegistry:
    """The composed modules whose schemas this database holds, with the planes
    the reference composition built."""
    live = set(
        connection.scalars(
            text("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'mod\\_%'")
        )
    )
    found = []
    for source in sorted((ROOT / "packages").glob("*/src/*/manifest.py")):
        module = importlib.import_module(f"{source.parent.name}.manifest")
        manifest = getattr(module, "module", None)
        if getattr(manifest, "db_schema", None) in live:
            found.append(manifest)
    assert {m.db_schema for m in found} == live
    codes = {m.code for m in found}
    return NamespaceRegistry.from_manifests(
        found, module_planes=[p for p in assembly.module_planes if p.module in codes]
    )


def _checks() -> dict[str, tuple[str, object]]:
    """Every verification, by name, with the login that runs it."""
    owner = "postgres"
    found: dict[str, tuple[str, object]] = {
        name: (owner, check) for name, check in verify.registered_verifiers().items()
    }
    found["identity provisioning catalogue"] = (
        "platform_api",
        identity_provisioning._catalog,
    )

    def recycle_bin(connection) -> None:
        with Session(connection) as db:
            require_hiding(db)

    def module_schemas(connection) -> None:
        problems = audit_live_schemas(connection, _registry(connection))
        assert problems == (), problems

    found["recycle bin storage"] = ("app_user", recycle_bin)
    found["module schema audit"] = (owner, module_schemas)
    return found


def _failures(database: str) -> dict[str, str]:
    server = _server()
    failed = {}
    for name, (login, check) in sorted(_checks().items()):
        url = server.set(database=database)
        if login != "postgres":
            url = url.set(username=login, password=login)
        engine = create_engine(url)
        try:
            with engine.connect() as connection:
                check(connection)
        except Exception as error:
            failed[name] = f"{type(error).__name__}: {error}"[:300]
        finally:
            engine.dispose()
    return failed


@pytest.mark.parametrize("which", [0, 1, 2], ids=["new", "restored", "restored twice"])
def test_every_verification_passes(databases, which: int) -> None:
    before = installed_bindings()
    try:
        install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
        failed = _failures(databases[which])
    finally:
        install_prerequisite_bindings(before)
    assert not failed, "\n".join(f"{n}: {e}" for n, e in sorted(failed.items()))


_CHANGED_RULES = [
    (
        "parties",
        "party_type::text = ANY (ARRAY[('person'::varchar)::text, "
        "('organization'::varchar)::text, ('robot'::varchar)::text])",
        "identity provisioning catalogue",
    ),
    (
        "parties",
        "party_type::text = 'person' OR party_type::text = 'organization'",
        "identity provisioning catalogue",
    ),
    (
        "domain_setting_history",
        "action::text = ANY (ARRAY[('create'::varchar)::text, "
        "('update'::varchar)::text])",
        "tenant_settings.v1",
    ),
    (
        "domain_setting_history",
        "action::text = ANY (ARRAY['create', 'update', 'delete'])",
        "tenant_settings.v1",
    ),
]


@pytest.mark.parametrize(("table", "rule", "check"), _CHANGED_RULES)
def test_any_other_spelling_is_refused(
    databases, table: str, rule: str, check: str
) -> None:
    verification = _checks()[check][1]
    engine = create_engine(_server().set(database=databases[2]))
    before = installed_bindings()
    try:
        install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
        with engine.connect() as connection:
            name = connection.scalar(
                text(
                    "SELECT conname FROM pg_constraint WHERE contype = 'c' "
                    "AND conrelid = CAST(:table AS regclass)"
                ),
                {"table": f"public.{table}"},
            )
            connection.execute(
                text(f'ALTER TABLE public.{table} DROP CONSTRAINT "{name}"')
            )
            connection.execute(
                text(
                    f'ALTER TABLE public.{table} ADD CONSTRAINT "{name}" CHECK ({rule})'
                )
            )
            with pytest.raises(
                (PrerequisiteNotSatisfiedError, ValueError), match="differ"
            ):
                verification(connection)
            connection.rollback()
    finally:
        install_prerequisite_bindings(before)
        engine.dispose()

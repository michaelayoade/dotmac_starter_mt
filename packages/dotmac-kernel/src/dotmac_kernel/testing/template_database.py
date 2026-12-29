# script-kind: developer-check
"""PostgreSQL test databases copied from a state that one run builds once.

Taken over from Sub's `scripts/ci/template_database.py`. A test asks for it::

    SPEC = TemplateSpec(build=migrate, inputs=(Path("alembic"), Path("alembic.ini")))
    # build(url, target); one template per target, e.g. also target="0041_before"

    with TemplateDatabases(superuser_url) as templates:
        with templates.copy(SPEC) as url:
            ...

Nothing here is a fixture, so no test is handed a copy it did not ask for. A
test whose claim is the act of building (a fresh install, a migration, a
downgrade, a role being created, a right on the database itself) keeps building
from nothing.

A copy carries the rights on schemas, tables, sequences, functions and policies.
It does not carry grants or settings on the database itself, so a state that has
any is refused (`TemplateRefused`); `rights_snapshot` compares a copy with a
fresh build. Roles belong to the whole server: a test that changes one may not
run beside another that is using a copy.

The template lives for one run (the processes of one pytest-xdist run share
it). It is built under another name, sealed against connections and only then
renamed, so a half-built one is never copied. Its name carries a digest of the
inputs, the build function, the installed packages and the server version. Each
run drops only what it made. Databases left by a killed run are removed by hand::

    python -m dotmac_kernel.testing.template_database \\
        --url-env TEST_DATABASE_URL --drop-older-than 24 [--apply]
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import metadata
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy.engine import URL, make_url

from dotmac_kernel.app_keys import CLONE_NAME, CLONE_PREFIX

__all__ = [
    "CLONE_PREFIX",
    "TEMPLATE_PREFIX",
    "TemplateDatabases",
    "TemplateRefused",
    "TemplateSpec",
    "content_key",
    "drop_stale_databases",
    "rights_snapshot",
]

TEMPLATE_PREFIX = "dotmac_test_tmpl_"
_MADE_BY = "dotmac_kernel.testing.template_database"
#: exactly what this module names, so nothing else is ever a candidate
_OWN_NAME = re.compile(
    rf"^({TEMPLATE_PREFIX}[0-9a-f]{{8}}_[0-9a-f]{{16}}(_building)?" rf"|{CLONE_NAME})$"
)


class TemplateRefused(RuntimeError):
    """The built state cannot be copied faithfully or safely."""


@dataclass(frozen=True)
class TemplateSpec:
    """One state: how to build it, and what its content depends on."""

    #: Given the URL of an empty database and `target`, brings it there.
    build: Callable[[URL, str], None]
    #: Files and folders whose contents decide the state (migrations, config).
    inputs: tuple[Path, ...]
    #: The revision the state stands at; each target is a template of its own.
    target: str = "heads"
    #: Owner of the database and of every copy; the server's default if None.
    owner: str | None = None


def _packages() -> list[str]:
    found = []
    for dist in metadata.distributions():
        record = (dist.read_text("RECORD") or "").encode()
        digest = hashlib.sha256(record).hexdigest()
        found.append(f"{dist.metadata['Name']}=={dist.version}:{digest}")
    return sorted(found)


def content_key(spec: TemplateSpec, server_version: str) -> str:
    """A digest of everything the state is made from. Never a date."""
    digest = hashlib.sha256()

    def add(value: str | bytes) -> None:
        data = value.encode() if isinstance(value, str) else value
        digest.update(len(data).to_bytes(8, "big") + data)

    for root in spec.inputs:
        if not root.exists():
            raise TemplateRefused(f"input does not exist: {root}")
        files = [root] if root.is_file() else sorted(root.rglob("*"))
        for file in files:
            if file.is_file() and "__pycache__" not in file.parts:
                add(file.relative_to(root).as_posix() if file != root else root.name)
                add(file.read_bytes())
    add(inspect.getsource(spec.build))
    add(spec.target)
    add(spec.owner or "")
    add(server_version)
    for package in _packages():
        add(package)
    return digest.hexdigest()[:16]


def _run_token() -> str:
    # pytest-xdist gives all workers of one run the same id
    shared = os.environ.get("PYTEST_XDIST_TESTRUNUID") or uuid4().hex
    return hashlib.sha256(shared.encode()).hexdigest()[:8]


def _connect(url: URL) -> Any:
    import psycopg

    return psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False),
        autocommit=True,
    )


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _lease(admin: Any, name: str, token: str) -> None:
    said = json.dumps(
        {
            "created_by": _MADE_BY,
            "run_token": token,
            "created_at": datetime.now(UTC).isoformat(),
        }
    ).replace("'", "''")
    admin.execute(f"COMMENT ON DATABASE {_quoted(name)} IS '{said}'")


def _end_sessions(admin: Any, name: str) -> None:
    admin.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = %s AND pid <> pg_backend_pid()",
        (name,),
    )


def _drop(admin: Any, name: str) -> None:
    if not _exists(admin, name):
        return
    admin.execute(f"ALTER DATABASE {_quoted(name)} WITH ALLOW_CONNECTIONS true")
    _end_sessions(admin, name)
    admin.execute(f"DROP DATABASE IF EXISTS {_quoted(name)}")


def _exists(admin: Any, name: str) -> bool:
    return bool(
        admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
        ).fetchone()
    )


def _create(admin: Any, name: str, owner: str | None, template: str | None) -> None:
    command = f"CREATE DATABASE {_quoted(name)}"
    if template:
        command += f" TEMPLATE {_quoted(template)}"
    if owner:
        command += f" OWNER {_quoted(owner)}"
    admin.execute(command)


def _seal(admin: Any, name: str) -> None:
    """Refuse further connections, end the present ones, then count: zero."""
    admin.execute(f"ALTER DATABASE {_quoted(name)} WITH ALLOW_CONNECTIONS false")
    for _ in range(50):
        _end_sessions(admin, name)
        row = admin.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = %s", (name,)
        ).fetchone()
        if not row[0]:
            break
        admin.execute("SELECT pg_sleep(0.1)")
    else:
        raise TemplateRefused(f"{name} still has sessions after sealing")
    row = admin.execute(
        "SELECT d.datacl IS NOT NULL, EXISTS (SELECT 1 FROM pg_db_role_setting s "
        "WHERE s.setdatabase = d.oid) FROM pg_database d WHERE d.datname = %s",
        (name,),
    ).fetchone()
    found = [
        said
        for said, present in zip(("grants", "settings"), row, strict=True)
        if present
    ]
    if found:
        raise TemplateRefused(
            f"the state has {' and '.join(found)} on the database itself, which a "
            "copy does not carry: these tests keep building from nothing"
        )


class TemplateDatabases:
    """The templates and copies of one run on one server.

    `server_url` needs the right to create databases and to end sessions.
    """

    def __init__(self, server_url: str | URL, run_token: str | None = None) -> None:
        self.base = make_url(server_url)
        self.token = run_token or _run_token()
        self._admin = _connect(self.base.set(database="postgres"))
        self._used: set[str] = set()
        self._copies: set[str] = set()

    def __enter__(self) -> TemplateDatabases:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _locked(self, name: str) -> Iterator[None]:
        self._admin.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (name,))
        try:
            yield
        finally:
            self._admin.execute(
                "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (name,)
            )

    def template_name(self, spec: TemplateSpec) -> str:
        version = self._admin.execute("SHOW server_version_num").fetchone()[0]
        return f"{TEMPLATE_PREFIX}{self.token}_{content_key(spec, version)}"

    def _ensure(self, spec: TemplateSpec, name: str) -> None:
        if name not in self._used:
            # held until close: the last user of a shared template drops it
            self._admin.execute(
                "SELECT pg_advisory_lock_shared(hashtextextended(%s, 1))", (name,)
            )
            self._used.add(name)
        row = self._admin.execute(
            "SELECT datallowconn FROM pg_database WHERE datname = %s", (name,)
        ).fetchone()
        if row:
            if row[0]:
                raise TemplateRefused(f"{name} accepts connections; not copying it")
            return
        building = f"{name}_building"
        _drop(self._admin, building)
        _create(self._admin, building, spec.owner, None)
        try:
            _lease(self._admin, building, self.token)
            spec.build(self.base.set(database=building), spec.target)
            _seal(self._admin, building)
            self._admin.execute(
                f"ALTER DATABASE {_quoted(building)} RENAME TO {_quoted(name)}"
            )
        except BaseException:
            _drop(self._admin, building)
            raise

    @contextmanager
    def copy(self, spec: TemplateSpec) -> Iterator[URL]:
        """A writable copy of the state, dropped afterwards."""
        name = self.template_name(spec)
        clone = f"{CLONE_PREFIX}{self.token}_{uuid4().hex[:12]}"
        with self._locked(name):
            self._ensure(spec, name)
            _create(self._admin, clone, spec.owner, name)
        self._copies.add(clone)
        try:
            _lease(self._admin, clone, self.token)
            yield self.base.set(database=clone)
        finally:
            _drop(self._admin, clone)
            self._copies.discard(clone)

    def close(self) -> None:
        for clone in sorted(self._copies):
            _drop(self._admin, clone)
        for name in sorted(self._used):
            with self._locked(name):
                self._admin.execute(
                    "SELECT pg_advisory_unlock_shared(hashtextextended(%s, 1))", (name,)
                )
                alone = self._admin.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 1))", (name,)
                ).fetchone()[0]
                if alone:
                    _drop(self._admin, name)
                    self._admin.execute(
                        "SELECT pg_advisory_unlock(hashtextextended(%s, 1))", (name,)
                    )
        self._used.clear()
        self._admin.close()


_USER_SCHEMA = "n.nspname NOT LIKE 'pg\\_%%' AND n.nspname <> 'information_schema'"

_RIGHTS = {
    "database": (
        "SELECT pg_get_userbyid(datdba), datacl::text[] FROM pg_database "
        "WHERE datname = current_database()"
    ),
    "database_settings": (
        "SELECT s.setrole::regrole::text, s.setconfig::text FROM pg_db_role_setting s "
        "JOIN pg_database d ON d.oid = s.setdatabase "
        "WHERE d.datname = current_database()"
    ),
    "schemas": (
        "SELECT n.nspname, pg_get_userbyid(n.nspowner), n.nspacl::text[] "  # noqa: S608 - constants
        f"FROM pg_namespace n WHERE {_USER_SCHEMA}"
    ),
    "relations": (
        "SELECT n.nspname, c.relname, c.relkind::text, pg_get_userbyid(c.relowner), "  # noqa: S608 - constants
        "c.relacl::text[], c.relrowsecurity, c.relforcerowsecurity "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE c.relkind IN ('r','p','v','m','S','f') AND {_USER_SCHEMA}"
    ),
    "columns": (
        "SELECT n.nspname, c.relname, a.attname, a.attacl::text[] FROM pg_attribute a "  # noqa: S608 - constants
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE a.attacl IS NOT NULL AND {_USER_SCHEMA}"
    ),
    "functions": (
        "SELECT n.nspname, p.proname, pg_get_function_identity_arguments(p.oid), "  # noqa: S608 - constants
        "pg_get_userbyid(p.proowner), p.proacl::text[], p.prosecdef, p.proconfig::text "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        f"WHERE {_USER_SCHEMA}"
    ),
    "types": (
        "SELECT n.nspname, t.typname, pg_get_userbyid(t.typowner), t.typacl::text[] "  # noqa: S608 - constants
        "FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
        f"WHERE t.typtype IN ('d','e') AND {_USER_SCHEMA}"
    ),
    "default_privileges": (
        "SELECT pg_get_userbyid(d.defaclrole), n.nspname, d.defaclobjtype::text, "
        "d.defaclacl::text[] FROM pg_default_acl d "
        "LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace"
    ),
    "policies": (
        "SELECT schemaname, tablename, policyname, permissive, roles::text[], cmd, "
        "qual, with_check FROM pg_policies"
    ),
    "extensions": (
        "SELECT e.extname, e.extversion, pg_get_userbyid(e.extowner), n.nspname "
        "FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace"
    ),
}


def rights_snapshot(url: str | URL) -> dict[str, list[str]]:
    """Who owns and may do what in one database, by name, for comparing two."""
    with _connect(make_url(url)) as connection:
        return {
            part: sorted(
                repr(
                    tuple(
                        sorted(value, key=str) if isinstance(value, list) else value
                        for value in row
                    )
                )
                for row in connection.execute(query, ()).fetchall()
            )
            for part, query in _RIGHTS.items()
        }


def drop_stale_databases(
    server_url: str | URL, *, older_than: timedelta, apply: bool = False
) -> list[tuple[str, str]]:
    """Operator maintenance: only idle, leased, old databases of this module."""
    report = []
    with _connect(make_url(server_url).set(database="postgres")) as admin:
        rows = admin.execute(
            "SELECT datname, shobj_description(oid, 'pg_database'), "
            "(SELECT count(*) FROM pg_stat_activity a WHERE a.datname = d.datname) "
            "FROM pg_database d ORDER BY 1"
        ).fetchall()
        for name, comment, sessions in rows:
            if not _OWN_NAME.match(name):
                continue
            try:
                lease = json.loads(comment or "")
                assert lease["created_by"] == _MADE_BY
                age = datetime.now(UTC) - datetime.fromisoformat(lease["created_at"])
            except (ValueError, KeyError, TypeError, AssertionError):
                report.append((name, "kept: no readable lease"))
                continue
            if sessions:
                report.append((name, "kept: in use"))
            elif age < older_than:
                report.append((name, "kept: too new"))
            elif not apply:
                report.append((name, "would drop"))
            else:
                _drop(admin, name)
                report.append((name, "dropped"))
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Databases left by killed test runs.")
    parser.add_argument("--url-env", required=True, help="variable holding the URL")
    parser.add_argument("--drop-older-than", type=float, required=True, metavar="HOURS")
    parser.add_argument("--apply", action="store_true", help="drop; default: report")
    args = parser.parse_args(argv)
    url = os.environ.get(args.url_env)
    if not url:
        parser.error(f"{args.url_env} is not set")
    for name, said in drop_stale_databases(
        url, older_than=timedelta(hours=args.drop_older_than), apply=args.apply
    ):
        print(f"{name}: {said}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

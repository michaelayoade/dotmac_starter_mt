"""The rights of a limited database login: one list, written out, checked against
the database itself.

A background runner signs in with a login of its own. The kernel, each module
and the app declare what that login may do (:class:`RightsPart`), together one
:class:`RunnerRights`. The app's migration writes the rights from the list
(:func:`grant_runner_rights`) and the runner, started as that login, compares the
list with what PostgreSQL's catalogue says it may do
(:func:`require_runner_rights`): one right too many or too few and it stays off.

What a finding says is the names of objects, columns and roles, never a value.
The repair of a right that reaches everyone is to take it away in a migration,
never to list it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Final

from sqlalchemy import Column, Table, text
from sqlalchemy.engine import Connection
from sqlalchemy.sql import visitors
from sqlalchemy.sql.elements import ClauseElement, TextClause
from sqlalchemy.sql.selectable import Alias

from dotmac_kernel.audit_columns import looks_secret

SELECT: Final = "SELECT"
INSERT: Final = "INSERT"
UPDATE: Final = "UPDATE"
DELETE: Final = "DELETE"
_BY_COLUMN: Final = (SELECT, INSERT, UPDATE, "REFERENCES")
_WHOLE: Final = (DELETE, "TRUNCATE", "TRIGGER")
PRIVILEGES: Final = (*_BY_COLUMN, *_WHOLE)
_WRITING: Final = frozenset({INSERT, UPDATE, DELETE, "TRUNCATE"})

#: Sign-in material, sessions and sealed values. A name that says it holds a
#: password, token or key is refused as well.
FORBIDDEN_TABLES: Final = frozenset(
    {
        "public.user_credentials",
        "public.auth_sessions",
        "public.platform_admins",
        "public.platform_sessions",
        "public.external_identity_bindings",
        "public.machine_credentials",
        "public.app_key_checks",
        "public.app_restores",
        "public.domain_setting_history",
    }
)
_READ_ONLY_TABLES: Final = frozenset({"public.domain_settings"})

#: What of the server itself a runner may never reach. A short fixed list:
#: comparing every catalogue grant with a clean server would break with each
#: PostgreSQL version.
_SERVER_TABLES: Final = (
    "pg_catalog.pg_authid",
    "pg_catalog.pg_statistic",
    "pg_catalog.pg_largeobject",
)
_SERVER_FUNCTIONS: Final = (
    "pg_catalog.pg_read_file(text)",
    "pg_catalog.pg_read_binary_file(text)",
    "pg_catalog.pg_ls_dir(text)",
    "pg_catalog.pg_stat_file(text)",
    "pg_catalog.lo_import(text)",
    "pg_catalog.lo_export(oid,text)",
)

_NAME: Final = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_VALUE: Final = re.compile(r"[a-z0-9_.:-]{1,120}")
_SIGNATURE: Final = re.compile(
    r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*\([a-z0-9_ ,\[\].]*\)"
)


class RunnerRightsError(RuntimeError):
    """The login does not hold exactly what the list says; ``findings`` names
    each difference."""

    def __init__(self, login: str, findings: list[str]) -> None:
        self.findings = tuple(findings)
        super().__init__(
            f"the rights of {login!r} are not those listed:\n  " + "\n  ".join(findings)
        )


def _need(ok: object, why: str) -> None:
    if not ok:
        raise ValueError(why)


def _table(name: str) -> str:
    schema, _, table = name.partition(".")
    _need(
        _NAME.fullmatch(schema) and _NAME.fullmatch(table),
        f"{name!r} is not a schema.table name",
    )
    return name


@dataclass(frozen=True, slots=True)
class Fence:
    """The login sees and changes only the listed rows: a restrictive row rule
    for this login. ``Fence("use_code", ("a",))`` allows values of one column,
    ``Fence(("module_code", "task_code"), (("a", "b"),))`` pairs of two."""

    columns: str | tuple[str, ...]
    rows: tuple[str | tuple[str, ...], ...]

    def __post_init__(self) -> None:
        columns = (
            (self.columns,) if isinstance(self.columns, str) else tuple(self.columns)
        )
        rows = {(r,) if isinstance(r, str) else tuple(r) for r in self.rows}
        _need(all(_NAME.fullmatch(c) for c in columns), "a column name is plain")
        _need(
            rows
            and all(
                len(row) == len(columns) and all(_VALUE.fullmatch(v) for v in row)
                for row in rows
            ),
            "a fence has plain values",
        )
        object.__setattr__(self, "columns", columns)
        object.__setattr__(self, "rows", tuple(sorted(rows)))

    @property
    def condition(self) -> str:
        one = self.columns[0]
        if len(self.columns) == 1:
            values = [f"'{row[0]}'" for row in self.rows]
            if len(values) == 1:
                return f"{one} = {values[0]}"
            return f"{one} = ANY (ARRAY[{', '.join(values)}])"
        return " OR ".join(
            "("
            + " AND ".join(
                f"{c} = '{v}'" for c, v in zip(self.columns, row, strict=True)
            )
            + ")"
            for row in self.rows
        )


@dataclass(frozen=True, slots=True)
class TableRight:
    """``privileges`` on a table. ``columns`` empty is the whole table."""

    table: str
    privileges: tuple[str, ...]
    purpose: str
    columns: tuple[str, ...] = ()
    fence: Fence | None = None

    def __post_init__(self) -> None:
        _table(self.table)
        _need(self.purpose.strip(), f"{self.table}: say what the right is for")
        _need(
            self.privileges and set(self.privileges) <= set(PRIVILEGES),
            f"{self.table}: a privilege is one of {', '.join(PRIVILEGES)}",
        )
        _need(
            not self.columns or set(self.privileges) <= set(_BY_COLUMN),
            f"{self.table}: {', '.join(_WHOLE)} is a right on a whole table",
        )
        _need(
            all(_NAME.fullmatch(c) for c in self.columns),
            f"{self.table}: a column name is plain",
        )


@dataclass(frozen=True, slots=True)
class FunctionPin:
    """A function that runs as its owner, known by facts of the catalogue."""

    signature: str
    purpose: str
    owner: str
    language: str
    settings: tuple[str, ...]
    #: Who else may execute it; ``public`` is everyone.
    executors: tuple[str, ...]
    body_md5: str

    def __post_init__(self) -> None:
        _need(_SIGNATURE.fullmatch(self.signature), f"{self.signature!r}: a function")


@dataclass(frozen=True, slots=True)
class FunctionRight:
    """EXECUTE on a function that runs as its caller."""

    signature: str
    purpose: str

    def __post_init__(self) -> None:
        _need(_SIGNATURE.fullmatch(self.signature), f"{self.signature!r}: a function")


@dataclass(frozen=True, slots=True)
class RightsPart:
    """What one owner of tables declares. ``framework`` is the kernel's and the
    modules' own tables, which may be listed whole; an app names every column it
    reads. Only ``kernel`` and ``durable_timers`` pin owner-run functions."""

    owner: str
    schemas: tuple[str, ...] = ()
    tables: tuple[TableRight, ...] = ()
    functions: tuple[FunctionRight, ...] = ()
    pins: tuple[FunctionPin, ...] = ()
    framework: bool = False

    def __post_init__(self) -> None:
        _need(all(_NAME.fullmatch(s) for s in self.schemas), "a schema name is plain")
        _need(
            not self.pins or self.owner in ("kernel", "durable_timers"),
            f"{self.owner}: only the kernel and the timers pin owner-run functions",
        )
        for right in self.tables:
            _refuse_forbidden(right)
            _need(
                self.framework or right.columns or SELECT not in right.privileges,
                f"{right.table}: name the columns that are read",
            )


def _refuse_forbidden(right: TableRight) -> None:
    name = right.table
    _need(
        name not in FORBIDDEN_TABLES and not looks_secret(name.partition(".")[2]),
        f"{name}: sign-in and secret tables are in no runner's list",
    )
    _need(
        name not in _READ_ONLY_TABLES or set(right.privileges) == {SELECT},
        f"{name}: a runner only reads it",
    )
    for column in right.columns:
        _need(
            not looks_secret(column),
            f"{name}.{column}: a secret is in no runner's list",
        )


@dataclass(frozen=True, slots=True)
class RunnerRights:
    """The whole list of one login."""

    login: str
    parts: tuple[RightsPart, ...] = field(default=())

    def __post_init__(self) -> None:
        _need(_NAME.fullmatch(self.login), f"{self.login!r} is not a login name")
        fenced = [r.table for r in self._all_tables() if r.fence]
        _need(len(fenced) == len(set(fenced)), "one fence for each table")
        signatures = [p.signature for part in self.parts for p in part.pins]
        _need(len(signatures) == len(set(signatures)), "one pin for each function")

    def _all_tables(self) -> Iterator[TableRight]:
        for part in self.parts:
            yield from part.tables

    @property
    def schemas(self) -> frozenset[str]:
        named = {s for part in self.parts for s in part.schemas}
        return frozenset(
            named | {r.table.partition(".")[0] for r in self._all_tables()}
        )

    @property
    def tables(self) -> dict[tuple[str, str], frozenset[str]]:
        """(table, privilege) to the columns; empty is the whole table."""
        found: dict[tuple[str, str], frozenset[str]] = {}
        for right in self._all_tables():
            for privilege in right.privileges:
                key = (right.table, privilege)
                columns = frozenset(right.columns)
                before = found.get(key)
                if before is not None:
                    columns = before | columns if before and columns else frozenset()
                found[key] = columns
        return found

    @property
    def fences(self) -> dict[str, Fence]:
        return {r.table: r.fence for r in self._all_tables() if r.fence}

    @property
    def functions(self) -> frozenset[str]:
        return frozenset(f.signature for p in self.parts for f in p.functions)

    @property
    def pins(self) -> dict[str, FunctionPin]:
        return {pin.signature: pin for part in self.parts for pin in part.pins}


def _policy(login: str) -> str:
    return f"{login}_fence"[:63]


def kernel_part(*, event_types: Iterable[str]) -> RightsPart:
    """What the kernel's tables give a runner: the person's rights and settings
    to read, activity lines to add, and events of ``event_types`` only."""
    return RightsPart(
        owner="kernel",
        framework=True,
        schemas=("public",),
        tables=(
            TableRight("public.tenants", (SELECT,), "the organisations to serve"),
            TableRight("public.parties", (SELECT,), "the person who asked, today"),
            TableRight("public.roles", (SELECT,), "that person's rights"),
            TableRight("public.party_role_grants", (SELECT,), "that person's rights"),
            TableRight("public.domain_settings", (SELECT,), "limits; no secret one"),
            TableRight("public.audit_events", (SELECT, INSERT), "activity lines"),
            TableRight(
                "public.outbox_events",
                (SELECT, INSERT, UPDATE, DELETE),
                "wake-ups and results; delete for the purge of its own",
                fence=Fence("event_type", tuple(event_types)),
            ),
        ),
        functions=(FunctionRight("public.app_current_tenant_id()", "every row rule"),),
    )


def grant_statements(rights: RunnerRights) -> list[str]:
    """The SQL that writes the list: every name is checked on declaration."""
    login = rights.login
    made = [f"GRANT USAGE ON SCHEMA {s} TO {login}" for s in sorted(rights.schemas)]
    for (table, privilege), columns in sorted(rights.tables.items()):
        named = f" ({', '.join(sorted(columns))})" if columns else ""
        made.append(f"GRANT {privilege}{named} ON {table} TO {login}")
    for signature in sorted({*rights.functions, *rights.pins}):
        made.append(f"GRANT EXECUTE ON FUNCTION {signature} TO {login}")
    for table, fence in sorted(rights.fences.items()):
        made.append(
            f"CREATE POLICY {_policy(login)} ON {table} AS RESTRICTIVE FOR ALL "
            f"TO {login} USING ({fence.condition}) WITH CHECK ({fence.condition})"
        )
    return made


def revoke_statements(rights: RunnerRights) -> list[str]:
    """The way back of :func:`grant_statements`."""
    login = rights.login
    made = [
        f"DROP POLICY IF EXISTS {_policy(login)} ON {table}"
        for table in sorted(rights.fences)
    ]
    for signature in sorted({*rights.functions, *rights.pins}):
        made.append(f"REVOKE EXECUTE ON FUNCTION {signature} FROM {login}")
    for (table, privilege), columns in sorted(rights.tables.items()):
        named = f" ({', '.join(sorted(columns))})" if columns else ""
        made.append(f"REVOKE {privilege}{named} ON {table} FROM {login}")
    made += [f"REVOKE USAGE ON SCHEMA {s} FROM {login}" for s in sorted(rights.schemas)]
    return made


_HELD: Final = """
SELECT count(*) FROM pg_catalog.pg_shdepend d
JOIN pg_catalog.pg_roles r ON r.oid = d.refobjid
WHERE d.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass
  AND r.rolname = :login AND d.dbid IN (0, (SELECT oid FROM pg_catalog.pg_database
      WHERE datname = pg_catalog.current_database()))
"""


def grant_runner_rights(connection: Connection, rights: RunnerRights) -> None:
    """Write the list, in the app's migration. Refused when the login is missing
    or already holds or owns anything: what it has is then not from this list."""
    role = connection.execute(
        text("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :login"),
        {"login": rights.login},
    ).scalar()
    if role is None:
        raise RunnerRightsError(rights.login, ["missing: the login itself"])
    if connection.execute(text(_HELD), {"login": rights.login}).scalar():
        raise RunnerRightsError(
            rights.login, ["extra: the login already holds or owns something"]
        )
    for statement in grant_statements(rights):
        connection.execute(text(statement))


def revoke_runner_rights(connection: Connection, rights: RunnerRights) -> None:
    for statement in revoke_statements(rights):
        connection.execute(text(statement))


_USER_SCHEMA: Final = (
    "n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp%'"
)


@contextmanager
def _catalogue(connection: Connection) -> Iterator[None]:
    """Names are written out in full: nothing depends on the session's path."""
    if not connection.in_transaction():
        connection.begin()
    nested = connection.begin_nested()
    try:
        connection.execute(text("SET LOCAL search_path = ''"))
        yield
    finally:
        nested.rollback()


def _rows(connection: Connection, sql: str, **given: object) -> list:
    return list(connection.execute(text(sql), given))


def _identity(connection: Connection, login: str) -> list[str]:
    session, current = _rows(connection, "SELECT session_user, current_user")[0]
    if not session == current == login:
        return [f"extra: signed in as {session}, acting as {current}, not {login}"]
    found = []
    attributes = _rows(
        connection,
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
        "FROM pg_catalog.pg_roles WHERE rolname = current_user",
    )[0]
    for name, held in zip(
        ("SUPERUSER", "BYPASSRLS", "CREATEROLE", "CREATEDB", "REPLICATION"),
        attributes,
        strict=True,
    ):
        if held:
            found.append(f"extra: role attribute {name}")
    for (group,) in _rows(
        connection,
        "SELECT g.rolname FROM pg_catalog.pg_auth_members m "
        "JOIN pg_catalog.pg_roles g ON g.oid = m.roleid "
        "JOIN pg_catalog.pg_roles r ON r.oid = m.member "
        "WHERE r.rolname = current_user",
    ):
        found.append(f"extra: member of {group}")
    owned = _rows(
        connection,
        "SELECT count(*) FROM pg_catalog.pg_shdepend d JOIN pg_catalog.pg_roles r "
        "ON r.oid = d.refobjid WHERE d.deptype = 'o' AND r.rolname = current_user",
    )[0][0]
    if owned:
        found.append(f"extra: the login owns {owned} object(s)")
    if _rows(
        connection,
        "SELECT pg_catalog.has_database_privilege("
        "pg_catalog.current_database(), 'CREATE')",
    )[0][0]:
        found.append("extra: CREATE on the database")
    return found


def _schemas(connection: Connection, rights: RunnerRights) -> list[str]:
    found, used = [], set()
    for name, usage, create in _rows(
        connection,
        "SELECT n.nspname, pg_catalog.has_schema_privilege(n.oid, 'USAGE'), "  # noqa: S608  # nosec B608
        "pg_catalog.has_schema_privilege(n.oid, 'CREATE') "
        f"FROM pg_catalog.pg_namespace n WHERE {_USER_SCHEMA}",
    ):
        if usage:
            used.add(name)
        if create:
            found.append(f"extra: CREATE on schema {name}")
    found += [f"extra: USAGE on schema {s}" for s in sorted(used - rights.schemas)]
    found += [f"missing: USAGE on schema {s}" for s in sorted(rights.schemas - used)]
    return found


def _held_tables(connection: Connection) -> dict[tuple[str, str], frozenset[str]]:
    held: dict[tuple[str, str], frozenset[str]] = {}
    columns: dict[tuple[str, str], set[str]] = {}
    for privilege in PRIVILEGES:
        for (table,) in _rows(
            connection,
            "SELECT n.nspname || '.' || c.relname FROM pg_catalog.pg_class c "  # noqa: S608  # nosec B608
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            f"WHERE {_USER_SCHEMA} AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
            "AND pg_catalog.has_table_privilege(c.oid, :privilege)",
            privilege=privilege,
        ):
            held[table, privilege] = frozenset()
        if privilege not in _BY_COLUMN:
            continue
        for table, column in _rows(
            connection,
            "SELECT n.nspname || '.' || c.relname, a.attname "  # noqa: S608  # nosec B608
            "FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid "
            f"WHERE {_USER_SCHEMA} AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
            "AND a.attnum > 0 AND NOT a.attisdropped "
            "AND NOT pg_catalog.has_table_privilege(c.oid, :privilege) "
            "AND pg_catalog.has_column_privilege(c.oid, a.attnum, :privilege)",
            privilege=privilege,
        ):
            columns.setdefault((table, privilege), set()).add(column)
    held.update({key: frozenset(value) for key, value in columns.items()})
    return held


def _tables(connection: Connection, rights: RunnerRights) -> list[str]:
    wanted, held = rights.tables, _held_tables(connection)
    found = []
    for key in sorted(set(wanted) | set(held)):
        table, privilege = key
        if key not in wanted:
            on = ", ".join(f"{table}.{c}" for c in sorted(held[key])) or table
            found.append(f"extra: {privilege} on {on}")
        elif key not in held:
            found.append(f"missing: {privilege} on {table}")
        elif wanted[key] != held[key]:
            if not held[key]:
                found.append(f"extra: {privilege} on the whole of {table}")
            elif not wanted[key]:
                found.append(f"missing: {privilege} on the whole of {table}")
            else:
                for column in sorted(held[key] - wanted[key]):
                    found.append(f"extra: {privilege} on {table}.{column}")
                for column in sorted(wanted[key] - held[key]):
                    found.append(f"missing: {privilege} on {table}.{column}")
    return found


def _other_objects(connection: Connection, rights: RunnerRights) -> list[str]:
    found = []
    for (name,) in _rows(
        connection,
        "SELECT n.nspname || '.' || c.relname FROM pg_catalog.pg_class c "  # noqa: S608  # nosec B608
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE {_USER_SCHEMA} AND c.relkind = 'S' "
        "AND CASE WHEN c.relkind = 'S' THEN "
        "pg_catalog.has_sequence_privilege(c.oid, 'USAGE, SELECT, UPDATE') END",
    ):
        found.append(f"extra: a right on sequence {name}")
    listed = {table for table, _ in rights.tables}
    for name, _kind, options in _rows(
        connection,
        "SELECT n.nspname || '.' || c.relname, c.relkind, c.reloptions "  # noqa: S608  # nosec B608
        "FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE {_USER_SCHEMA} AND c.relkind = 'v'",
    ):
        if name in listed and "security_invoker=true" not in (options or []):
            found.append(f"extra: view {name} reads with its owner's rights")
    writable = sorted({t for t, p in rights.tables if p in _WRITING})
    writable = sorted(
        {*writable, *(t for t, p in _held_tables(connection) if p in _WRITING)}
    )
    for table, trigger in _rows(
        connection,
        "SELECT n.nspname || '.' || c.relname, t.tgname "
        "FROM pg_catalog.pg_trigger t "
        "JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid "
        "WHERE p.prosecdef AND NOT t.tgisinternal "
        "AND n.nspname || '.' || c.relname = ANY(:tables)",
        tables=writable,
    ):
        found.append(f"extra: owner-run trigger {trigger} on {table}")
    for table, rule in _rows(
        connection,
        "SELECT n.nspname || '.' || c.relname, r.rulename "
        "FROM pg_catalog.pg_rewrite r "
        "JOIN pg_catalog.pg_class c ON c.oid = r.ev_class "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        "WHERE r.rulename <> '_RETURN' "
        "AND n.nspname || '.' || c.relname = ANY(:tables)",
        tables=writable,
    ):
        found.append(f"extra: rewrite rule {rule} on {table}")
    for schema, kind in _rows(
        connection,
        "SELECT coalesce(n.nspname, '*'), d.defaclobjtype "
        "FROM pg_catalog.pg_default_acl d "
        "LEFT JOIN pg_catalog.pg_namespace n ON n.oid = d.defaclnamespace, "
        "LATERAL pg_catalog.aclexplode(d.defaclacl) a "
        "LEFT JOIN pg_catalog.pg_roles r ON r.oid = a.grantee "
        "WHERE (a.grantee = 0 AND d.defaclobjtype <> 'T') "
        "OR r.rolname = current_user",
    ):
        found.append(f"extra: a default right of kind {kind} in schema {schema}")
    return found


_FUNCTIONS: Final = f"""
SELECT p.oid::pg_catalog.regprocedure::text,
       pg_catalog.pg_get_userbyid(p.proowner), l.lanname, p.proconfig,
       ARRAY(SELECT coalesce(r.rolname, 'public') FROM pg_catalog.aclexplode(
                 coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))) a
             LEFT JOIN pg_catalog.pg_roles r ON r.oid = a.grantee
             WHERE a.privilege_type = 'EXECUTE'),
       pg_catalog.md5(p.prosrc), p.prosecdef,
       pg_catalog.has_function_privilege(p.oid, 'EXECUTE')
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
JOIN pg_catalog.pg_language l ON l.oid = p.prolang
WHERE {_USER_SCHEMA}
"""  # noqa: S608  # nosec B608


def _functions(connection: Connection, rights: RunnerRights) -> list[str]:
    pins, listed = rights.pins, rights.functions
    found, held = [], set()
    for (
        signature,
        owner,
        language,
        settings,
        executors,
        body,
        as_owner,
        may,
    ) in _rows(connection, _FUNCTIONS):
        if not may:
            continue
        held.add(signature)
        pin = pins.get(signature)
        if pin is None:
            # A function that runs as its caller gives nothing the caller lacks.
            if as_owner:
                found.append(f"extra: EXECUTE on owner-run function {signature}")
            continue
        facts = {
            "owner": (owner, pin.owner),
            "owner-run": (as_owner, True),
            "language": (language, pin.language),
            "settings": (sorted(settings or []), sorted(pin.settings)),
            "who may execute it": (
                sorted(set(executors) - {rights.login, owner}),
                sorted(set(pin.executors) - {pin.owner}),
            ),
            "body": (body, pin.body_md5),
        }
        for what, (actual, pinned) in facts.items():
            if actual != pinned:
                found.append(f"changed: {what} of function {signature}")
    for signature in sorted((listed | set(pins)) - held):
        found.append(f"missing: EXECUTE on {signature}")
    return found


def _server(connection: Connection) -> list[str]:
    found = [
        f"extra: SELECT on {name}"
        for name in _SERVER_TABLES
        if _rows(
            connection,
            "SELECT pg_catalog.has_table_privilege(:name, 'SELECT')",
            name=name,
        )[0][0]
    ]
    found += [
        f"extra: EXECUTE on {name}"
        for name in _SERVER_FUNCTIONS
        if _rows(
            connection,
            "SELECT pg_catalog.has_function_privilege(:name, 'EXECUTE')",
            name=name,
        )[0][0]
    ]
    return found


def _plain(expression: str) -> str:
    """A row rule's condition without what PostgreSQL adds when it writes it."""
    without = re.sub(
        r"::(?:character varying|text|bpchar)(?:\[\])?", "", expression or ""
    )
    return re.sub(r"[()\s]", "", without)


def _fences(connection: Connection, rights: RunnerRights) -> list[str]:
    found = []
    for table, fence in sorted(rights.fences.items()):
        schema, _, name = table.partition(".")
        rows = _rows(
            connection,
            "SELECT c.relrowsecurity, p.polpermissive, p.polcmd, "
            "pg_catalog.pg_get_expr(p.polqual, p.polrelid), "
            "pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid), "
            "ARRAY(SELECT r.rolname FROM pg_catalog.pg_roles r "
            "      WHERE r.oid = ANY(p.polroles)) "
            "FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_catalog.pg_policy p ON p.polrelid = c.oid "
            "WHERE n.nspname = :schema AND c.relname = :name AND p.polname = :policy",
            schema=schema,
            name=name,
            policy=_policy(rights.login),
        )
        wanted = _plain(fence.condition)
        if not rows or not rows[0][0]:
            found.append(f"missing: the row fence of {table}")
            continue
        _, permissive, command, using, check, roles = rows[0]
        if (
            permissive
            or str(command) not in ("*", "b'*'")
            or list(roles) != [rights.login]
            or _plain(using) != wanted
            or _plain(check) != wanted
        ):
            found.append(f"changed: the row fence of {table}")
    return found


def _unseen(connection: Connection, rights: RunnerRights) -> list[str]:
    """A table the login reads where row security lets no rule apply to it: it
    would read nothing and say so to nobody."""
    reads = sorted({t for t, p in rights.tables if p == SELECT})
    return [
        f"missing: a row rule of {table} that applies to this login"
        for (table,) in _rows(
            connection,
            "SELECT n.nspname || '.' || c.relname FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relrowsecurity AND n.nspname || '.' || c.relname = ANY(:tables) "
            "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_policy p "
            "WHERE p.polrelid = c.oid AND p.polpermissive "
            "AND p.polcmd IN ('r', '*') AND (0 = ANY(p.polroles) OR EXISTS ("
            "SELECT 1 FROM pg_catalog.pg_roles r WHERE r.oid = ANY(p.polroles) "
            "AND r.rolname = current_user))) ORDER BY 1",
            tables=reads,
        )
    ]


def check_runner_rights(connection: Connection, rights: RunnerRights) -> list[str]:
    """Every difference between the list and what this session's login may do.
    Run as that login; empty is exactly the list."""
    with _catalogue(connection):
        found = _identity(connection, rights.login)
        if found and found[0].startswith("extra: signed in as"):
            return found
        for part in (
            _schemas,
            _tables,
            _other_objects,
            _functions,
            _fences,
            _unseen,
        ):
            found += part(connection, rights)
        found += _server(connection)
    return found


def require_runner_rights(connection: Connection, rights: RunnerRights) -> None:
    """:func:`check_runner_rights`, refusing when anything differs."""
    found = check_runner_rights(connection, rights)
    if found:
        raise RunnerRightsError(rights.login, found)


#: What else a runner checks before it starts, registered by the module that
#: needs it: given the declared login, raise when something signs in otherwise.
_START_CHECKS: list[Callable[[str], None]] = []


def register_start_check(check: Callable[[str], None]) -> None:
    if check not in _START_CHECKS:
        _START_CHECKS.append(check)


def run_start_checks(login: str) -> None:
    for check in tuple(_START_CHECKS):
        check(login)


def other_databases(connection: Connection) -> list[str]:
    """Other databases of this server the login may connect to. Named, not
    refused: taking that away is server set-up, not a migration of this app."""
    return [
        str(name)
        for (name,) in _rows(
            connection,
            "SELECT datname FROM pg_catalog.pg_database WHERE datallowconn "
            "AND NOT datistemplate AND datname <> pg_catalog.current_database() "
            "AND pg_catalog.has_database_privilege(datname, 'CONNECT') ORDER BY 1",
        )
    ]


def columns_read(statements: Iterable[ClauseElement]) -> set[tuple[str, str]]:
    """Every (table, column) the built statements read: output, filters, sorts,
    the person's own conditions and join keys. A test compares it with the list.
    Hand-written SQL inside a statement cannot be seen, so it is refused."""
    found: set[tuple[str, str]] = set()
    for statement in statements:
        for node in visitors.iterate(statement):
            if isinstance(node, TextClause) or getattr(node, "is_literal", False):
                raise ValueError("hand-written SQL: what it reads cannot be checked")
            if not isinstance(node, Column):
                continue
            table: object = node.table
            while isinstance(table, Alias):
                table = table.element
            if isinstance(table, Table):
                found.add((f"{table.schema or 'public'}.{table.name}", node.name))
    return found


__all__ = [
    "DELETE",
    "FORBIDDEN_TABLES",
    "Fence",
    "FunctionPin",
    "FunctionRight",
    "INSERT",
    "RightsPart",
    "RunnerRights",
    "RunnerRightsError",
    "SELECT",
    "TableRight",
    "UPDATE",
    "check_runner_rights",
    "columns_read",
    "grant_runner_rights",
    "grant_statements",
    "kernel_part",
    "other_databases",
    "register_start_check",
    "require_runner_rights",
    "revoke_runner_rights",
    "revoke_statements",
    "run_start_checks",
]

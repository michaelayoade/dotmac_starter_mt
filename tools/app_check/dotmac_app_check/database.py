"""Logins, rights and tables of an app's test database against Starter's.

Both databases are disposable test databases. Only catalogue rows are read, in
a read-only transaction.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from dotmac_app_check.checks import Finding
from dotmac_app_check.source import CheckFailed

_ROLES = """
SELECT rolname, rolsuper, rolbypassrls, rolcanlogin FROM pg_roles
WHERE rolname = ANY(:names)
"""
_TABLES = """
SELECT n.nspname, c.relname, c.relrowsecurity, c.relforcerowsecurity
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
"""
_GRANTS = """
SELECT table_schema, table_name, grantee, privilege_type
FROM information_schema.role_table_grants WHERE grantee = ANY(:names)
"""
# Has the login, directly or through any role, a way to alter or drop audit lines?
_AUDIT_WRITES = """
SELECT r.rolname, w.action, n.nspname, c.relname
FROM pg_roles r
CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN unnest(ARRAY['UPDATE', 'DELETE', 'TRUNCATE']) AS w(action)
WHERE r.rolname = ANY(:names) AND n.nspname = 'public'
  AND c.relname IN ('audit_events', 'platform_audit_events')
  AND (has_table_privilege(r.oid, c.oid, w.action)
       OR (w.action = 'UPDATE' AND has_any_column_privilege(r.oid, c.oid, w.action)))
"""


_COLUMNS = """
SELECT n.nspname AS "schema", c.relname AS "table", a.attname AS name,
  coalesce(b.typname, t.typname) AS type,
  EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conrelid = c.oid
    AND k.contype = 'f' AND a.attnum = ANY(k.conkey)) AS foreign_key,
  -- unique by itself, or within a scope named by ids
  EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = c.oid AND i.indisunique
    AND a.attnum = ANY(i.indkey::int2[])
    AND NOT EXISTS (SELECT 1 FROM unnest(i.indkey::int2[]) AS k(n)
      JOIN pg_attribute o ON o.attrelid = c.oid AND o.attnum = k.n
      WHERE k.n <> a.attnum AND o.atttypid <> 'uuid'::regtype)) AS "unique",
  (a.attidentity <> '' OR coalesce(pg_get_expr(d.adbin, d.adrelid), '')
    LIKE '%nextval(%') AS sequenced,
  -- the other columns of each whole unique rule it is in, and the table's references
  CASE WHEN coalesce(b.typname, t.typname) IN ('int2', 'int4', 'int8') THEN
    (SELECT json_agg((SELECT coalesce(json_agg(json_build_array(o.attname,
        o.attnotnull)), '[]') FROM pg_attribute o WHERE o.attrelid = c.oid
        AND o.attnum = ANY(i.keys) AND o.attnum <> a.attnum))
      FROM (SELECT (x.indkey::int2[])[0:x.indnkeyatts - 1] AS keys FROM pg_index x
        WHERE x.indrelid = c.oid AND x.indisunique AND x.indisvalid
        AND x.indpred IS NULL) i
      WHERE a.attnum = ANY(i.keys) AND NOT 0 = ANY(i.keys)) END AS unique_beside,
  CASE WHEN coalesce(b.typname, t.typname) IN ('int2', 'int4', 'int8') THEN
    (SELECT json_agg(json_build_array(f.relname, (SELECT json_agg(o.attname)
        FROM pg_attribute o WHERE o.attrelid = c.oid AND o.attnum = ANY(k.conkey))))
      FROM pg_constraint k JOIN pg_class f ON f.oid = k.confrelid
      WHERE k.conrelid = c.oid AND k.contype = 'f') END AS refers,
  (SELECT string_agg(p.prosrc, ' ') FROM pg_trigger g JOIN pg_proc p
    ON p.oid = g.tgfoid WHERE g.tgrelid = c.oid AND NOT g.tgisinternal) AS triggers
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_type t ON t.oid = a.atttypid
LEFT JOIN pg_type b ON b.oid = t.typbasetype
LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
  AND a.attnum > 0 AND NOT a.attisdropped
  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
ORDER BY 1, 2, 3
"""


def columns(url: str) -> list[dict]:
    """Every column of the app's migrated test database, with what fills it."""
    try:
        from sqlalchemy import create_engine, text
    except ImportError as error:  # pragma: no cover - the extra is not installed
        raise CheckFailed("install dotmac-app-check[database]") from error
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = [dict(r) for r in conn.execute(text(_COLUMNS)).mappings()]
    except Exception as error:
        # The message could carry the connection string.
        raise CheckFailed(f"database not readable: {type(error).__name__}") from None
    finally:
        engine.dispose()
    if not rows:
        raise CheckFailed("the database has no tables: migrate it first")
    for row in rows:
        source = row.pop("triggers") or ""
        assigned = rf'\bnew\."?{re.escape(row["name"])}"?\s*:?='
        row["set_by_trigger"] = bool(re.search(assigned, source, re.IGNORECASE))
    return rows


def snapshot(url: str, logins: list[str]) -> dict:
    try:
        from sqlalchemy import create_engine, text
    except ImportError as error:  # pragma: no cover - the extra is not installed
        raise CheckFailed("install dotmac-app-check[database]") from error
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            names = {"names": logins}
            return {
                "roles": {
                    r[0]: [r[1], r[2], r[3]] for r in conn.execute(text(_ROLES), names)
                },
                "tables": {
                    f"{r[0]}.{r[1]}": [r[2], r[3]] for r in conn.execute(text(_TABLES))
                },
                "audit_writes": sorted(
                    f"{r[0]} {r[1]} {r[2]}.{r[3]}"
                    for r in conn.execute(text(_AUDIT_WRITES), names)
                ),
                "grants": sorted(
                    f"{r[2]} {r[3]} {r[0]}.{r[1]}"
                    for r in conn.execute(text(_GRANTS), names)
                ),
            }
    except Exception as error:
        # The message could carry the connection string.
        raise CheckFailed(f"database not readable: {type(error).__name__}") from None
    finally:
        engine.dispose()


def differences(app: dict, starter: dict, names: set[str]) -> Iterator[Finding]:
    """`names` are Starter's table names."""
    for role, attributes in sorted(starter["roles"].items()):
        if app["roles"].get(role) != attributes:
            yield Finding("database", "login", role)
    shared = {t for t in starter["tables"] if t in app["tables"]}
    for table in sorted(set(starter["tables"]) - shared):
        yield Finding("database", "not-installed", table)
    for table in sorted(shared):
        if app["tables"][table] != starter["tables"][table]:
            yield Finding("database", "row-security", table)
    # An app login only adds and reads audit lines. Starter's administrator (a
    # superuser or one that bypasses row security) owns the tables.
    for write in app.get("audit_writes", ()):
        if not any(starter["roles"].get(write.split(" ", 1)[0], ())[:2]):
            yield Finding("database", "audit-writable", write)
    theirs, ours = set(app["grants"]), set(starter["grants"])
    for grant in sorted(theirs ^ ours):
        if grant.rsplit(" ", 1)[1] in shared:
            rule = "extra-right" if grant in theirs else "missing-right"
            yield Finding("database", rule, grant)
    for table in sorted(set(app["tables"]) - set(starter["tables"])):
        if table.split(".", 1)[1] in names:
            yield Finding("database", "starter-table-name", table)

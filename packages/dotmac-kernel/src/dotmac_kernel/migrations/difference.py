"""Where the program and the database don't say the same, one line each.

The program's side is not interpreted: its tables, and the statements of their
:class:`~dotmac_kernel.doctype.TableRules`, are built in scratch schemas inside
a savepoint that is always rolled back, and read back with the same catalogue
queries as the real tables. PostgreSQL words both sides.

Compared: columns (type, required, default, comment), check texts, primary, unique,
exclusion and foreign keys (column order, target schema, what a delete does),
indexes, triggers (with their function's text), row security, policies, and
table and column grants to anyone but the owner.

Also: collation, key triggers switched off, rules, invalid indexes, unlogged,
inheritance, the owner and the owner's own rights, and the functions the rules
call, against the text recorded here (:data:`_FUNCTIONS`), not against what the
database happens to hold. The owner and grants to ``app_admin`` or a superuser
are the migration role's and are not told apart.

Not compared: schema rights, default privileges, role attributes and
memberships, other functions, the text of views, and sequences.

A table's rights, triggers and policies the program doesn't declare are lines
too ("class wrong"), so that a change to one is a line not on the list.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from dotmac_kernel.doctype import protection_sql, rules_of

__all__ = ["CLASSES", "Line", "compare_with_list", "differences", "unclassed"]

NAME_ONLY: Final = "name only"
CLASS_WRONG: Final = "class wrong"
DATABASE_WRONG: Final = "database wrong"
INTENDED: Final = "intended"
CLASSES: Final = (DATABASE_WRONG, CLASS_WRONG, NAME_ONLY, INTENDED)

_Facts = dict[tuple[str, str], str]


@dataclass(frozen=True, slots=True)
class Line:
    #: A judgement, which a person may change on the list; not part of the line.
    cls: str
    table: str
    part: str
    name: str
    database: str
    program: str

    @property
    def key(self) -> str:
        return "\t".join(
            (self.table, self.part, self.name, self.database, self.program)
        )

    def __str__(self) -> str:
        return f"{self.cls}\t{self.key}"


#: Grantees and owners that stand for "whoever runs the migrations".
_MIGRATION_ROLE: Final = "(r.rolname = 'app_admin' OR r.rolsuper)"

_QUERIES: Final = (
    # part, SQL returning (name, value) for one table
    (
        "column",
        "SELECT attname, '' FROM pg_catalog.pg_attribute "
        "WHERE attrelid = :t AND attnum > 0 AND NOT attisdropped",
    ),
    (
        "type",
        "SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod) || "
        "coalesce((SELECT ' collate ' || c.collname FROM pg_catalog.pg_collation c "
        "JOIN pg_catalog.pg_type y ON y.oid = a.atttypid WHERE c.oid = "
        "a.attcollation AND a.attcollation <> y.typcollation), '') "
        "FROM pg_catalog.pg_attribute a "
        "WHERE a.attrelid = :t AND a.attnum > 0 AND NOT a.attisdropped",
    ),
    (
        "required",
        "SELECT attname, attnotnull::text FROM pg_catalog.pg_attribute "
        "WHERE attrelid = :t AND attnum > 0 AND NOT attisdropped",
    ),
    (
        "default",
        "SELECT a.attname, a.attgenerated::text || a.attidentity::text || ' ' || "
        "coalesce(pg_catalog.pg_get_expr(d.adbin, d.adrelid), '') "
        "FROM pg_catalog.pg_attribute a LEFT JOIN pg_catalog.pg_attrdef d "
        "ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
        "WHERE a.attrelid = :t AND a.attnum > 0 AND NOT a.attisdropped "
        "AND (d.oid IS NOT NULL OR a.attidentity::text <> '')",
    ),
    (
        "comment",
        "SELECT a.attname, pg_catalog.col_description(a.attrelid, a.attnum) "
        "FROM pg_catalog.pg_attribute a WHERE a.attrelid = :t AND a.attnum > 0 "
        "AND NOT a.attisdropped "
        "AND pg_catalog.col_description(a.attrelid, a.attnum) IS NOT NULL",
    ),
    *(
        (
            part,
            "SELECT conname, pg_catalog.pg_get_constraintdef(oid) "  # noqa: S608
            "FROM pg_catalog.pg_constraint WHERE conrelid = :t "
            f"AND contype = '{code}'",
        )
        for part, code in (
            ("check", "c"),
            ("primary", "p"),
            ("unique", "u"),
            ("foreign", "f"),
            ("exclude", "x"),
        )
    ),
    (
        "index",
        "SELECT c.relname, pg_catalog.pg_get_indexdef(i.indexrelid) "
        "FROM pg_catalog.pg_index i JOIN pg_catalog.pg_class c "
        "ON c.oid = i.indexrelid WHERE i.indrelid = :t AND NOT EXISTS ("
        "SELECT 1 FROM pg_catalog.pg_constraint k WHERE k.conrelid = i.indrelid "
        "AND k.conindid = i.indexrelid AND k.contype IN ('p', 'u', 'x'))",
    ),
    (
        "invalid",
        "SELECT c.relname, 'invalid' FROM pg_catalog.pg_index i JOIN "
        "pg_catalog.pg_class c ON c.oid = i.indexrelid WHERE i.indrelid = :t "
        "AND NOT (i.indisvalid AND i.indisready)",
    ),
    (
        "keys",
        "SELECT coalesce(k.conname, g.tgname), 'triggers ' || "
        "pg_catalog.string_agg(g.tgenabled::text, '') FROM pg_catalog.pg_trigger g "
        "LEFT JOIN pg_catalog.pg_constraint k ON k.oid = g.tgconstraint "
        "WHERE g.tgrelid = :t AND g.tgisinternal AND g.tgenabled <> 'O' GROUP BY 1",
    ),
    (
        "rule",
        "SELECT rulename, pg_catalog.pg_get_ruledef(oid) || ' enabled=' || "
        "ev_enabled::text FROM pg_catalog.pg_rewrite "
        "WHERE ev_class = :t AND rulename <> '_RETURN'",
    ),
    (
        "storage",
        "SELECT '', 'persistence=' || relpersistence::text FROM pg_catalog.pg_class "
        "WHERE oid = :t AND relpersistence <> 'p'",
    ),
    (
        "inherits",
        "SELECT CASE WHEN inhrelid = :t THEN 'from ' || inhparent::regclass::text "
        "ELSE 'by ' || inhrelid::regclass::text END, 'inherits' "
        "FROM pg_catalog.pg_inherits WHERE inhrelid = :t OR inhparent = :t",
    ),
    (
        "owner",
        "SELECT '', CASE WHEN " + _MIGRATION_ROLE + " THEN 'the migration role' "  # noqa: S608 -- fixed fragment
        "ELSE r.rolname::text END FROM pg_catalog.pg_class c JOIN "
        "pg_catalog.pg_roles r ON r.oid = c.relowner WHERE c.oid = :t",
    ),
    (
        "owner rights",
        "SELECT '', pg_catalog.string_agg(x.privilege_type, ',' "
        "ORDER BY x.privilege_type) FROM pg_catalog.pg_class c CROSS JOIN LATERAL "
        "pg_catalog.aclexplode(coalesce(c.relacl, "
        "pg_catalog.acldefault('r', c.relowner))) x "
        "WHERE c.oid = :t AND x.grantee = c.relowner HAVING count(*) > 0",
    ),
    (
        "trigger",
        "SELECT g.tgname, pg_catalog.pg_get_triggerdef(g.oid) || ' enabled=' || "
        "g.tgenabled::text || ' function=' || "
        "pg_catalog.md5(pg_catalog.pg_get_functiondef(g.tgfoid)) "
        "FROM pg_catalog.pg_trigger g WHERE g.tgrelid = :t AND NOT g.tgisinternal",
    ),
    (
        "policy",
        "SELECT p.polname, p.polcmd::text || ' permissive=' || "
        "p.polpermissive::text || ' to=' || coalesce((SELECT pg_catalog.string_agg("
        "r.rolname, ',' ORDER BY r.rolname) FROM pg_catalog.pg_roles r "
        "WHERE r.oid = ANY (p.polroles)), 'public') || ' using=' || "
        "coalesce(pg_catalog.pg_get_expr(p.polqual, p.polrelid), '') || ' check=' "
        "|| coalesce(pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid), '') "
        "FROM pg_catalog.pg_policy p WHERE p.polrelid = :t",
    ),
    (
        "rls",
        "SELECT '', 'enabled=' || relrowsecurity::text || ' forced=' || "
        "relforcerowsecurity::text FROM pg_catalog.pg_class "
        "WHERE oid = :t AND (relrowsecurity OR relforcerowsecurity)",
    ),
    (
        "grant",
        "SELECT coalesce(r.rolname, 'PUBLIC'), pg_catalog.string_agg("  # noqa: S608 -- fixed fragment
        "x.privilege_type || CASE WHEN x.is_grantable THEN ' (grantable)' ELSE '' "
        "END, ',' ORDER BY x.privilege_type) FROM pg_catalog.pg_class c "
        "CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) x "
        "LEFT JOIN pg_catalog.pg_roles r ON r.oid = x.grantee "
        "WHERE c.oid = :t AND x.grantee <> c.relowner "
        "AND NOT coalesce(" + _MIGRATION_ROLE + ", false) GROUP BY 1",
    ),
    (
        "grant",
        "SELECT coalesce(r.rolname, 'PUBLIC') || ' on ' || a.attname, "
        "pg_catalog.string_agg(x.privilege_type || CASE WHEN x.is_grantable "
        "THEN ' (grantable)' ELSE '' END, ',' ORDER BY x.privilege_type) "
        "FROM pg_catalog.pg_attribute a "
        "CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) x "
        "LEFT JOIN pg_catalog.pg_roles r ON r.oid = x.grantee "
        "WHERE a.attrelid = :t AND a.attnum > 0 AND NOT a.attisdropped "
        "AND NOT coalesce(" + _MIGRATION_ROLE + ", false) GROUP BY 1",
    ),
)

#: What the functions the rules call must be: ``(language, volatility, security
#: definer, settings, body)``. A migration that changes one changes it here.
_PINNED: Final = "search_path=pg_catalog, pg_temp"
_FUNCTIONS: Final = {
    "app_current_tenant_id": (
        "plpgsql",
        "s",
        False,
        "",
        """
        BEGIN
            RETURN NULLIF(pg_catalog.current_setting('app.current_tenant', true), '')
                   ::pg_catalog.uuid;
        EXCEPTION
            WHEN invalid_text_representation THEN
                RETURN NULL;
        END;
        """,
    ),
    "dotmac_lock_tree": (
        "plpgsql",
        "v",
        False,
        _PINNED,
        """
DECLARE
    tenant uuid := public.app_current_tenant_id();
    tree text := 'tree:' || TG_RELID::text;
BEGIN
    IF tenant IS NULL THEN
        PERFORM pg_advisory_xact_lock(hashtextextended(tree, 0));
    ELSE
        PERFORM pg_advisory_xact_lock_shared(hashtextextended(tree, 0));
        PERFORM pg_advisory_xact_lock(
            hashtextextended(tree || ':' || tenant::text, 0));
    END IF;
    RETURN NULL;
END
""",
    ),
    "dotmac_refuse_circle": (
        "plpgsql",
        "v",
        False,
        _PINNED,
        """
DECLARE
    new_links uuid[];
    closes boolean;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'a tree is changed only under READ COMMITTED'
            USING ERRCODE = 'feature_not_supported';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id THEN
            RAISE EXCEPTION '%: a record of a tree keeps its id and organisation',
                TG_TABLE_NAME USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    -- The row's own organisation, whatever organisation the session has set.
    PERFORM pg_advisory_xact_lock(
        hashtextextended('tree:' || TG_RELID::text || ':' || NEW.tenant_id::text, 0));
    EXECUTE format('SELECT ARRAY[%s]::uuid[]', (
        SELECT string_agg(format('($1).%I', name), ',')
          FROM unnest(TG_ARGV) AS name))
        INTO new_links USING NEW;
    EXECUTE format(
        'WITH RECURSIVE reach(id) AS ('
        'SELECT unnest($1) UNION SELECT step.id FROM reach r '
        'JOIN %I.%I t ON t.id = r.id AND t.tenant_id = $2 '
        'CROSS JOIN LATERAL unnest(ARRAY[%s]) AS step(id)) '
        'SELECT EXISTS (SELECT 1 FROM reach WHERE id = $3)',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, (
            SELECT string_agg(format('t.%I', name), ',')
              FROM unnest(TG_ARGV) AS name))
        INTO closes USING new_links, NEW.tenant_id, NEW.id;
    IF closes THEN
        RAISE EXCEPTION '%: this would close a circle', TG_TABLE_NAME
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
""",
    ),
}


def _read(conn: Connection, schema: str, table: str) -> _Facts | None:
    """The facts of one table, or None where there is none. The caller has
    emptied ``search_path``, so every name in a definition is qualified."""
    oid = conn.scalar(
        sa.text(
            "SELECT c.oid FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relname = :n "
            "AND c.relkind IN ('r', 'p')"
        ),
        {"s": schema, "n": table},
    )
    if oid is None:
        return None
    facts: _Facts = {}
    for part, query in _QUERIES:
        for name, value in conn.execute(sa.text(query), {"t": oid}):
            facts[part, name] = " ".join(str(value).split())
    return facts


def _empty_path(conn: Connection) -> str:
    before = str(conn.scalar(sa.text("SHOW search_path")))
    conn.execute(sa.text("SELECT pg_catalog.set_config('search_path', '', true)"))
    return before


def _restore_path(conn: Connection, value: str) -> None:
    conn.execute(
        sa.text("SELECT pg_catalog.set_config('search_path', :v, true)"), {"v": value}
    )


def _schema(table: sa.Table) -> str:
    return table.schema or "public"


def _with_targets(tables: Iterable[sa.Table]) -> list[sa.Table]:
    seen: dict[str, sa.Table] = {}
    todo = list(tables)
    while todo:
        table = todo.pop()
        if table.fullname in seen:
            continue
        seen[table.fullname] = table
        for key in table.foreign_keys:
            todo.append(key.column.table)
    return list(seen.values())


def _keep_index_names(original: sa.Table, copy: sa.Table) -> None:
    """A name SQLAlchemy made from the schema is the original's, not the copy's."""

    def shape(index: sa.Index) -> tuple[object, ...]:
        columns = tuple(str(e).split(".")[-1] for e in index.expressions)
        where = index.dialect_options["postgresql"]["where"]
        return bool(index.unique), columns, "" if where is None else str(where)

    names = {shape(index): index.name for index in original.indexes}
    for index in copy.indexes:
        index.name = names.get(shape(index), index.name)


def _program(
    conn: Connection, tables: Sequence[sa.Table]
) -> tuple[dict[str, _Facts | None], dict[str, str]]:
    """``(facts by table, why a table could not be built)``."""
    every = _with_targets(tables)
    shadow = sa.MetaData()
    copies: dict[str, sa.Table] = {}
    for table in every:
        copies[table.fullname] = table.to_metadata(
            shadow,
            schema=f"shadow_{_schema(table)}",
            referred_schema_fn=lambda t, to, c, referred: (
                f"shadow_{referred or 'public'}"
            ),
        )
    for table in every:
        _keep_index_names(table, copies[table.fullname])
    failed: dict[str, str] = {}
    out: dict[str, _Facts | None] = {}
    outer = conn.begin_nested()
    try:
        for schema in sorted({f"shadow_{_schema(t)}" for t in every}):
            conn.execute(sa.schema.CreateSchema(schema))
        by_copy = {copy: full for full, copy in copies.items()}
        for copy in shadow.sorted_tables:
            full = by_copy[copy]
            original = next(t for t in every if t.fullname == full)
            step = conn.begin_nested()
            try:
                copy.create(conn)
                if original in tables:
                    for statement in protection_sql(original, copy.schema):
                        conn.execute(sa.text(statement))
                step.commit()
            except sa.exc.DBAPIError as exc:
                step.rollback()
                failed[full] = str(exc.orig).split("\n")[0]
        before = _empty_path(conn)
        for table in tables:
            facts = _read(conn, f"shadow_{_schema(table)}", table.name)
            out[table.fullname] = (
                None
                if facts is None
                else {
                    k: re.sub(r"\bshadow_(\w+)\.", r"\1.", v) for k, v in facts.items()
                }
            )
        _restore_path(conn, before)
    finally:
        outer.rollback()
    return out, failed


_NAMED: Final = ("check", "primary", "unique", "foreign", "exclude", "index")


#: ``x IS NULL OR <one plain comparison of x>`` in a check is the comparison:
#: NULL passes it anyway. Nothing longer is taken to mean the same.
_OR_NOTHING: Final = re.compile(r"^CHECK \(\(\((\w+) IS NULL\) OR (.*)\)\)$")
_VALUE: Final = r"(?:'(?:[^']|'')*'|\(?-?\d+(?:\.\d+)?\)?)(?:::[a-z ]+)?"
_ANY: Final = rf"= ANY \(\(?ARRAY\[(?:{_VALUE}(?:, )?)+\](?:\)::[a-z ]+\[\])?\)"


def _plain(value: str) -> str:
    found = _OR_NOTHING.match(value)
    if found is None:
        return value
    column, rule = found.groups()
    left = rf"(?:{column}|\({column}\)::[a-z ]+)"
    one = rf"\({left} (?:(?:=|<>|<=|>=|<|>) {_VALUE}|{_ANY})\)"
    return f"CHECK ({rule})" if re.fullmatch(one, rule) else value


def _without_name(part: str, name: str, value: str) -> str:
    if part == "check":
        return _plain(value)
    if part == "index":
        return value.replace(f"INDEX {name} ON", "INDEX ON", 1)
    if part == "trigger":
        return value.replace(f"TRIGGER {name} ", "TRIGGER ", 1)
    return value


def _class(part: str, database: str | None, program: str | None) -> str:
    if part in ("keys", "invalid", "owner", "storage", "rule", "inherits"):
        return DATABASE_WRONG
    if program is None:  # only the database says it
        return CLASS_WRONG
    if database is None:  # only the program says it
        return DATABASE_WRONG
    if part == "required" and program == "true":
        return DATABASE_WRONG
    return CLASS_WRONG


def _of_table(table: str, db: _Facts, program: _Facts) -> list[Line]:
    lines: list[Line] = []
    gone = {name for part, name in db if part == "column"} - {
        name for part, name in program if part == "column"
    }
    new = {name for part, name in program if part == "column"} - {
        name for part, name in db if part == "column"
    }
    only_db = {k: v for k, v in db.items() if program.get(k) is None}
    only_program = {k: v for k, v in program.items() if db.get(k) is None}
    # One line for a column that only one side has.
    for facts, alone in ((only_db, gone), (only_program, new)):
        for part, name in list(facts):
            if part in ("type", "required", "default", "comment") and name in alone:
                del facts[part, name]
    # A table has one primary key: two different ones are one difference.
    keys = [
        sorted(n for p, n in side if p == "primary") for side in (only_db, only_program)
    ]
    if (
        all(keys)
        and only_db["primary", keys[0][0]] != only_program["primary", keys[1][0]]
    ):
        lines.append(
            Line(
                CLASS_WRONG,
                table,
                "primary",
                f"{keys[0][0]}>{keys[1][0]}",
                only_db.pop(("primary", keys[0][0])),
                only_program.pop(("primary", keys[1][0])),
            )
        )
        db = {k: v for k, v in db.items() if k[0] != "primary"}
        program = {k: v for k, v in program.items() if k[0] != "primary"}
    for part, name in sorted(only_program):
        value = only_program[part, name]
        if part not in (*_NAMED, "trigger", "policy"):
            continue
        wanted = _without_name(part, name, value)
        for other_part, other in sorted(only_db):
            if (
                other_part == part
                and part != "policy"
                and _without_name(part, other, only_db[part, other]) == wanted
            ):
                lines.append(Line(NAME_ONLY, table, part, f"{other}>{name}", "", ""))
                del only_db[part, other], only_program[part, name]
                break
    for part, name in sorted({*only_db, *only_program, *(db.keys() & program.keys())}):
        database, said = db.get((part, name)), program.get((part, name))
        if (part, name) not in only_db and database is not None and said is None:
            continue
        if (part, name) not in only_program and said is not None and database is None:
            continue
        if database == said:
            continue
        lines.append(
            Line(
                _class(part, database, said),
                table,
                part,
                name,
                "" if database is None else database or "present",
                "" if said is None else said or "present",
            )
        )
    return lines


def _words(language: str, volatile: str, definer: bool, config: str, body: str) -> str:
    said = f"{language} {volatile} definer={definer} {config} {' '.join(body.split())}"
    return hashlib.md5(said.encode(), usedforsecurity=False).hexdigest()


def _functions(conn: Connection, tables: Sequence[sa.Table]) -> list[Line]:
    """The functions the tables' rules call, against their recorded text."""
    declared = [rules for t in tables if (rules := rules_of(t)) is not None]
    wanted = []
    if any(rules.tenant_rows for rules in declared):
        wanted.append("app_current_tenant_id")
    if any(rules.no_circle for rules in declared):
        wanted += ["dotmac_lock_tree", "dotmac_refuse_circle"]
    lines = []
    for name in wanted:
        expected = _words(*_FUNCTIONS[name])
        row = conn.execute(
            sa.text(
                "SELECT l.lanname, p.provolatile::text, p.prosecdef, "
                "coalesce(pg_catalog.array_to_string(p.proconfig, ';'), ''), "
                "p.prosrc, " + _MIGRATION_ROLE + ", r.rolname "
                "FROM pg_catalog.pg_proc p "
                "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                "JOIN pg_catalog.pg_language l ON l.oid = p.prolang "
                "JOIN pg_catalog.pg_roles r ON r.oid = p.proowner "
                "WHERE n.nspname = 'public' AND p.proname = :f AND p.pronargs = 0"
            ),
            {"f": name},
        ).first()
        held = "" if row is None else _words(*row[:5])
        if row is not None and not row[5]:
            held += f" owner={row[6]}"
        if held != expected:
            lines.append(
                Line(
                    DATABASE_WRONG,
                    f"public.{name}()",
                    "function",
                    "",
                    held or "missing",
                    expected,
                )
            )
    return lines


def differences(
    conn: Connection,
    tables: Sequence[sa.Table],
    *,
    whole_schema: str | None = None,
) -> list[Line]:
    """Every difference for ``tables``; with ``whole_schema``, also the tables
    of that schema the program doesn't have. Changes nothing."""
    began = None if conn.in_transaction() else conn.begin()
    try:
        program, failed = _program(conn, tables)
        before = _empty_path(conn)
        lines: list[Line] = _functions(conn, tables)
        for table in sorted(tables, key=lambda t: t.fullname):
            name = f"{_schema(table)}.{table.name}"
            real = _read(conn, _schema(table), table.name)
            said = program.get(table.fullname)
            if table.fullname in failed or said is None:
                why = failed.get(table.fullname, "not built")
                digest = hashlib.sha256(why.encode()).hexdigest()[:8]
                lines.append(Line(CLASS_WRONG, name, "unbuildable", digest, "", why))
                continue
            if real is None:
                lines.append(Line(DATABASE_WRONG, name, "table", "", "", "present"))
                continue
            lines += _of_table(name, real, said)
            if (
                rules_of(table) is None
                and ("column", "tenant_id") in real
                and ("rls", "") not in real
            ):
                lines.append(
                    Line(
                        DATABASE_WRONG,
                        name,
                        "rls",
                        "organisation table without row security",
                        "off",
                        "",
                    )
                )
        if whole_schema is not None:
            have = {t.name for t in tables if _schema(t) == whole_schema}
            for (found,) in conn.execute(
                sa.text(
                    "SELECT c.relname FROM pg_catalog.pg_class c JOIN "
                    "pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :s AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
                    "AND c.relname !~ '^alembic_' ORDER BY 1"
                ),
                {"s": whole_schema},
            ):
                if found not in have:
                    lines.append(
                        Line(
                            CLASS_WRONG,
                            f"{whole_schema}.{found}",
                            "table",
                            "",
                            "present",
                            "",
                        )
                    )
        _restore_path(conn, before)
        return lines
    finally:
        if began is not None:
            began.rollback()


def unclassed(recorded: Iterable[str]) -> list[str]:
    """The listed lines whose class is empty or not one of :data:`CLASSES`."""
    return [
        line
        for line in recorded
        if line.strip()
        and not line.startswith("#")
        and line.split("\t", 1)[0] not in CLASSES
    ]


def compare_with_list(
    lines: Iterable[Line], recorded: Iterable[str]
) -> tuple[list[Line], list[str]]:
    """``(lines not on the list, listed lines that are gone)``. ``recorded``
    holds lines as ``str(Line)`` wrote them; the class is not compared."""
    listed = {
        text.split("\t", 1)[1]
        for text in (item.rstrip("\n") for item in recorded)
        if text and not text.startswith("#")
    }
    found = {line.key: line for line in lines}
    return (
        [line for key, line in found.items() if key not in listed],
        sorted(listed - found.keys()),
    )

# ruff: noqa: S608 -- fixed table names, a scratch database
"""The comparison sees a planted change of each kind, and changes nothing."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from dotmac_kernel.doctype import described, protection_sql
from dotmac_kernel.migrations.difference import compare_with_list, differences
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from tests.owner_scratch import TENANT_FUNCTION, owner_scratch_database


def _program() -> tuple[sa.MetaData, list[sa.Table]]:
    metadata = sa.MetaData()
    parent = sa.Table(
        "parents",
        metadata,
        sa.Column("tenant_id", sa.Uuid, primary_key=True),
        sa.Column("id", sa.Uuid, primary_key=True),
        schema="mod_probe",
    )
    child = sa.Table(
        "children",
        metadata,
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        sa.Column("parent_id", sa.Uuid, nullable=False),
        sa.Column("state", sa.String(8), nullable=False, server_default="new"),
        sa.CheckConstraint("state IN ('new', 'done')", name="ck_children_state"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            ["mod_probe.parents.tenant_id", "mod_probe.parents.id"],
            name="fk_children_parent",
            ondelete="RESTRICT",
        ),
        sa.Index("ix_children_parent", "tenant_id", "parent_id"),
        schema="mod_probe",
    )
    for table in (parent, child):
        described()(table)
    return metadata, [parent, child]


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with owner_scratch_database("difference") as scratch:
        engine = create_engine(scratch)
        metadata, tables = _program()
        with engine.begin() as conn:
            conn.execute(text(TENANT_FUNCTION))
            conn.execute(
                text(
                    "CREATE FUNCTION public.probe_guard() RETURNS trigger "
                    "LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END'"
                )
            )
            conn.execute(text("CREATE SCHEMA mod_probe"))
            conn.execute(text("CREATE SCHEMA other"))
            conn.execute(
                text(
                    "CREATE TABLE other.parents (tenant_id uuid, id uuid, "
                    "PRIMARY KEY (tenant_id, id))"
                )
            )
            metadata.create_all(conn)
            for table in tables:
                for statement in protection_sql(table):
                    conn.execute(text(statement))
            conn.execute(
                text(
                    "CREATE TRIGGER guard BEFORE UPDATE ON mod_probe.children "
                    "FOR EACH ROW EXECUTE FUNCTION public.probe_guard()"
                )
            )
        engine.dispose()
        yield scratch


@pytest.fixture
def conn(url: str) -> Iterator[Connection]:
    engine = create_engine(url)
    with engine.connect() as connection:
        transaction = connection.begin()
        yield connection
        transaction.rollback()
    engine.dispose()


def _listed(conn: Connection) -> list[str]:
    return [str(line) for line in differences(conn, _program()[1])]


def test_only_the_trigger_the_program_never_says_is_listed(conn) -> None:
    lines = differences(conn, _program()[1])
    assert [(x.cls, x.part, x.name) for x in lines] == [
        ("class wrong", "trigger", "guard")
    ]


FK = "ALTER TABLE mod_probe.children DROP CONSTRAINT fk_children_parent"
FK_OFF = FK
ADD_FK = "ALTER TABLE mod_probe.children ADD CONSTRAINT fk_children_parent "

PLANTED = {
    "column collation": (
        "type",
        [
            "ALTER TABLE mod_probe.children ALTER COLUMN state TYPE varchar(8) "
            'COLLATE "C"'
        ],
    ),
    "keys switched off": (
        "keys",
        ["ALTER TABLE mod_probe.children DISABLE TRIGGER ALL"],
    ),
    "a rule": (
        "rule",
        ["CREATE RULE quiet AS ON DELETE TO mod_probe.children " "DO INSTEAD NOTHING"],
    ),
    "an invalid index": (
        "invalid",
        [
            "UPDATE pg_catalog.pg_index SET indisvalid = false WHERE indexrelid "
            "= 'mod_probe.ix_children_parent'::regclass"
        ],
    ),
    "a grant option on a column": (
        "grant",
        ["GRANT UPDATE (state) ON mod_probe.children TO app_user " "WITH GRANT OPTION"],
    ),
    "the owner": (
        "owner",
        ["ALTER TABLE mod_probe.children OWNER TO app_user"],
    ),
    "the owner's rights": (
        "owner rights",
        ["REVOKE UPDATE ON mod_probe.children FROM CURRENT_USER"],
    ),
    "unlogged": (
        "storage",
        [
            FK_OFF,
            "ALTER TABLE mod_probe.children SET UNLOGGED",
        ],
    ),
    "a child table": (
        "inherits",
        ["CREATE TABLE mod_probe.shadowing () INHERITS (mod_probe.children)"],
    ),
    "check text": (
        "check",
        [
            "ALTER TABLE mod_probe.children DROP CONSTRAINT ck_children_state",
            "ALTER TABLE mod_probe.children ADD CONSTRAINT ck_children_state "
            "CHECK (state IN ('new', 'done', 'gone'))",
        ],
    ),
    "foreign key order": (
        "foreign",
        [
            FK,
            "ALTER TABLE mod_probe.parents ADD UNIQUE (id, tenant_id)",
            ADD_FK + "FOREIGN KEY (parent_id, tenant_id) "
            "REFERENCES mod_probe.parents (id, tenant_id) ON DELETE RESTRICT",
        ],
    ),
    "foreign key schema": (
        "foreign",
        [
            FK,
            ADD_FK + "FOREIGN KEY (tenant_id, parent_id) "
            "REFERENCES other.parents (tenant_id, id) ON DELETE RESTRICT",
        ],
    ),
    "foreign key on delete": (
        "foreign",
        [
            FK,
            ADD_FK + "FOREIGN KEY (tenant_id, parent_id) "
            "REFERENCES mod_probe.parents (tenant_id, id) ON DELETE CASCADE",
        ],
    ),
    "trigger body": (
        "trigger",
        [
            "CREATE OR REPLACE FUNCTION public.probe_guard() RETURNS trigger "
            "LANGUAGE plpgsql AS 'BEGIN RETURN NULL; END'"
        ],
    ),
    "trigger off": (
        "trigger",
        ["ALTER TABLE mod_probe.children DISABLE TRIGGER guard"],
    ),
    "trigger gone": ("trigger", ["DROP TRIGGER guard ON mod_probe.children"]),
    "grant more": ("grant", ["GRANT TRUNCATE ON mod_probe.children TO app_user"]),
    "grant less": ("grant", ["REVOKE DELETE ON mod_probe.children FROM app_user"]),
    "column grant": (
        "grant",
        ["GRANT UPDATE (state) ON mod_probe.children TO PUBLIC"],
    ),
    "policy": (
        "policy",
        [
            "ALTER POLICY children_tenant_isolation ON mod_probe.children "
            "USING (true)"
        ],
    ),
    "policy gone": (
        "policy",
        ["DROP POLICY children_tenant_isolation ON mod_probe.children"],
    ),
    "row security not forced": (
        "rls",
        ["ALTER TABLE mod_probe.children NO FORCE ROW LEVEL SECURITY"],
    ),
    "required": (
        "required",
        ["ALTER TABLE mod_probe.children ALTER parent_id DROP NOT NULL"],
    ),
    "default": (
        "default",
        ["ALTER TABLE mod_probe.children ALTER state SET DEFAULT 'done'"],
    ),
    "type": ("type", ["ALTER TABLE mod_probe.children ALTER state TYPE text"]),
    "index": ("index", ["DROP INDEX mod_probe.ix_children_parent"]),
    "column": ("column", ["ALTER TABLE mod_probe.children ADD extra int"]),
}


_ONLY_A_SUPERUSER = {"keys switched off", "the owner", "an invalid index"}
_SUPERUSER = "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"


@pytest.mark.parametrize("what", sorted(PLANTED))
def test_a_planted_change_is_seen(conn, what: str) -> None:
    part, statements = PLANTED[what]
    if what in _ONLY_A_SUPERUSER and not conn.scalar(text(_SUPERUSER)):
        pytest.skip("only a superuser can do this; CI's migration login is one")
    recorded = _listed(conn)
    for statement in statements:
        conn.execute(text(statement))
    unlisted, gone = compare_with_list(differences(conn, _program()[1]), recorded)
    seen = {line.part for line in unlisted} | {x.split("\t")[1] for x in gone}
    assert part in seen, (unlisted, gone)


def test_the_comparison_changes_nothing(url: str) -> None:
    engine = create_engine(url)
    query = text(
        "SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
        "ON n.oid = c.relnamespace WHERE n.nspname NOT LIKE 'pg_%'"
    )
    with engine.connect() as conn:
        before = conn.scalar(query)
        conn.rollback()
        differences(conn, _program()[1])
        assert not conn.in_transaction()
        assert conn.scalar(query) == before
        assert not conn.scalar(
            text("SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'shadow%'")
        )
    engine.dispose()


def test_a_program_table_that_cannot_be_built_is_a_line(conn) -> None:
    metadata = sa.MetaData()
    table = sa.Table(
        "broken",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.CheckConstraint("no_such_column > 0", name="ck_broken"),
        schema="mod_probe",
    )
    assert [line.part for line in differences(conn, [table])] == ["unbuildable"]


def _one_table(conn: Connection, ddl: str, *extra: sa.schema.SchemaItem) -> list:
    conn.execute(text(ddl))
    table = sa.Table(
        "shapes",
        sa.MetaData(),
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("kind", sa.String(8), nullable=True),
        *extra,
        schema="mod_probe",
    )
    return [
        x
        for x in differences(conn, [table])
        if x.part not in ("grant", "policy", "rls")
    ]


def test_two_partial_indexes_on_one_column_are_both_built(conn) -> None:
    lines = _one_table(
        conn,
        "CREATE TABLE mod_probe.shapes (id int PRIMARY KEY, kind varchar(8));"
        "CREATE UNIQUE INDEX uq_a ON mod_probe.shapes (kind) WHERE id > 1;"
        "CREATE UNIQUE INDEX uq_b ON mod_probe.shapes (kind) WHERE id > 2",
        sa.Index("uq_a", "kind", unique=True, postgresql_where=sa.text("id > 1")),
        sa.Index("uq_b", "kind", unique=True, postgresql_where=sa.text("id > 2")),
    )
    assert lines == []


def test_a_check_that_also_allows_nothing_is_the_same_check(conn) -> None:
    lines = _one_table(
        conn,
        "CREATE TABLE mod_probe.shapes (id int PRIMARY KEY, kind varchar(8), "
        "CONSTRAINT ck_db CHECK (kind IS NULL OR kind IN ('a', 'b')))",
        sa.CheckConstraint("kind IN ('a', 'b')", name="ck_program"),
    )
    assert [(x.cls, x.part, x.name) for x in lines] == [
        ("name only", "check", "ck_db>ck_program")
    ]


def test_another_primary_key_is_one_line(conn) -> None:
    lines = _one_table(
        conn,
        "CREATE TABLE mod_probe.shapes (id int, kind varchar(8), "
        "CONSTRAINT pk_db PRIMARY KEY (id, kind))",
    )
    assert [(x.cls, x.name) for x in lines if x.part == "primary"] == [
        ("class wrong", "pk_db>shapes_pkey")
    ]


@pytest.mark.parametrize(
    ("function", "body"),
    [
        ("app_current_tenant_id", "BEGIN RETURN NULL; END"),
        ("app_current_tenant_id", None),
    ],
    ids=["emptied", "another language"],
)
def test_the_tenant_function_is_compared_with_its_recorded_text(
    conn, function: str, body: str | None
) -> None:
    new = (
        f"LANGUAGE plpgsql STABLE AS '{body}'"
        if body
        else "LANGUAGE sql STABLE AS 'SELECT NULL::uuid'"
    )
    conn.execute(
        text(f"CREATE OR REPLACE FUNCTION public.{function}() RETURNS uuid {new}")
    )
    found = [x for x in differences(conn, _program()[1]) if x.part == "function"]
    assert [(x.cls, x.table) for x in found] == [
        ("database wrong", f"public.{function}()")
    ]


@pytest.mark.parametrize(
    ("wanted", "held", "same"),
    [
        ("n > 0", "n IS NULL OR n > 0", True),
        ("n IN (1, 2)", "n IS NULL OR n IN (1, 2)", True),
        ("s IN ('a', 'b')", "s IS NULL OR s IN ('a', 'b')", True),
        ("n > 0 AND m > 0", "n IS NULL OR (n > 0 AND m > 0)", False),
        ("n > m", "n IS NULL OR n > m", False),
        ("n IS NOT DISTINCT FROM 5", "n IS NULL OR n IS NOT DISTINCT FROM 5", False),
        ("coalesce(n, 0) > 0", "n IS NULL OR coalesce(n, 0) > 0", False),
        ("n > 0 OR m > 0", "n IS NULL OR n > 0 OR m > 0", False),
    ],
)
def test_only_one_plain_condition_on_the_column_means_the_same(
    conn, wanted: str, held: str, same: bool
) -> None:
    metadata = sa.MetaData()
    table = sa.Table(
        "numbers",
        metadata,
        sa.Column("n", sa.Integer),
        sa.Column("m", sa.Integer),
        sa.Column("s", sa.String(4)),
        sa.CheckConstraint(wanted, name="ck_wanted"),
    )
    described(tenant_rows=False)(table)
    conn.execute(
        text(
            "CREATE TABLE public.numbers (n integer, m integer, s varchar(4), "
            f"CONSTRAINT ck_held CHECK ({held}))"
        )
    )
    lines = [x for x in differences(conn, [table]) if x.part == "check"]
    if same:
        assert [x.cls for x in lines] == ["name only"]
    else:
        assert sorted((x.name, bool(x.database), bool(x.program)) for x in lines) == [
            ("ck_held", True, False),
            ("ck_wanted", False, True),
        ]

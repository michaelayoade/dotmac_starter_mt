"""The Alembic draft of a kind, and what it refuses."""

from __future__ import annotations

import enum
from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
import sqlalchemy as sa
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    choice,
    forget,
    kind,
    link,
    none,
)
from dotmac_kernel.doctype import text as text_field
from dotmac_kernel.migrations.draft import DraftRefused, review_draft
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped

from alembic.autogenerate import produce_migrations, render_python_code
from alembic.migration import MigrationContext
from alembic.operations import Operations
from tests.owner_scratch import TENANT_FUNCTION, owner_scratch_database


class Depot(Record):
    __tablename__ = "probe_depots"
    __kind__ = kind(
        "probe_depot",
        "Depot",
        read="probe_depot.read",
        change="probe_depot.change",
        lifecycle=none("probe"),
        sees=EVERYONE_WITH_THE_RIGHT,
    )
    name: Mapped[str] = text_field("Name", 40)


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with owner_scratch_database("draft") as scratch:
        engine = create_engine(scratch)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE public.tenants (id uuid PRIMARY KEY)"))
            conn.execute(text(TENANT_FUNCTION))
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


def _draft(conn: Connection, code: str | None = "probe_depot", recorded=(), extra=None):
    metadata = sa.MetaData()
    sa.Table("tenants", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    Depot.__table__.to_metadata(metadata)
    if extra is not None:
        extra.to_metadata(metadata)
    context = MigrationContext.configure(
        conn,
        opts={
            "compare_type": True,
            "compare_server_default": True,
            "target_metadata": metadata,
        },
    )
    script = produce_migrations(context, metadata)
    review_draft(conn, metadata, script, code, recorded=recorded)
    return render_python_code(script.upgrade_ops, migration_context=context)


def test_the_draft_of_a_new_kind_has_table_rights_and_nothing_else(conn) -> None:
    code = _draft(conn)
    assert "create_table('probe_depots'" in code
    assert "ENABLE ROW LEVEL SECURITY" in code
    assert "FORCE ROW LEVEL SECURITY" in code
    assert "probe_depots_tenant_isolation" in code
    assert "GRANT SELECT, INSERT, UPDATE, DELETE" in code
    assert "drop" not in code


def test_the_second_draft_is_empty(conn) -> None:
    conn.exec_driver_sql("SELECT 1")
    code = _draft(conn)
    _apply(conn, code)
    again = _draft(conn)
    assert "op." not in again, again


def test_no_draft_of_a_kind_without_naming_it(conn) -> None:
    with pytest.raises(DraftRefused, match="doctype="):
        _draft(conn, code=None)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("ALTER TABLE public.probe_depots ADD COLUMN extra int", "drop"),
        ("ALTER TABLE public.probe_depots RENAME COLUMN name TO title", "drop"),
        ("ALTER TABLE public.probe_depots ALTER COLUMN name TYPE text", "kind"),
        (
            "ALTER TABLE public.probe_depots ADD CONSTRAINT x CHECK (name <> '')",
            "not on the list",
        ),
    ],
)
def test_the_draft_refuses(conn, change: str, why: str) -> None:
    _make(conn)
    conn.execute(text(change))
    with pytest.raises(DraftRefused, match=why):
        _draft(conn)


def _apply(conn: Connection, code: str) -> None:
    exec(  # noqa: S102 -- the draft this test just made
        "if True:\n    " + code,
        {"op": Operations(MigrationContext.configure(conn)), "sa": sa},
    )


def _make(conn: Connection) -> None:
    _apply(conn, _draft(conn))


def test_a_described_table_is_never_drafted(conn) -> None:
    from dotmac_kernel.doctype import described

    metadata = sa.MetaData()
    sa.Table("tenants", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    table = sa.Table("probe_old", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    described(tenant_rows=False)(table)
    context = MigrationContext.configure(conn, opts={"target_metadata": metadata})
    script = produce_migrations(context, metadata)
    with pytest.raises(DraftRefused, match="described"):
        review_draft(conn, metadata, script, "probe_depot", recorded=())


def test_a_nameless_kind_is_refused(conn) -> None:
    with pytest.raises(DraftRefused, match="no_such"):
        _draft(conn, code="no_such")


def _line(cls: str, table: str = "public.probe_depots") -> str:
    return f"{cls}\t{table}\tcheck\tx\tCHECK (true)\t"


@pytest.mark.parametrize("cls", ["class wrong", "database wrong"])
def test_a_table_with_a_wrong_line_is_never_drafted(conn, cls: str) -> None:
    with pytest.raises(DraftRefused, match=cls):
        _draft(conn, recorded=(_line(cls),))


@pytest.mark.parametrize("cls", ["name only", "intended"])
def test_a_table_with_a_harmless_line_is_drafted_and_not_acted_on(
    conn, cls: str
) -> None:
    code = _draft(conn, recorded=(_line(cls),))
    assert "create_table('probe_depots'" in code and "CHECK (true)" not in code


def test_another_tables_wrong_line_does_not_stop_the_draft(conn) -> None:
    lines = (_line("class wrong", "public.tenants"),)
    assert "create_table('probe_depots'" in _draft(conn, recorded=lines)


def test_every_listed_line_has_a_class(conn) -> None:
    with pytest.raises(DraftRefused, match="class"):
        _draft(conn, recorded=(_line("fine", "public.tenants"),))


def test_the_draft_holds_the_kinds_table_only(conn) -> None:
    extra = sa.Table(
        "probe_stray", sa.MetaData(), sa.Column("id", sa.Uuid, primary_key=True)
    )
    with pytest.raises(DraftRefused, match="probe_stray"):
        _draft(conn, extra=extra)


def test_a_wrong_line_stops_a_new_column_too(conn) -> None:
    _make(conn)
    conn.execute(text("ALTER TABLE public.probe_depots DROP COLUMN name"))
    with pytest.raises(DraftRefused, match="class wrong"):
        _draft(conn, recorded=(_line("class wrong"),))


@pytest.mark.parametrize("cls", ["class wrong", "database wrong"])
def test_without_a_kind_a_wrong_table_is_not_drafted_either(conn, cls: str) -> None:
    metadata = sa.MetaData()
    sa.Table("tenants", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    sa.Table("probe_plain", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    context = MigrationContext.configure(conn, opts={"target_metadata": metadata})
    script = produce_migrations(context, metadata)
    lines = (_line(cls, "public.probe_plain"),)
    with pytest.raises(DraftRefused, match=cls):
        review_draft(conn, metadata, script, None, recorded=lines)


def test_without_a_kind_a_listed_difference_is_left_out(conn) -> None:
    conn.execute(
        text("CREATE TABLE public.probe_plain (id uuid PRIMARY KEY, extra int)")
    )
    metadata = sa.MetaData()
    sa.Table("tenants", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    sa.Table("probe_plain", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    context = MigrationContext.configure(conn, opts={"target_metadata": metadata})
    script = produce_migrations(context, metadata)
    lines = ("class wrong\tpublic.probe_plain\tcolumn\textra\tpresent\t",)
    review_draft(conn, metadata, script, None, recorded=lines)
    assert script.upgrade_ops.ops == [] and script.downgrade_ops.ops == []


def _yard(*fields: str) -> type[Record]:
    """A version of one kind holding some of its optional fields."""
    made = {
        "size": (Mapped[Size | None], lambda: choice("Size", Size)),
        "grade": (Mapped[Grade | None], lambda: choice("Grade", Grade)),
        "note": (Mapped[str | None], lambda: text_field("Note", 40)),
        "next": (Mapped[UUID | None], lambda: link("probe_yard", "Next yard")),
    }
    body: dict[str, object] = {
        "__tablename__": "probe_yards",
        "__kind__": kind(
            "probe_yard",
            "Yard",
            read="probe_yard.read",
            change="probe_yard.change",
            lifecycle=none("probe"),
            sees=EVERYONE_WITH_THE_RIGHT,
        ),
        "__annotations__": {"name": Mapped[str]},
        "name": text_field("Name", 40),
    }
    for name in fields:
        annotation, build = made[name.partition(":")[0]]
        body["__annotations__"][name] = annotation
        body[name] = build()
    return type("Yard", (Record,), body)


class Size(enum.StrEnum):
    SMALL = "small"
    BIG = "big"


class Grade(enum.StrEnum):
    A = "a"
    B = "b"


def _version(conn: Connection, *fields: str) -> tuple[str, str]:
    """Draft, apply, and draft again: the second is empty."""
    cls = _yard(*fields)
    try:
        metadata = sa.MetaData()
        sa.Table("tenants", metadata, sa.Column("id", sa.Uuid, primary_key=True))
        cls.__table__.to_metadata(metadata)
        codes = []
        for _ in range(2):
            context = MigrationContext.configure(
                conn,
                opts={
                    "compare_type": True,
                    "compare_server_default": True,
                    "target_metadata": metadata,
                },
            )
            script = produce_migrations(context, metadata)
            review_draft(conn, metadata, script, "probe_yard", recorded=())
            codes.append(
                render_python_code(script.upgrade_ops, migration_context=context)
            )
            _apply(conn, codes[-1])
        return codes[0], codes[1]
    finally:
        forget(cls)


def _raw(conn: Connection, sql: str, *values: object) -> None:
    """Past the history guard: these tests are about what the database holds."""
    conn.connection.dbapi_connection.execute(sql, values)


def _refused(conn: Connection, sql: str) -> bool:
    step = conn.begin_nested()
    try:
        _raw(conn, sql)
        return False
    except psycopg.IntegrityError:
        return True
    finally:
        step.rollback()


@pytest.mark.parametrize("field", ["size", "note", "next"])
def test_an_optional_field_on_an_existing_table_is_drafted(conn, field: str) -> None:
    _version(conn)
    first, second = _version(conn, field)
    assert f"add_column('probe_yards', sa.Column('{field}'" in first
    assert "drop" not in first and "op." not in second, second
    tenant, row = uuid4(), uuid4()
    conn.execute(text("INSERT INTO public.tenants VALUES (:t)"), {"t": tenant})
    _raw(
        conn,
        "INSERT INTO public.probe_yards (id, tenant_id, name) VALUES (%s, %s, 'Y')",
        row,
        tenant,
    )
    wrong = {"size": "'huge'", "next": f"'{uuid4()}'"}
    if field in wrong:
        assert _refused(
            conn,
            f"UPDATE public.probe_yards SET {field} = {wrong[field]}",  # noqa: S608
        )


def test_a_new_choice_is_drafted(conn) -> None:
    class Wider(enum.StrEnum):
        SMALL = "small"
        BIG = "big"
        ENORMOUS = "enormous"

    global Size
    _version(conn, "size")
    held, Size = Size, Wider
    try:
        first, second = _version(conn, "size")
    finally:
        Size = held
    assert "ADD CONSTRAINT ck_probe_yards_size" in first and "enormous" in first
    assert "op." not in second, second
    # a choice taken away is never drafted
    with pytest.raises(DraftRefused):
        _version(conn, "size")


def teardown_module() -> None:
    forget(Depot)

# ruff: noqa: S608 -- fixed made-up table names
"""The field types: exact money with its currency, percentage, whole number,
date and moment; drafted, then said the same by the database."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
import pytest
import sqlalchemy as sa
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    KindError,
    Record,
    amount,
    currency,
    day,
    forget,
    kind,
    moment,
    none,
    percentage,
    whole,
)
from dotmac_kernel.doctype import text as text_field
from dotmac_kernel.migrations.difference import differences
from dotmac_kernel.migrations.draft import review_draft
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped

from alembic.autogenerate import produce_migrations, render_python_code
from alembic.migration import MigrationContext
from alembic.operations import Operations
from tests.owner_scratch import TENANT_FUNCTION, owner_scratch_database

FIGURES = {
    "count": (Mapped[int | None], lambda: whole("Count", minimum=0)),
    "money": (Mapped[str | None], lambda: currency("Currency")),
    "price": (Mapped[Decimal | None], lambda: amount("Price", currency="money")),
    "share": (Mapped[Decimal | None], lambda: percentage("Share")),
    "due": (Mapped[date | None], lambda: day("Due")),
    "seen": (Mapped[datetime | None], lambda: moment("Seen")),
}


def _sheet(*fields: str, extra=None) -> type[Record]:
    body: dict[str, object] = {
        "__tablename__": "probe_sheets",
        "__kind__": kind(
            "probe_sheet",
            "Sheet",
            read="probe_sheet.read",
            change="probe_sheet.change",
            lifecycle=none("probe"),
            sees=EVERYONE_WITH_THE_RIGHT,
        ),
        "__annotations__": {"name": Mapped[str]},
        "name": text_field("Name", 40),
    }
    given = {name: FIGURES[name] for name in fields} | (extra or {})
    for name, (annotation, build) in given.items():
        body["__annotations__"][name] = annotation
        body[name] = build()
    return type("Sheet", (Record,), body)


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with owner_scratch_database("fields") as scratch:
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


def _draft(conn: Connection, *fields: str) -> tuple[str, list]:
    cls = _sheet(*fields)
    try:
        metadata = sa.MetaData()
        sa.Table("tenants", metadata, sa.Column("id", sa.Uuid, primary_key=True))
        table = cls.__table__.to_metadata(metadata)
        context = MigrationContext.configure(
            conn,
            opts={
                "compare_type": True,
                "compare_server_default": True,
                "target_metadata": metadata,
            },
        )
        script = produce_migrations(context, metadata)
        review_draft(conn, metadata, script, "probe_sheet", recorded=())
        code = render_python_code(script.upgrade_ops, migration_context=context)
        exec(  # noqa: S102 -- the draft just made
            "if True:\n    " + code,
            {"op": Operations(MigrationContext.configure(conn)), "sa": sa},
        )
        return code, differences(conn, [table])
    finally:
        forget(cls)


def _insert(conn: Connection, **values: object) -> None:
    tenant = uuid4()
    raw = conn.connection.dbapi_connection
    raw.execute("INSERT INTO public.tenants VALUES (%s)", (tenant,))
    row = {"id": uuid4(), "tenant_id": tenant, "name": "s", **values}
    raw.execute(
        f"INSERT INTO public.probe_sheets ({', '.join(row)}) "
        f"VALUES ({', '.join(['%s'] * len(row))})",
        tuple(row.values()),
    )


def _refuses(conn: Connection, **values: object) -> bool:
    step = conn.begin_nested()
    try:
        _insert(conn, **values)
        return False
    except psycopg.IntegrityError:
        return True
    finally:
        step.rollback()


@pytest.mark.parametrize("on", ["a new table", "an existing table"])
def test_the_types_are_drafted_and_the_database_says_the_same(conn, on: str) -> None:
    if on == "an existing table":
        _draft(conn)
    code, lines = _draft(conn, *FIGURES)
    assert lines == []
    for part in (
        "sa.Numeric(precision=20, scale=6)",
        "sa.Numeric(precision=9, scale=4)",
        "sa.Date()",
        "sa.DateTime(timezone=True)",
        "sa.Integer()",
    ):
        assert part in code
    _insert(
        conn,
        count=3,
        money="NGN",
        price=Decimal("0.000001"),
        share=Decimal("7.5"),
        due=date(2027, 1, 1),
        seen=datetime(2027, 1, 1, tzinfo=UTC),
    )
    assert _refuses(conn, count=-1)
    assert _refuses(conn, price=Decimal(1))  # no currency
    assert _refuses(conn, money="ngn")
    assert _refuses(conn, share=Decimal("100.0001"))
    assert _refuses(conn, share=Decimal(-1))


def test_a_float_and_a_time_without_a_zone_are_refused() -> None:
    cls = _sheet(*FIGURES)
    try:
        with pytest.raises(TypeError, match="float"):
            cls(price=1.5)
        with pytest.raises(TypeError, match="float"):
            cls(share=0.1)
        with pytest.raises(ValueError, match="time zone"):
            cls(seen=datetime(2027, 1, 1))
        made = cls(price=Decimal("1.5"), seen=datetime.now(UTC), id=UUID(int=1))
        assert made.price == Decimal("1.5")
    finally:
        forget(cls)


def test_an_amount_names_a_currency_field() -> None:
    bad = {"price": (Mapped[Decimal | None], lambda: amount("P", currency="name"))}
    with pytest.raises(KindError, match="no currency field"):
        _sheet(extra=bad)

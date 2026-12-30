"""Kernel `0050`: Place, drafted from its class, and its tree."""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from dotmac_kernel.migrations.difference import differences
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from tests.owner_scratch import owner_scratch_database


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with owner_scratch_database("places") as scratch:
        old = os.environ.get("MIGRATION_DATABASE_URL")
        os.environ["MIGRATION_DATABASE_URL"] = scratch
        try:
            command.upgrade(Config("alembic.ini"), "heads")
            yield scratch
        finally:
            if old is None:
                del os.environ["MIGRATION_DATABASE_URL"]
            else:
                os.environ["MIGRATION_DATABASE_URL"] = old


@pytest.fixture
def engine(url: str) -> Iterator[Engine]:
    made = create_engine(url)
    yield made
    made.dispose()


def _raw(conn, sql: str, *values: object):
    """Past the history guard, which refuses a bulk write to a recorded table:
    these tests are about what the database itself holds."""
    return conn.connection.dbapi_connection.execute(sql, values)


def _tenant(conn) -> uuid.UUID:
    key = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO public.tenants (id, slug, name, is_active) "
            "VALUES (:i, :s, 'T', true)"
        ),
        {"i": key, "s": key.hex},
    )
    return key


def _place(conn, tenant, level="area", parent=None, replaced_by=None) -> uuid.UUID:
    key = uuid.uuid4()
    _raw(
        conn,
        "INSERT INTO public.places (id, tenant_id, name, level, parent, "
        "replaced_by, active) VALUES (%s, %s, 'P', %s, %s, %s, true)",
        key,
        tenant,
        level,
        parent,
        replaced_by,
    )
    return key


def _chain(conn, tenant):
    country = _place(conn, tenant, "country")
    state = _place(conn, tenant, "state", country)
    lga = _place(conn, tenant, "local_government", state)
    return country, state, lga


def test_the_database_says_what_the_class_says(engine: Engine) -> None:
    from dotmac_kernel.places import Place

    with engine.connect() as conn:
        lines = differences(conn, [Place.__table__])
    assert lines == []


def test_alembic_would_draft_nothing_for_places(engine: Engine) -> None:
    from dotmac_kernel.places import Place

    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn,
            opts={
                "compare_type": True,
                "compare_server_default": True,
                "include_object": lambda o, n, t, r, c: (
                    n == "places" if t == "table" else o.table.name == "places"
                ),
            },
        )
        assert compare_metadata(context, Place.metadata) == []


def test_only_the_next_level_up_can_hold_a_place(engine: Engine) -> None:
    with engine.begin() as conn:
        tenant = _tenant(conn)
        _, state, lga = _chain(conn, tenant)
        _place(conn, tenant, "area", lga)
    for level, parent in (("area", state), ("state", None), ("country", state)):
        with pytest.raises(psycopg.Error), engine.begin() as conn:
            _place(conn, tenant, level, parent)


def test_a_replacement_circle_is_refused(engine: Engine) -> None:
    with engine.begin() as conn:
        tenant = _tenant(conn)
        _, _, lga = _chain(conn, tenant)
        a = _place(conn, tenant, "area", lga)
        b = _place(conn, tenant, "area", lga, replaced_by=a)
        c = _place(conn, tenant, "area", lga, replaced_by=b)
    for target in (c, b, a):
        with (
            pytest.raises(psycopg.Error, match=r"circle|ck_places"),
            engine.begin() as conn,
        ):
            _raw(
                conn,
                "UPDATE public.places SET replaced_by = %s WHERE id = %s",
                target,
                a,
            )


def test_a_circle_through_both_links_in_a_tree_without_levels(
    engine: Engine,
) -> None:
    """The rule is general: a probe tree whose links are free."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE public.probe_tree (id uuid PRIMARY KEY, tenant_id uuid "
                "NOT NULL, parent uuid, replaced_by uuid)"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER probe_lock BEFORE INSERT OR UPDATE "
                "ON public.probe_tree "
                "FOR EACH STATEMENT EXECUTE FUNCTION public.dotmac_lock_tree()"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER probe_circle "
                "BEFORE INSERT OR UPDATE OF id, tenant_id, "
                "parent, replaced_by ON public.probe_tree "
                "FOR EACH ROW EXECUTE FUNCTION "
                "public.dotmac_refuse_circle('parent', 'replaced_by')"
            )
        )
    tenant, a, b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    insert = text("INSERT INTO public.probe_tree VALUES (:i, :t, :p, :r)")
    with engine.begin() as conn:
        conn.execute(insert, {"i": a, "t": tenant, "p": b, "r": None})
    # b replaced by its own child, through parent + replaced_by
    with pytest.raises(DBAPIError, match="circle"), engine.begin() as conn:
        conn.execute(insert, {"i": b, "t": tenant, "p": None, "r": a})
    with pytest.raises(DBAPIError, match="circle"), engine.begin() as conn:
        conn.execute(insert, {"i": uuid.uuid4(), "t": tenant, "p": None, "r": None})
        own = uuid.uuid4()
        conn.execute(insert, {"i": own, "t": tenant, "p": own, "r": None})
    # two rows of one statement pointing at each other
    c, d = uuid.uuid4(), uuid.uuid4()
    with pytest.raises(DBAPIError, match="circle"), engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.probe_tree VALUES (:c, :t, :d, NULL), "
                "(:d, :t, :c, NULL)"
            ),
            {"c": c, "d": d, "t": tenant},
        )


def _two_movers(engine: Engine, isolation: str) -> tuple[list[str], int]:
    """Session one moves a under b, session two b under a, at the same time."""
    with engine.begin() as conn:
        tenant = uuid.uuid4()
        a, b = uuid.uuid4(), uuid.uuid4()
        for key in (a, b):
            conn.execute(
                text("INSERT INTO public.probe_tree VALUES (:i, :t, NULL, NULL)"),
                {"i": key, "t": tenant},
            )
    move = text("UPDATE public.probe_tree SET parent = :p WHERE id = :i")
    first = engine.connect().execution_options(isolation_level=isolation)
    second = engine.connect().execution_options(isolation_level=isolation)
    failures: list[str] = []
    try:
        one = first.begin()
        two = second.begin()
        second.execute(text("SELECT count(*) FROM public.probe_tree"))  # snapshot
        first.execute(move, {"p": b, "i": a})

        def other() -> None:
            try:
                second.execute(move, {"p": a, "i": b})
                two.commit()
            except DBAPIError as exc:
                failures.append(str(exc.orig))
                two.rollback()

        thread = threading.Thread(target=other)
        thread.start()
        thread.join(1.0)
        blocked = thread.is_alive()
        one.commit()
        thread.join(30)
        assert not thread.is_alive()
        assert blocked or failures, "the second mover did not wait"
    finally:
        first.close()
        second.close()
    with engine.connect() as conn:
        circles = conn.scalar(
            text(
                "SELECT count(*) FROM public.probe_tree x JOIN public.probe_tree y "
                "ON x.parent = y.id AND y.parent = x.id WHERE x.tenant_id = :t"
            ),
            {"t": tenant},
        )
    return failures, circles


def test_two_sessions_moving_branches_leave_no_circle(engine: Engine) -> None:
    failures, circles = _two_movers(engine, "READ COMMITTED")
    assert circles == 0
    assert len(failures) == 1 and "circle" in failures[0], failures


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_a_tree_is_not_moved_on_an_old_view(engine: Engine, isolation: str) -> None:
    with (
        pytest.raises(DBAPIError, match="READ COMMITTED"),
        engine.connect().execution_options(isolation_level=isolation) as conn,
        conn.begin(),
    ):
        conn.execute(
            text("INSERT INTO public.probe_tree VALUES (:i, :i, NULL, NULL)"),
            {"i": uuid.uuid4()},
        )


def _session(engine: Engine, role: str, own: uuid.UUID) -> Engine:
    """``engine``'s database as ``role``, its organisation set as the role would."""
    login, _, setting = role.partition(":")
    url = engine.url
    if login == "app_user":
        given = os.environ.get("TEST_DATABASE_URL")
        app = make_url(given) if given else url.set(username=login)
        url = app.set(database=url.database)
    made = create_engine(url)
    value = {"own": str(own), "other": str(uuid.uuid4()), "none": ""}[setting]

    @event.listens_for(made, "connect")
    def set_tenant(raw, _record) -> None:
        raw.execute("SELECT set_config('app.current_tenant', %s, false)", (value,))
        raw.commit()

    return made


@pytest.mark.parametrize(
    ("one", "two"),
    [
        ("app_admin:other", "app_admin:other"),
        ("app_admin:none", "app_admin:other"),
        ("app_admin:other", "app_user:own"),
        ("app_user:own", "app_user:own"),
    ],
)
def test_two_sessions_of_any_role_close_no_circle(
    engine: Engine, one: str, two: str
) -> None:
    with engine.begin() as conn:
        tenant = _tenant(conn)
        a, b = _place(conn, tenant, "country"), _place(conn, tenant, "country")
    engines = [_session(engine, one, tenant), _session(engine, two, tenant)]
    move = "UPDATE public.places SET replaced_by = %s WHERE id = %s"
    first, second = (e.raw_connection() for e in engines)
    failures: list[str] = []
    try:
        first.cursor().execute(move, (b, a))

        def other() -> None:
            try:
                second.cursor().execute(move, (a, b))
                second.commit()
            except psycopg.Error as exc:
                failures.append(str(exc))
                second.rollback()

        thread = threading.Thread(target=other)
        thread.start()
        thread.join(1.0)
        first.commit()
        thread.join(30)
        assert not thread.is_alive()
    finally:
        first.close()
        second.close()
        for made in engines:
            made.dispose()
    assert len(failures) == 1 and "circle" in failures[0], failures


@pytest.mark.parametrize("column", ["id", "tenant_id"])
def test_a_place_keeps_its_id_and_organisation(engine: Engine, column: str) -> None:
    with engine.begin() as conn:
        tenant, other = _tenant(conn), _tenant(conn)
        place = _place(conn, tenant, "country")
    value = uuid.uuid4() if column == "id" else other
    with pytest.raises(psycopg.Error, match="keeps its id"), engine.begin() as conn:
        sql = f"UPDATE public.places SET {column} = %s WHERE id = %s"  # noqa: S608
        _raw(conn, sql, value, place)

"""The unfinished-save fence across TWO database logins, on a migrated database.

The writer is the migration login and the reader is ``app_user``: neither can see
the other's transactions in ``pg_stat_activity``. Needs
``TEST_MIGRATION_DATABASE_URL`` and ``TEST_DATABASE_URL`` of one database
upgraded to the kernel head.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
import sqlalchemy as sa
from dotmac_kernel.machine_auth import MachinePrincipal
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    ResourceUnavailableError,
    changes_page,
    stamping_trigger_ddl,
)
from sqlalchemy import DateTime, Integer, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

HORIZON = timedelta(seconds=1)
TENANT = uuid.uuid4()
FUNCTION = "public.dotmac_oldest_unfinished_save()"


class _Base(DeclarativeBase):
    pass


class Note(_Base):
    __tablename__ = "settle_notes"
    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid())
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now()
    )
    deleted_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))


DECL = ResourceDeclaration(
    name="notes",
    model=Note,
    scopes=ResourceScopes(read="notes:read"),
    serialize=lambda n: {"id": str(n.id)},
    stamped_by_trigger=True,
    settle_horizon=HORIZON,
)
KEY = MachinePrincipal(
    credential_id=uuid.uuid4(),
    tenant_id=TENANT,
    label="k",
    application="sub",
    scopes=frozenset({"notes:read"}),
)


@pytest.fixture(scope="module")
def logins(admin_engine) -> Iterator[tuple[sa.Engine, sa.Engine]]:
    url = os.getenv("TEST_DATABASE_URL")
    if admin_engine.dialect.name != "postgresql" or not url:
        pytest.skip("PostgreSQL with two logins required")
    schema = f"settle_{uuid.uuid4().hex[:10]}"
    options = {"options": f"-csearch_path={schema}"}
    writer = sa.create_engine(admin_engine.url, connect_args=options)
    reader = sa.create_engine(url, connect_args=options)
    with reader.connect() as conn:
        reader_login = conn.execute(sa.text("SELECT session_user")).scalar_one()
    with writer.connect() as conn:
        assert conn.execute(sa.text("SELECT session_user")).scalar_one() != reader_login
    with admin_engine.begin() as conn:
        conn.execute(sa.text(f"CREATE SCHEMA {schema}"))
    _Base.metadata.create_all(writer)
    with writer.begin() as conn:
        for statement in stamping_trigger_ddl("settle_notes"):
            conn.execute(sa.text(statement))
        conn.execute(sa.text(f"GRANT USAGE ON SCHEMA {schema} TO app_user"))
        conn.execute(sa.text(f"GRANT SELECT ON {schema}.settle_notes TO app_user"))
    yield writer, reader
    writer.dispose()
    reader.dispose()
    with admin_engine.begin() as conn:
        conn.execute(sa.text(f"DROP SCHEMA {schema} CASCADE"))


@pytest.fixture(autouse=True)
def _empty(logins) -> None:
    with logins[0].begin() as conn:
        conn.execute(sa.text("DELETE FROM settle_notes"))


def save(db: Session) -> str:
    row = Note(id=uuid.uuid4(), tenant_id=TENANT)
    db.add(row)
    db.flush()
    return str(row.id)


def committed_save(writer: sa.Engine) -> str:
    with Session(writer) as db:
        saved = save(db)
        db.commit()
    return saved


def wait_past_horizon() -> None:
    time.sleep(HORIZON.total_seconds() + 1.2)


def read(reader: sa.Engine) -> list[str]:
    with Session(reader) as db:
        db.execute(
            sa.text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(TENANT)},
        )
        return [str(i.id) for i in changes_page(db, DECL, principal=KEY).items]


def test_slow_save_by_the_other_login_holds_later_records_back(logins) -> None:
    writer, reader = logins
    with Session(writer) as slow:
        first = save(slow)
        time.sleep(1.1)
        second = committed_save(writer)
        wait_past_horizon()
        assert read(reader) == []  # idle in transaction, past the hold-back
        slow.commit()
    wait_past_horizon()
    assert read(reader) == [first, second]


def test_rollback_releases_the_fence(logins) -> None:
    writer, reader = logins
    with Session(writer) as slow:
        save(slow)
        time.sleep(1.1)
        kept = committed_save(writer)
        wait_past_horizon()
        assert read(reader) == []
        slow.rollback()
    assert read(reader) == [kept]


def test_a_writer_lost_halfway_releases_the_fence(logins) -> None:
    writer, reader = logins
    slow = writer.connect()
    try:
        pid = slow.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        save(Session(bind=slow))
        time.sleep(1.1)
        kept = committed_save(writer)
        wait_past_horizon()
        assert read(reader) == []
        with writer.begin() as conn:
            conn.execute(sa.text("SELECT pg_terminate_backend(:p, 5000)"), {"p": pid})
        assert read(reader) == [kept]
    finally:
        slow.invalidate()
        slow.close()


def test_a_prepared_transaction_holds_until_it_is_decided(logins) -> None:
    writer, reader = logins
    with writer.connect() as conn:
        if conn.execute(sa.text("SHOW max_prepared_transactions")).scalar_one() == "0":
            pytest.skip("prepared transactions are switched off")
    name = f"settle_{uuid.uuid4().hex[:8]}"
    raw = writer.connect()
    two_phase = raw.begin_twophase(name)
    with Session(bind=raw, join_transaction_mode="create_savepoint") as db:
        first = save(db)
        db.commit()
    two_phase.prepare()
    raw.invalidate()  # the session is gone, the prepared save is not
    try:
        time.sleep(1.1)
        second = committed_save(writer)
        wait_past_horizon()
        assert read(reader) == []
    finally:
        with writer.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql(f"COMMIT PREPARED '{name}'")
    wait_past_horizon()
    assert read(reader) == [first, second]


def test_a_transaction_that_only_reads_holds_nothing_back(logins) -> None:
    writer, reader = logins
    with writer.connect() as report, reader.connect() as same_login:
        for conn in (report, same_login):
            conn.execute(sa.text("SELECT pg_current_xact_id_if_assigned()"))
        time.sleep(1.1)
        saved = committed_save(writer)
        wait_past_horizon()
        assert read(reader) == [saved]


def test_the_function_tells_only_a_time(logins) -> None:
    writer, reader = logins
    with Session(writer) as slow:
        started = slow.execute(sa.text("SELECT transaction_timestamp()")).scalar_one()
        save(slow)
        time.sleep(1.1)
        with reader.connect() as conn:
            answer = conn.execute(sa.text(f"SELECT {FUNCTION}")).scalar_one()
        assert started - timedelta(seconds=1) < answer <= started
        slow.rollback()


def test_the_function_gives_no_answer_on_a_standby(logins) -> None:
    # No standby in the suite: this holds the guard in the installed function.
    # A reader given no answer refuses (the "no-answer" case below).
    with logins[0].connect() as conn:
        source = conn.execute(
            sa.text("SELECT prosrc FROM pg_proc WHERE oid = CAST(:f AS regprocedure)"),
            {"f": FUNCTION},
        ).scalar_one()
    assert "CASE WHEN NOT pg_catalog.pg_is_in_recovery() THEN" in source


def test_only_the_reading_roles_may_call_it(logins) -> None:
    with logins[0].connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT r, has_function_privilege(r, :f, 'EXECUTE') FROM unnest("
                "ARRAY['app_user','platform_api','outbox_dispatcher',"
                "'platform_outbox_dispatcher']) r"
            ),
            {"f": FUNCTION},
        ).all()
        definer, config, public = conn.execute(
            sa.text(
                "SELECT prosecdef, proconfig, EXISTS (SELECT 1 FROM "
                "aclexplode(proacl) a WHERE a.grantee = 0) FROM pg_proc "
                "WHERE oid = CAST(:f AS regprocedure)"
            ),
            {"f": FUNCTION},
        ).one()
    assert dict(rows) == {
        "app_user": True,
        "platform_api": True,
        "outbox_dispatcher": False,
        "platform_outbox_dispatcher": False,
    }
    assert (definer, public) == (False, False)
    assert config == ["search_path=pg_catalog, pg_temp"]


@pytest.mark.parametrize(
    "damage",
    [
        f"DROP FUNCTION {FUNCTION}",
        f"CREATE OR REPLACE FUNCTION {FUNCTION} RETURNS timestamptz LANGUAGE sql "
        "AS 'SELECT NULL::timestamptz'",
        "ALTER TABLE {schema}.settle_notes DISABLE TRIGGER dotmac_stamp_settle_notes",
        "CREATE OR REPLACE FUNCTION {schema}.dotmac_stamp_settle_notes() RETURNS "
        "trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END'",
    ],
    ids=["missing", "no-answer", "disabled", "unmarked"],
)
def test_without_a_working_fence_nothing_is_published(logins, damage) -> None:
    writer, reader = logins
    committed_save(writer)
    wait_past_horizon()
    with writer.connect() as conn:
        transaction = conn.begin()
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
        try:
            conn.execute(sa.text(damage.format(schema=schema)))
            db = Session(bind=conn, join_transaction_mode="create_savepoint")
            db.execute(
                sa.text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(TENANT)},
            )
            with pytest.raises(ResourceUnavailableError):
                changes_page(db, DECL, principal=KEY)
        finally:
            transaction.rollback()


def test_a_reader_that_may_not_execute_is_refused(logins) -> None:
    writer, reader = logins
    with writer.begin() as conn:
        conn.execute(sa.text(f"REVOKE EXECUTE ON FUNCTION {FUNCTION} FROM app_user"))
    try:
        with pytest.raises(ResourceUnavailableError):
            read(reader)
    finally:
        with writer.begin() as conn:
            conn.execute(sa.text(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO app_user"))

# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""The app-feed connector against the kernel's real publishing on PostgreSQL.

A test app serves ``changes_page`` from its own database over HTTP; an
organisation's integrator tables, used as ``app_user``, read it with their own
connection, sealed key, bound address range and checkpoints. Needs
``TEST_DATABASE_URL`` with a role that may create databases and roles, and the
``app_user``/``app_admin`` logins of the other isolation tests. All data is made
up.
"""

from __future__ import annotations

import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
import uvicorn
from alembic.migration import MigrationContext
from alembic.operations import Operations
from dotmac_connector_app_feed import CAPABILITY, KEY_BINDING, AppFeedPlugin
from dotmac_integration import (
    CapabilityContract,
    CapabilityOwner,
    CapabilityRegistry,
    ConnectorRegistry,
    NetworkTarget,
    PollConnectorRaised,
    add_binding,
    create_draft,
    enable,
    ensure_polling_checkpoint,
    poll_once,
    put_config_revision,
    put_connector_secret,
    set_binding_enabled,
)
from dotmac_integration.app_feed import (
    FEED_FORMAT,
    FORMAT_HEADER,
    RESOURCE_HEADER,
    SOURCE_HEADER,
)
from dotmac_integration.engine_context import running_in_task
from dotmac_integration.ingress import ReceiptWriteFailed
from dotmac_kernel.config import settings
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.file_origin import loading_a_file
from dotmac_kernel.machine_auth import MachinePrincipal
from dotmac_kernel.resource_api import (
    InvalidCursorError,
    ResourceDeclaration,
    ResourceScopes,
    ResourceUnavailableError,
    changes_page,
    stamping_trigger_ddl,
)
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import DateTime, Integer, String, Uuid, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.pool import NullPool

from tests.test_integration_isolation import migrated_scratch  # noqa: F401
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    app,
    keys,
    organisations,
)

_SAVE_MARK = import_module(
    "dotmac_kernel.migrations.versions.20261226_0053_settle_save_mark"
)
HORIZON = timedelta(seconds=1)
KEY = "made-up-" + uuid.uuid4().hex

#: The composing app declares the capability; the connector never mints one.
CONTRACT = CapabilityContract(
    capability_id=CAPABILITY,
    owner=CapabilityOwner(application="beta", module="copies"),
    summary="changes of another application's list",
    observation_schema={
        "type": "object",
        "required": ["source_application", "resource", "id", "version", "deleted"],
    },
)


class _Base(DeclarativeBase):
    pass


class Thing(_Base):
    __tablename__ = "feed_things"
    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(50))
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now()
    )
    deleted_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))


DECLARATION = ResourceDeclaration(
    name="things",
    model=Thing,
    scopes=ResourceScopes(read="things:read"),
    serialize=lambda t: {"id": str(t.id), "name": t.name},
    stamped_by_trigger=True,
    settle_horizon=HORIZON,
    tenant_id_column=None,
)


@pytest.fixture()
def publisher(admin_engine) -> Iterator[SimpleNamespace]:
    """Its own database, so only its own sessions bear on the settle fence."""
    if admin_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL required")
    suffix = uuid.uuid4().hex[:10]
    database = f"feed_{suffix}"
    logins = {"app": f"feed_app_{suffix}", "other": f"feed_other_{suffix}"}
    password = uuid.uuid4().hex
    server = sa.create_engine(
        admin_engine.url, isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    with server.connect() as conn:
        conn.execute(sa.text(f"CREATE DATABASE {database}"))
        for login in logins.values():
            conn.execute(sa.text(f"CREATE ROLE {login} LOGIN PASSWORD '{password}'"))
    url = admin_engine.url.set(database=database)
    owner = sa.create_engine(url, poolclass=NullPool)
    with owner.begin() as conn:
        # The kernel's function for the fence, by its own migration (0053).
        with Operations.context(MigrationContext.configure(conn)):
            _SAVE_MARK.upgrade()
        for login in logins.values():
            conn.execute(
                sa.text(
                    "GRANT EXECUTE ON FUNCTION"
                    f" public.dotmac_oldest_unfinished_save() TO {login}"
                )
            )
        _Base.metadata.create_all(conn)
        for statement in stamping_trigger_ddl("feed_things"):
            conn.execute(sa.text(statement))
        for login in logins.values():
            conn.execute(sa.text(f"GRANT USAGE ON SCHEMA public TO {login}"))
            conn.execute(
                sa.text(f"GRANT SELECT, INSERT, UPDATE ON feed_things TO {login}")
            )
    engines = {
        name: sa.create_engine(
            url.set(username=login, password=password), poolclass=NullPool
        )
        for name, login in logins.items()
    }
    try:
        yield SimpleNamespace(**engines)
    finally:
        for value in engines.values():
            value.dispose()
        with server.connect() as conn:
            conn.execute(sa.text(f"DROP DATABASE {database} WITH (FORCE)"))
            for login in logins.values():
                conn.execute(sa.text(f"DROP ROLE {login}"))


def _record(thing: Thing) -> dict[str, object]:
    # PostgreSQL cannot hold a NUL, but a publisher may still send one.
    name = "a\x00b" if thing.name == "nul" else thing.name
    return {"id": str(thing.id), "name": name}


LISTS = {
    "things": replace(DECLARATION, serialize=_record),
    "others": replace(DECLARATION, name="others"),
}


def _test_app(
    engine: sa.Engine,
    tenant: uuid.UUID,
    broken: set[str],
    refused: set[str] | None = None,
) -> FastAPI:
    served = FastAPI()

    @served.get("/api/v1/{resource}/changes")
    def changes(request: Request, resource: str, limit: int, after: str | None = None):
        if request.headers.get("X-Api-Key") != KEY or resource in (refused or ()):
            return JSONResponse({}, status_code=401)
        if resource in broken:
            return JSONResponse({}, status_code=500)
        principal = MachinePrincipal(
            credential_id=uuid.uuid4(),
            tenant_id=tenant,
            label="reader",
            application="beta",
            scopes=frozenset({"things:read"}),
        )
        with Session(engine) as db:
            db.execute(
                sa.text("SELECT set_config('app.current_tenant', :t, false)"),
                {"t": str(tenant)},
            )
            try:
                page = changes_page(
                    db, LISTS[resource], principal=principal, after=after, limit=limit
                )
            except ResourceUnavailableError:
                return JSONResponse({}, status_code=503)
            except InvalidCursorError:
                return JSONResponse({}, status_code=400)
            except DomainError:
                return JSONResponse({}, status_code=403)
            return JSONResponse(
                page.as_dict(),
                headers={
                    FORMAT_HEADER: FEED_FORMAT,
                    SOURCE_HEADER: "alpha",
                    RESOURCE_HEADER: resource,
                },
            )

    return served


@contextmanager
def _serving(served: FastAPI) -> Iterator[tuple[str, int]]:
    server = uvicorn.Server(
        uvicorn.Config(served, host="127.0.0.1", port=0, log_level="critical")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        ends = time.monotonic() + 10
        while not server.started and time.monotonic() < ends:
            time.sleep(0.02)
        assert server.started
        yield server.servers[0].sockets[0].getsockname()[:2]
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.fixture()
def integrator(publisher, app, organisations, monkeypatch) -> Iterator[SimpleNamespace]:
    """One connection of one organisation with a polling job for each list."""
    monkeypatch.setattr(settings, "environment", "development")  # plain HTTP
    broken: set[str] = set()
    with _serving(_test_app(publisher.app, uuid.uuid4(), broken)) as where:

        def connect(address, timeout):
            assert address == ("127.0.0.1", 443)
            return socket.create_connection(where, timeout)

        ahead = [timedelta()]
        found = _connect(
            app, organisations[0], connect, lambda: datetime.now(UTC) + ahead[0]
        )
        found.broken = broken
        found.ahead = ahead
        yield found


def _connect(app, tenant_id: uuid.UUID, connect, now) -> SimpleNamespace:
    registry = ConnectorRegistry((AppFeedPlugin(connect=connect, now=now),))
    jobs: dict[str, uuid.UUID] = {}
    with app(tenant_id) as db:
        installation = create_draft(
            db,
            registry=registry,
            connector_key="app_feed",
            name=f"alpha {uuid.uuid4().hex[:8]}",
            tenant_id=tenant_id,
        )
        targets = (NetworkTarget("127.0.0.0/8", "tcp", 443, 443),)
        put_connector_secret(db, installation, "read-key", KEY, network_targets=targets)
        binding = add_binding(
            db, installation, registry=registry, capability_id=CAPABILITY
        )
        put_config_revision(
            db,
            installation,
            registry=registry,
            config={
                "address": "127.0.0.1",
                "port": 443,
                "source_application": "alpha",
                "page_size": 2,
            },
            secret_refs={KEY_BINDING: "read-key"},
            network_targets=targets,
        )
        enable(db, installation, registry=registry, secrets={KEY_BINDING: KEY})
        set_binding_enabled(db, installation, binding, registry=registry, enabled=True)
        for resource in LISTS:
            jobs[resource] = ensure_polling_checkpoint(
                db,
                capability_binding_id=binding.id,
                job_key=resource,
                registry=registry,
                tenant_id=tenant_id,
            ).checkpoint.id
        binding_id = binding.id
        db.commit()

    @contextmanager
    def unit_of_work() -> Iterator[Session]:
        with app(tenant_id) as db:
            yield db
            db.commit()

    def poll(resource: str = "things"):
        with running_in_task():
            return poll_once(
                checkpoint_id=jobs[resource],
                registry=registry,
                unit_of_work=unit_of_work,
                capabilities=CapabilityRegistry((CONTRACT,)),
                tenant_id=tenant_id,
            )

    def received(resource: str = "things") -> list[tuple[str, bool]]:
        with app(tenant_id) as db:
            rows = db.scalars(
                text(
                    "SELECT payload_json FROM mod_intg.tenant_inbox_receipts"
                    " WHERE capability_binding_id = :b"
                    " AND payload_json->>'resource' = :r"
                ),
                {"b": binding_id, "r": resource},
            ).all()
        return sorted(
            (row["id"], True) if row["deleted"] else (row["record"]["name"], False)
            for row in rows
        )

    def cursor(resource: str = "things"):
        with app(tenant_id) as db:
            return tuple(
                db.execute(
                    text(
                        "SELECT version, cursor_json FROM"
                        " mod_intg.tenant_polling_checkpoints WHERE id = :c"
                    ),
                    {"c": jobs[resource]},
                ).one()
            )

    return SimpleNamespace(
        poll=poll, received=received, cursor=cursor, registry=registry, jobs=jobs
    )


def _insert(db: Session, name: str) -> uuid.UUID:
    ident = uuid.uuid4()
    db.add(Thing(id=ident, name=name))
    db.flush()
    return ident


def _settle() -> None:
    time.sleep(HORIZON.total_seconds() + 0.3)


def _names(integrator, resource: str = "things") -> list[str]:
    return sorted(
        name for name, deleted in integrator.received(resource) if not deleted
    )


def test_a_loaded_record_stands_in_the_list_like_any_other(
    publisher, integrator
) -> None:
    with Session(publisher.app) as db, loading_a_file():
        _insert(db, "loaded")
        db.commit()
    _settle()
    assert integrator.poll().recorded == 1
    assert _names(integrator) == ["loaded"]


def test_records_and_deletions_arrive_page_by_page(publisher, integrator) -> None:
    with Session(publisher.app) as db:
        gone = _insert(db, "one")
        _insert(db, "two")
        db.commit()
        _insert(db, "three")
        db.commit()
    _settle()
    first = integrator.poll()
    assert (first.recorded, first.has_more) == (2, True)
    second = integrator.poll()
    assert (second.recorded, second.has_more) == (1, False)
    at_end = integrator.cursor()[1]
    assert integrator.poll().recorded == 0
    assert integrator.cursor()[1] == at_end

    with Session(publisher.app) as db:
        db.get(Thing, gone).deleted_at = sa.func.clock_timestamp()
        db.commit()
    _settle()
    assert integrator.poll().recorded == 1
    assert (str(gone), True) in integrator.received()
    assert _names(integrator) == ["one", "three", "two"]


def test_a_slow_save_by_the_same_login_holds_the_list(publisher, integrator) -> None:
    with Session(publisher.app) as slow, Session(publisher.app) as fast:
        _insert(slow, "slow")
        _insert(fast, "fast")
        fast.commit()
        _settle()
        assert integrator.poll().recorded == 0  # "fast" is held back behind it
        slow.commit()
    _settle()
    integrator.poll()
    assert _names(integrator) == ["fast", "slow"]


def test_one_hanging_save_fails_the_list_only_once_it_is_empty(
    publisher, integrator
) -> None:
    with Session(publisher.app) as db:
        _insert(db, "early")
        db.commit()
    _settle()
    with Session(publisher.other) as slow:
        _insert(slow, "slow")  # another login's open save
        with Session(publisher.app) as fast:
            _insert(fast, "fast")
            fast.commit()
        _settle()
        integrator.ahead[0] = timedelta(minutes=20)
        assert integrator.poll().recorded == 1  # far behind, still taken in
        assert _names(integrator) == ["early"]
        before = integrator.cursor()
        with pytest.raises(PollConnectorRaised) as caught:
            integrator.poll()
        assert caught.value.exception_type == "FeedSourceUnfinished"
        assert integrator.cursor() == before
        slow.commit()
    # The save ends; the next polls recover with nothing done by anybody.
    integrator.ahead[0] = timedelta()
    _settle()
    assert integrator.poll().recorded == 2
    assert integrator.poll().recorded == 0
    assert _names(integrator) == ["early", "fast", "slow"]


def test_overlapping_long_saves_never_stop_the_list(publisher, integrator) -> None:
    integrator.ahead[0] = timedelta(minutes=20)  # the horizon is always far behind
    open_save = Session(publisher.other)
    _insert(open_save, "slow0")
    try:
        for turn in (1, 2, 3):
            with Session(publisher.app) as db:
                _insert(db, f"fast{turn}")
                db.commit()
            # The fence counts whole seconds: the next save starts in a later one.
            time.sleep(1.1)
            following = Session(publisher.other)
            _insert(following, f"slow{turn}")  # starts before the last one ends
            open_save.commit()
            open_save.close()
            open_save = following
            _settle()
            assert integrator.poll().recorded == 2
        open_save.commit()
    finally:
        open_save.close()
    _settle()
    assert integrator.poll().recorded == 1
    assert _names(integrator) == sorted(
        ["slow0", "slow1", "slow2", "slow3", "fast1", "fast2", "fast3"]
    )


def test_each_list_of_a_connection_has_its_own_cursor_and_faults(
    publisher, integrator
) -> None:
    with Session(publisher.app) as db:
        _insert(db, "one")
        db.commit()
    _settle()
    integrator.poll("things")
    assert integrator.cursor("others") == (1, {"cursor": None})
    integrator.poll("others")

    with Session(publisher.app) as db:
        _insert(db, "two")
        db.commit()
    _settle()
    integrator.broken.add("others")
    before = integrator.cursor("others")
    with pytest.raises(PollConnectorRaised):
        integrator.poll("others")
    assert integrator.poll("things").recorded == 1
    assert integrator.cursor("others") == before
    assert _names(integrator) == ["one", "two"]
    assert _names(integrator, "others") == ["one"]


def test_a_nul_character_moves_nothing_and_leaves_the_other_list_running(
    publisher, integrator
) -> None:
    """The organisation's tables refuse it; the page is recorded whole or not."""
    with Session(publisher.app) as db:
        _insert(db, "nul")
        _insert(db, "fine")
        db.commit()
    _settle()
    before = integrator.cursor("things")
    with pytest.raises(ReceiptWriteFailed):
        integrator.poll("things")
    assert integrator.cursor("things") == before
    assert integrator.received("things") == []
    assert integrator.poll("others").recorded == 2

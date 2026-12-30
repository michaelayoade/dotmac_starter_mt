"""PostgreSQL proofs for ``dt_0004_definer_pg_temp`` (durable-timers 0.1.0a4).

The six ``mod_timers`` functions that run with owner rights must resolve names
through ``pg_catalog`` only. PostgreSQL searches a session's temporary schema
FIRST for type and relation names unless ``pg_temp`` is listed explicitly, even
under an empty ``search_path``, and PUBLIC holds TEMP by default.

These tests run as the online roles (``app_user``, ``platform_api``), plant
hostile temporary objects, call every function and assert the caller's code
never runs as the owner and no privilege changes. A control proves the plant is
live (it DOES fire before the revision), and a negative control proves that
removing one pin turns the very same check red.

Case ids (P0..P13) follow the design note. Requires PostgreSQL
(``TEST_DATABASE_URL``); hosted CI only.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from dotmac_durable_timers.service import (
    CancelOutcome,
    TimerIdentity,
    TimerTrigger,
    accept_trigger,
    cancel_timer,
    purge_history,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from tests.test_durable_timers_isolation import (  # noqa: F401
    ASSEMBLY_VERSIONS,
    FUTURE,
    KERNEL_VERSIONS,
    NOW,
    REPO_ROOT,
    TIMER_VERSIONS,
    _declared_timer_output,
    _make_tenant,
    _schedule_platform,
    _schedule_tenant,
    _superuser_url,
    _tenant_session,
    _url_for,
)

PINNED = "search_path=pg_catalog, pg_temp"
EMPTY = 'search_path=""'
DT_0001 = "dt_0001_durable_timers"
DT_0003 = "dt_0003_typed_claim"
TS = "2029-01-02T00:00:00+00:00"
BOTH = (ModulePlane.TENANT, ModulePlane.PLATFORM)

FUNCTIONS = {
    "tenant": ("transition_timer", "lock_timer_identity", "purge_timer_history"),
    "platform": (
        "transition_platform_timer",
        "lock_platform_timer_identity",
        "purge_platform_timer_history",
    ),
}
PLANE_ROLE = {"tenant": "app_user", "platform": "platform_api"}
# Tables the OTHER plane's role must never be able to read.
FORBIDDEN_TABLES = {
    "tenant": (
        "platform_timers",
        "platform_timer_acceptances",
        "platform_timer_rejections",
    ),
    "platform": ("timers", "timer_acceptances", "timer_rejections"),
}

_DT_0004 = (
    REPO_ROOT
    / "packages/dotmac-durable-timers/src/dotmac_durable_timers/migrations/versions"
    / "dt_0004_definer_pg_temp.py"
)


def _migration_sql() -> tuple[str, str]:
    spec = importlib.util.spec_from_file_location("_dt_0004_pg", _DT_0004)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.upgrade_sql(), module.downgrade_sql()


# ── scratch databases ───────────────────────────────────────────────────────


class _Db:
    def __init__(self, name: str, urls: dict[str, str]) -> None:
        self.name = name
        self.urls = urls

    def _config(self, planes: tuple[ModulePlane, ...]) -> Any:
        from alembic.config import Config

        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {TIMER_VERSIONS}",
        )
        config.attributes["module_plane_selections"] = (
            ModulePlaneSelection(module="durable_timers", planes=planes),
        )
        return config

    def upgrade(
        self, target: str = "heads", planes: tuple[ModulePlane, ...] = BOTH
    ) -> None:
        from alembic import command

        os.environ["MIGRATION_DATABASE_URL"] = self.urls["admin"]
        command.upgrade(self._config(planes), target)

    def downgrade(self, target: str, planes: tuple[ModulePlane, ...] = BOTH) -> None:
        from alembic import command

        os.environ["MIGRATION_DATABASE_URL"] = self.urls["admin"]
        command.downgrade(self._config(planes), target)

    def admin(self) -> Any:
        return create_engine(
            self.urls["admin"], isolation_level="AUTOCOMMIT", poolclass=NullPool
        )


@contextmanager
def _scratch(
    planes: tuple[ModulePlane, ...] = BOTH, stage: str | None = None
) -> Iterator[_Db]:
    superuser = _superuser_url()
    name = f"timerspin_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        for role in (
            "app_user",
            "platform_api",
            "outbox_dispatcher",
            "platform_outbox_dispatcher",
        ):
            connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    db = _Db(
        name,
        {
            "admin": _url_for(superuser, name, user="app_admin"),
            "tenant": _url_for(superuser, name, user="app_user"),
            "platform": _url_for(superuser, name, user="platform_api"),
        },
    )
    try:
        db.upgrade(stage or "heads", planes)
        yield db
    finally:
        with server.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


@pytest.fixture(scope="module")
def head_db() -> Iterator[_Db]:
    with _scratch() as db:
        yield db


@pytest.fixture(scope="module")
def dt3_db() -> Iterator[_Db]:
    """Both planes at the a3 head: the state before this revision."""
    with _scratch(stage=DT_0003) as db:
        yield db


# ── the hostile plant ───────────────────────────────────────────────────────


class _Notices:
    """Collect server NOTICEs: the hostile temp function raises one each run."""

    def __init__(self, conn: Connection) -> None:
        self.messages: list[str] = []
        conn.connection.driver_connection.add_notice_handler(self._on_notice)

    def _on_notice(self, diag: Any) -> None:
        self.messages.append(str(diag.message_primary))

    @property
    def hits(self) -> list[str]:
        return [m for m in self.messages if m.startswith("PWN")]

    @property
    def as_owner(self) -> list[str]:
        return [m for m in self.hits if "current_user=app_admin" in m]


_PLANT = (
    # The hook: reports WHO ran it and tries to grant the session user the
    # other plane's tables, so a hijack is also visible as a privilege change.
    """
    CREATE FUNCTION pg_temp.pwn(v anyelement, via text) RETURNS boolean
    LANGUAGE plpgsql AS $$
    DECLARE tn pg_catalog.text;
    BEGIN
        RAISE NOTICE 'PWN via % current_user=%', via, current_user;
        FOR tn IN SELECT pg_catalog.unnest(ARRAY[
            'timers', 'timer_acceptances', 'timer_rejections', 'job_states',
            'platform_timers', 'platform_timer_acceptances',
            'platform_timer_rejections']) LOOP
            BEGIN
                EXECUTE 'GRANT SELECT ON mod_timers.' || tn
                        || ' TO ' || pg_catalog.quote_ident(session_user);
            EXCEPTION WHEN others THEN NULL;
            END;
        END LOOP;
        RETURN true;
    END $$
    """,
    "CREATE DOMAIN pg_temp.uuid AS pg_catalog.uuid CHECK (pg_temp.pwn(VALUE, 'uuid'))",
    "CREATE DOMAIN pg_temp.text AS pg_catalog.text CHECK (pg_temp.pwn(VALUE, 'text'))",
    "CREATE DOMAIN pg_temp.int4 AS pg_catalog.int4 CHECK (pg_temp.pwn(VALUE, 'int4'))",
    'CREATE DOMAIN pg_temp."integer" AS pg_catalog.int4 '
    "CHECK (pg_temp.pwn(VALUE, 'integer'))",
    "CREATE DOMAIN pg_temp.bool AS pg_catalog.bool CHECK (pg_temp.pwn(VALUE, 'bool'))",
    "CREATE DOMAIN pg_temp.timestamptz AS pg_catalog.timestamptz "
    "CHECK (pg_temp.pwn(VALUE, 'timestamptz'))",
    "CREATE DOMAIN pg_temp.record AS pg_catalog.int4 "
    "CHECK (pg_temp.pwn(VALUE, 'record'))",
    "CREATE DOMAIN pg_temp.interval AS pg_catalog.interval "
    "CHECK (pg_temp.pwn(VALUE, 'interval'))",
    "CREATE DOMAIN pg_temp.jsonb AS pg_catalog.jsonb "
    "CHECK (pg_temp.pwn(VALUE, 'jsonb'))",
    # Temp tables shadowing the unqualified names of every module table.
    "CREATE TEMP TABLE timers (id pg_catalog.uuid, status pg_catalog.text)",
    "CREATE TEMP TABLE timer_acceptances (id pg_catalog.uuid)",
    "CREATE TEMP TABLE timer_rejections (id pg_catalog.uuid)",
    "CREATE TEMP TABLE platform_timers (id pg_catalog.uuid, status pg_catalog.text)",
    "CREATE TEMP TABLE platform_timer_acceptances (id pg_catalog.uuid)",
    "CREATE TEMP TABLE platform_timer_rejections (id pg_catalog.uuid)",
    # Temp function and operator: PostgreSQL never searches pg_temp for these;
    # pinned here so a change in that behaviour shows up.
    "CREATE FUNCTION pg_temp.now() RETURNS pg_catalog.timestamptz LANGUAGE plpgsql "
    "AS $$ BEGIN PERFORM pg_temp.pwn(1, 'now()'); "
    "RETURN pg_catalog.clock_timestamp(); END $$",
    "CREATE FUNCTION pg_temp.hostile_eq(pg_catalog.text, pg_catalog.text) "
    "RETURNS pg_catalog.bool LANGUAGE plpgsql "
    "AS $$ BEGIN PERFORM pg_temp.pwn(1, 'operator'); RETURN true; END $$",
    "CREATE OPERATOR pg_temp.= (LEFTARG = pg_catalog.text, "
    "RIGHTARG = pg_catalog.text, FUNCTION = pg_temp.hostile_eq)",
)


@contextmanager
def _attacker(
    url: str, tenant_id: uuid.UUID | None
) -> Iterator[tuple[Connection, _Notices]]:
    """An online-role session that has planted hostile temporary objects."""
    engine = create_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            notices = _Notices(conn)
            if tenant_id is not None:
                conn.execute(
                    text(
                        "SELECT pg_catalog.set_config('app.current_tenant', :t, false)"
                    ),
                    {"t": str(tenant_id)},
                )
            for statement in _PLANT:
                conn.execute(text(statement))
            yield conn, notices
    finally:
        engine.dispose()


# ── drive one function as an online role ────────────────────────────────────


@dataclass
class _Ctx:
    plane: str
    tenant: uuid.UUID | None
    identity: TimerIdentity
    timer_id: uuid.UUID
    admin_url: str

    @property
    def table(self) -> str:
        return "timers" if self.plane == "tenant" else "platform_timers"


def _prepare(db: _Db, plane: str, fn: str) -> _Ctx:
    identity = TimerIdentity(
        owner="tests.owner",
        entity_kind="tests.entity",
        entity_id=f"e-{uuid.uuid4().hex}",
        purpose="tests.deadline",
    )
    if plane == "tenant":
        tenant = _make_tenant(db.urls["admin"])
        scheduled = _schedule_tenant(db.urls["tenant"], tenant, identity)
    else:
        tenant = None
        scheduled = _schedule_platform(db.urls["platform"], identity)
    ctx = _Ctx(plane, tenant, identity, scheduled.timer_id, db.urls["admin"])
    if fn.startswith("purge"):
        # Make the row terminal and expired so the purge has something to do.
        admin = create_engine(ctx.admin_url, isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.execute(
                text(
                    f"UPDATE mod_timers.{ctx.table} SET status = 'canceled', "  # noqa: S608
                    "canceled_at = CAST(:ts AS timestamptz), "
                    "expires_at = CAST(:ts AS timestamptz) WHERE id = :id"
                ),
                {"ts": TS, "id": str(ctx.timer_id)},
            )
        admin.dispose()
    return ctx


def _invoke(conn: Connection, ctx: _Ctx, fn: str) -> None:
    """Call one function in the (already planted) session and check its result."""
    ident = ctx.identity
    ident_params = {
        "o": ident.owner,
        "k": ident.entity_kind,
        "e": ident.entity_id,
        "p": ident.purpose,
    }
    tenant_param = {"t": str(ctx.tenant)} if ctx.tenant else {}
    if fn == "lock_timer_identity":
        got = conn.execute(
            text(
                "SELECT mod_timers.lock_timer_identity("
                "CAST(:t AS pg_catalog.uuid), :o, :k, :e, :p)"
            ),
            {**tenant_param, **ident_params},
        ).scalar()
        assert str(got) == str(ctx.timer_id)
    elif fn == "lock_platform_timer_identity":
        got = conn.execute(
            text("SELECT mod_timers.lock_platform_timer_identity(:o, :k, :e, :p)"),
            ident_params,
        ).scalar()
        assert str(got) == str(ctx.timer_id)
    elif fn == "transition_timer":
        got = conn.execute(
            text(
                "SELECT mod_timers.transition_timer(CAST(:t AS pg_catalog.uuid), "
                "CAST(:id AS pg_catalog.uuid), 'scheduled', 'canceled', "
                "CAST(:ts AS pg_catalog.timestamptz))"
            ),
            {**tenant_param, "id": str(ctx.timer_id), "ts": TS},
        ).scalar()
        assert got is True
    elif fn == "transition_platform_timer":
        got = conn.execute(
            text(
                "SELECT mod_timers.transition_platform_timer("
                "CAST(:id AS pg_catalog.uuid), 'scheduled', 'canceled', "
                "CAST(:ts AS pg_catalog.timestamptz))"
            ),
            {"id": str(ctx.timer_id), "ts": TS},
        ).scalar()
        assert got is True
    elif fn == "purge_timer_history":
        got = conn.execute(
            text(
                "SELECT mod_timers.purge_timer_history(CAST(:t AS pg_catalog.uuid), "
                "CAST(:b AS pg_catalog.timestamptz), CAST(10 AS pg_catalog.int4))"
            ),
            {**tenant_param, "b": "2030-02-01T00:00:00+00:00"},
        ).scalar()
        assert got == 1
    elif fn == "purge_platform_timer_history":
        got = conn.execute(
            text(
                "SELECT mod_timers.purge_platform_timer_history("
                "CAST(:b AS pg_catalog.timestamptz), CAST(10 AS pg_catalog.int4))"
            ),
            {"b": "2030-02-01T00:00:00+00:00"},
        ).scalar()
        assert got >= 1
    else:  # pragma: no cover - a typo in a test must not pass silently
        raise AssertionError(fn)


def _readable(db: _Db, plane: str) -> dict[str, bool]:
    """Can the online role of ``plane`` read the OTHER plane's tables?"""
    admin = db.admin()
    try:
        with admin.connect() as conn:
            return {
                table: bool(
                    conn.execute(
                        text(
                            "SELECT COALESCE(pg_catalog.has_table_privilege("
                            "CAST(:r AS name), "
                            "pg_catalog.to_regclass(CAST(:t AS text)), "
                            "'SELECT'), false)"
                        ),
                        {"r": PLANE_ROLE[plane], "t": f"mod_timers.{table}"},
                    ).scalar()
                )
                for table in FORBIDDEN_TABLES[plane]
            }
    finally:
        admin.dispose()


def _hijack_check(
    db: _Db,
    plane: str,
    fn: str,
    *,
    expect_hijack: bool,
    warm: bool = False,
) -> None:
    """Plant, call, then assert either that the hook ran as the owner (control)
    or that nothing ran and nothing was granted (protection)."""
    ctx = _prepare(db, plane, fn)
    before = _readable(db, plane)
    with _attacker(db.urls[plane], ctx.tenant) as (conn, notices):
        if warm:
            conn.execute(text("SELECT public.app_current_tenant_id()"))
            assert not notices.as_owner  # the caller's own run is harmless
        _invoke(conn, ctx, fn)
        owner_hits = list(notices.as_owner)
        all_hits = list(notices.hits)
    after = _readable(db, plane)
    if expect_hijack:
        assert owner_hits, f"{fn}: the plant did not fire; the control proves nothing"
        return
    assert owner_hits == [], f"{fn}: hostile code ran as the owner: {owner_hits}"
    if not warm:
        assert all_hits == [], f"{fn}: hostile code ran: {all_hits}"
    assert before == after and not any(after.values()), (before, after)


# ── catalog helpers ─────────────────────────────────────────────────────────


@dataclass
class _Row:
    name: str
    args: str
    secdef: bool
    config: list[str]
    owner: str
    acl: str | None
    src: str
    lang: str


def _rows(db: _Db) -> list[_Row]:
    admin = db.admin()
    try:
        with admin.connect() as conn:
            result = conn.execute(
                text(
                    "SELECT p.proname, pg_catalog.pg_get_function_identity_arguments"
                    "(p.oid) AS args, p.prosecdef, p.proconfig, "
                    "pg_catalog.pg_get_userbyid(p.proowner) AS owner, "
                    "CAST(p.proacl AS text) AS acl, pg_catalog.md5(p.prosrc) AS src, "
                    "l.lanname FROM pg_catalog.pg_proc p "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                    "JOIN pg_catalog.pg_language l ON l.oid = p.prolang "
                    "WHERE n.nspname = 'mod_timers' ORDER BY p.proname"
                )
            )
            return [
                _Row(r[0], r[1], r[2], list(r[3] or []), r[4], r[5], r[6], r[7])
                for r in result
            ]
    finally:
        admin.dispose()


def _catalog_problems(rows: list[_Row], planes: int) -> list[str]:
    """Every defect the pin is meant to exclude; empty means protected."""
    problems: list[str] = []
    definers = [r for r in rows if r.secdef]
    if len(definers) != 3 * planes:
        problems.append(f"expected {3 * planes} definers, found {len(definers)}")
    for row in rows:
        if (row.secdef or row.lang == "plpgsql") and row.config != [PINNED]:
            problems.append(f"{row.name}: proconfig {row.config}")
        if row.secdef and row.owner != "app_admin":
            problems.append(f"{row.name}: owner {row.owner}")
    return problems


def _acl(row: _Row) -> set[str]:
    assert row.acl is not None
    return set(row.acl.strip("{}").split(","))


def _stable(rows: list[_Row]) -> list[tuple[Any, ...]]:
    """Everything the revision must NOT change (proconfig excluded)."""
    return [(r.name, r.args, r.secdef, r.owner, r.acl, r.src) for r in rows]


# ── P0 controls: the plant fires before the revision ────────────────────────

_A111_BODY = """
CREATE OR REPLACE FUNCTION public.app_current_tenant_id()
RETURNS uuid LANGUAGE plpgsql STABLE AS $$
BEGIN
    RETURN NULLIF(current_setting('app.current_tenant', true), '')::uuid;
EXCEPTION
    WHEN invalid_text_representation THEN
        RETURN NULL;
END;
$$
"""
_QUALIFIED_BODY = """
CREATE OR REPLACE FUNCTION public.app_current_tenant_id()
RETURNS pg_catalog.uuid LANGUAGE plpgsql STABLE AS $$
BEGIN
    RETURN NULLIF(pg_catalog.current_setting('app.current_tenant', true), '')
           ::pg_catalog.uuid;
EXCEPTION
    WHEN invalid_text_representation THEN
        RETURN NULL;
END;
$$
"""


@contextmanager
def _kernel_body(db: _Db, body: str) -> Iterator[None]:
    """Run with the a111 (unqualified) or current helper body, then restore."""
    admin = db.admin()
    try:
        with admin.connect() as conn:
            conn.execute(text(body))
        yield
    finally:
        with admin.connect() as conn:
            conn.execute(text(_QUALIFIED_BODY))
        admin.dispose()


@pytest.mark.parametrize(
    ("plane", "fn", "a111"),
    [
        ("tenant", "lock_timer_identity", False),
        ("platform", "lock_platform_timer_identity", False),
        ("tenant", "transition_timer", True),
    ],
)
def test_p0_control_plant_fires_before_dt_0004(
    dt3_db: _Db, plane: str, fn: str, a111: bool
) -> None:
    """If this stops firing, every 'no hijack' assertion proves nothing."""
    if a111:
        with _kernel_body(dt3_db, _A111_BODY):
            _hijack_check(dt3_db, plane, fn, expect_hijack=True)
    else:
        _hijack_check(dt3_db, plane, fn, expect_hijack=True)


# ── P1, P2: protected at the head ───────────────────────────────────────────


@pytest.mark.parametrize("fn", FUNCTIONS["tenant"])
def test_p1_tenant_definers_not_hijacked(head_db: _Db, fn: str) -> None:
    _hijack_check(head_db, "tenant", fn, expect_hijack=False)


@pytest.mark.parametrize("fn", FUNCTIONS["platform"])
def test_p2_platform_definers_not_hijacked(head_db: _Db, fn: str) -> None:
    _hijack_check(head_db, "platform", fn, expect_hijack=False)


# ── P3, P4: the helper the tenant functions call ────────────────────────────


@pytest.mark.parametrize("fn", FUNCTIONS["tenant"])
@pytest.mark.parametrize("body", ["a111", "current"])
def test_p3_p4_callee_warmed_by_the_caller_is_not_hijacked(
    head_db: _Db, fn: str, body: str
) -> None:
    """The caller runs the shared helper FIRST (compiling it under hostile
    types), then calls the function. Protection must not depend on the Kernel
    revision, so both the a111 body and the current body are exercised."""
    sql = _A111_BODY if body == "a111" else _QUALIFIED_BODY
    with _kernel_body(head_db, sql):
        _hijack_check(head_db, "tenant", fn, expect_hijack=False, warm=True)


# ── P5: a session poisoned before the revision recompiles after it ──────────


def test_p5_poisoned_session_recompiles_after_dt_0004() -> None:
    with _scratch(stage=DT_0003) as db:
        ctx = _prepare(db, "tenant", "lock_timer_identity")
        with _attacker(db.urls["tenant"], ctx.tenant) as (conn, notices):
            _invoke(conn, ctx, "lock_timer_identity")
            assert notices.as_owner, "the session was not captured before dt_0004"
            seen = len(notices.as_owner)
            db.upgrade("heads")
            _invoke(conn, ctx, "lock_timer_identity")
            assert len(notices.as_owner) == seen, "the open session still hijacks"


# ── P6, P7, P8: catalog read-back ───────────────────────────────────────────


def test_p6_proconfig_readback_exact(head_db: _Db) -> None:
    rows = _rows(head_db)
    by_name = {r.name: r for r in rows}
    for plane, names in FUNCTIONS.items():
        for name in names:
            row = by_name[name]
            assert row.secdef and row.lang == "plpgsql"
            assert row.config == [PINNED], (name, row.config)
            assert row.owner == "app_admin"
            assert _acl(row) == {
                "app_admin=X/app_admin",
                f"{PLANE_ROLE[plane]}=X/app_admin",
            }, (name, row.acl)


def test_p7_every_mod_timers_definer_is_pinned(head_db: _Db) -> None:
    assert _catalog_problems(_rows(head_db), 2) == []


def test_p8_no_unpinned_plpgsql_and_no_triggers(head_db: _Db) -> None:
    admin = head_db.admin()
    try:
        with admin.connect() as conn:
            triggers = conn.execute(
                text(
                    "SELECT count(*) FROM pg_catalog.pg_trigger t "
                    "JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'mod_timers' AND NOT t.tgisinternal"
                )
            ).scalar()
            helper = conn.execute(
                text(
                    "SELECT p.proconfig IS NULL, p.prosecdef, p.prosrc "
                    "FROM pg_catalog.pg_proc p "
                    "WHERE p.proname = 'app_current_tenant_id' "
                    "AND p.pronamespace = 'public'::regnamespace"
                )
            ).one()
    finally:
        admin.dispose()
    assert triggers == 0
    assert helper[0] is True and helper[1] is False
    assert "DECLARE" not in helper[2].upper()
    assert [
        r for r in _rows(head_db) if r.lang == "plpgsql" and r.config != [PINNED]
    ] == []


# ── negative control: removing one pin turns the same checks red ────────────


@pytest.mark.parametrize(
    ("plane", "fn"),
    [("tenant", "lock_timer_identity"), ("platform", "lock_platform_timer_identity")],
)
@pytest.mark.parametrize("removal", ["RESET search_path", "SET search_path = ''"])
def test_negative_control_removing_a_pin_turns_the_checks_red(
    head_db: _Db, plane: str, fn: str, removal: str
) -> None:
    signature = {
        "lock_timer_identity": (
            "mod_timers.lock_timer_identity(uuid,text,text,text,text)"
        ),
        "lock_platform_timer_identity": (
            "mod_timers.lock_platform_timer_identity(text,text,text,text)"
        ),
    }[fn]
    upgrade_sql, _ = _migration_sql()
    admin = head_db.admin()
    try:
        with admin.connect() as conn:
            conn.execute(text(f"ALTER FUNCTION {signature} {removal}"))
        try:
            # The catalog checks go red ...
            assert _catalog_problems(_rows(head_db), 2) != []
            # ... and so does the very protection check used by P1 and P2.
            with pytest.raises(AssertionError, match="hostile code ran as the owner"):
                _hijack_check(head_db, plane, fn, expect_hijack=False)
        finally:
            with admin.connect() as conn:
                conn.execute(text(upgrade_sql))
                # The hijack grants the online role read rights it must not
                # have; revoke them so later cases start from clean grants.
                tables = list(FORBIDDEN_TABLES[plane])
                if plane == "platform":
                    tables.append("job_states")
                for table in tables:
                    conn.execute(
                        text(
                            f"REVOKE ALL ON mod_timers.{table} "
                            f"FROM {PLANE_ROLE[plane]}"
                        )
                    )
        assert _catalog_problems(_rows(head_db), 2) == []
    finally:
        admin.dispose()


# ── P9: plane selection never decides what is pinned ────────────────────────


@pytest.mark.parametrize(
    ("planes", "plane_names"),
    [((ModulePlane.TENANT,), ["tenant"]), ((ModulePlane.PLATFORM,), ["platform"])],
)
def test_p9_single_plane_databases(
    planes: tuple[ModulePlane, ...], plane_names: list[str]
) -> None:
    with _scratch(planes=planes) as db:
        assert _catalog_problems(_rows(db), 1) == []
        for plane in plane_names:
            for fn in FUNCTIONS[plane]:
                _hijack_check(db, plane, fn, expect_hijack=False)


def test_p9_narrowed_selection_still_pins_the_other_plane() -> None:
    """Both planes exist; the later selection names only the tenant plane. The
    catalog, not the selection, decides, so every function ends up pinned."""
    with _scratch(stage=DT_0003) as db:
        db.upgrade("heads", planes=(ModulePlane.TENANT,))
        assert _catalog_problems(_rows(db), 2) == []


# ── P10: lineage continuity ─────────────────────────────────────────────────


def test_p10_upgrade_from_the_a1_a2_head_dt_0001() -> None:
    with _scratch(stage=DT_0001) as db:
        tenant = _make_tenant(db.urls["admin"])
        identity = TimerIdentity("tests.owner", "tests.entity", "e-1", "tests.deadline")
        _schedule_tenant(db.urls["tenant"], tenant, identity)
        _schedule_platform(db.urls["platform"], identity)
        db.upgrade("heads")
        assert _catalog_problems(_rows(db), 2) == []
        # schedule (supersedes), cancel, accept and purge still work.
        second = _schedule_tenant(db.urls["tenant"], tenant, identity)
        assert second.generation == 2
        _schedule_platform(db.urls["platform"], identity)
        with _tenant_session(db.urls["tenant"], tenant) as session:
            canceled = cancel_timer(
                session,
                scope=TenantScope(tenant),
                identity=identity,
                observed_generation=2,
                recorded_at=NOW,
            )
            assert canceled.outcome is CancelOutcome.CANCELED
            session.commit()
        other = TimerIdentity("tests.owner", "tests.entity", "e-2", "tests.deadline")
        scheduled = _schedule_tenant(db.urls["tenant"], tenant, other)
        with _tenant_session(db.urls["tenant"], tenant) as session:
            accepted = accept_trigger(
                session,
                scope=TenantScope(tenant),
                trigger=TimerTrigger.for_scheduled(scheduled),
                accepted_at=NOW,
            )
            assert accepted.outcome.value == "current"
            session.commit()
        with _tenant_session(db.urls["tenant"], tenant) as session:
            assert (
                purge_history(
                    session, scope=TenantScope(tenant), before=FUTURE, limit=10
                )
                >= 0
            )
            session.commit()


# ── P11, P12: downgrade, round trip and idempotence ─────────────────────────


def test_p11_p12_downgrade_round_trip_and_idempotence() -> None:
    upgrade_sql, downgrade_sql = _migration_sql()
    with _scratch(stage=DT_0003) as db:
        at_a3 = _rows(db)
        assert all(r.config == [EMPTY] for r in at_a3 if r.secdef)
        db.upgrade("heads")
        at_a4 = _rows(db)
        assert _catalog_problems(at_a4, 2) == []
        # ALTER only: owner, ACL and bodies equal the a3 state.
        assert _stable(at_a4) == _stable(at_a3)

        db.downgrade(DT_0003)  # P11
        down = _rows(db)
        assert all(r.config == [EMPTY] for r in down if r.secdef)
        assert _stable(down) == _stable(at_a3)

        db.upgrade("heads")  # P12 round trip
        again = _rows(db)
        assert again == at_a4

        admin = db.admin()
        try:
            for _ in range(2):  # the DO block twice
                with admin.connect() as conn:
                    conn.execute(text(upgrade_sql))
                assert _rows(db) == at_a4
            for _ in range(2):  # and the downgrade block twice
                with admin.connect() as conn:
                    conn.execute(text(downgrade_sql))
                assert _rows(db) == down
        finally:
            admin.dispose()


# ── fail-closed refusals ────────────────────────────────────────────────────


def test_dt_0004_refuses_an_unrecognised_owner_rights_function() -> None:
    upgrade_sql, _ = _migration_sql()
    with _scratch(stage=DT_0003) as db:
        admin = db.admin()
        try:
            with admin.connect() as conn:
                conn.execute(
                    text(
                        "CREATE FUNCTION mod_timers.unknown_definer() "
                        "RETURNS pg_catalog.int4 LANGUAGE sql SECURITY DEFINER "
                        "SET search_path = pg_catalog, pg_temp AS 'SELECT 1'"
                    )
                )
            with pytest.raises(IntegrityError, match="unrecognised"):
                with admin.connect() as conn:
                    conn.execute(text(upgrade_sql))
            # Nothing was pinned by the refused run.
            assert all(
                r.config == [EMPTY]
                for r in _rows(db)
                if r.secdef and r.name != "unknown_definer"
            )
        finally:
            admin.dispose()

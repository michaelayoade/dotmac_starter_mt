"""Temp-schema (`pg_temp`) hijack probes for every kernel SECURITY DEFINER path.

Kernel revision 0037. PostgreSQL searches the session's temp schema FIRST for
relation and TYPE names unless `pg_temp` is listed, even under
`search_path = ''`, and PUBLIC holds TEMP by default. A role that can run SQL can
therefore shadow `uuid`/`text`/... or a table name that a definer (or a callee
such as `app_current_tenant_id()`) resolves, and run code as the definer's owner.

These tests run as non-owner roles (the dispatchers), plant a hostile temp
schema, call every definer and assert the caller's code never runs and no
privilege changes. A control proves the plant is live: the same temp `uuid`
domain DOES fire for an unqualified `::uuid` cast under an empty path, so a
clean result is not a probe that cannot fire.

Requires real PostgreSQL (TEST_DATABASE_URL).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

TENANT_CLAIM = "public.claim_outbox_batch(text, integer, integer)"
TENANT_SETTLE = (
    "public.settle_outbox_event(uuid, text, text, timestamptz, integer, text)"
)
TYPED_CLAIM = "public.claim_outbox_batch_by_type(text, integer, integer, text[])"
PLATFORM_CLAIM = "public.claim_platform_outbox_batch(text, integer, integer)"
PLATFORM_SETTLE = (
    "public.settle_platform_outbox_event(uuid, text, text, timestamptz, integer, text)"
)
KERNEL_DEFINERS = {
    "claim_outbox_batch",
    "settle_outbox_event",
    "claim_outbox_batch_by_type",
    "claim_platform_outbox_batch",
    "settle_platform_outbox_event",
}


def _role_url(role: str) -> str:
    base = os.getenv("TEST_DATABASE_URL")
    if not base:
        pytest.skip("TEST_DATABASE_URL not set — these tests need Postgres")
    scheme_userhost, _, db = base.rpartition("/")
    scheme, _, userhost = scheme_userhost.partition("://")
    host = userhost.rpartition("@")[2]
    return f"{scheme}://{role}@{host}/{db}"


@pytest.fixture(scope="module")
def tenant_dispatcher() -> Generator[Engine, None, None]:
    engine = create_engine(
        _role_url("outbox_dispatcher"), future=True, poolclass=NullPool
    )
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def platform_dispatcher() -> Generator[Engine, None, None]:
    engine = create_engine(
        _role_url("platform_outbox_dispatcher"), future=True, poolclass=NullPool
    )
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app_user_engine() -> Generator[Engine, None, None]:
    engine = create_engine(_role_url("app_user"), future=True, poolclass=NullPool)
    yield engine
    engine.dispose()


class _Notices:
    """Collect server NOTICEs: the hostile temp function raises one each run."""

    def __init__(self, conn: Connection) -> None:
        self.messages: list[str] = []
        conn.connection.driver_connection.add_notice_handler(self._on_notice)

    def _on_notice(self, diag) -> None:
        self.messages.append(str(diag.message_primary))

    @property
    def hits(self) -> list[str]:
        return [m for m in self.messages if m.startswith("PWN")]


# A temp function that records WHO ran it, and tries to escalate its caller.
_PLANT = (
    # The hook. Reports current_user; tries to grant the session user the owner
    # table so a hijack would also be visible as a privilege change.
    """
    CREATE FUNCTION pg_temp.pwn(v anyelement, via text) RETURNS boolean
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE NOTICE 'PWN via % current_user=%', via, current_user;
        BEGIN
            EXECUTE 'GRANT SELECT ON public.outbox_events TO '
                    || pg_catalog.quote_ident(session_user);
            EXECUTE 'GRANT SELECT ON public.platform_outbox_events TO '
                    || pg_catalog.quote_ident(session_user);
        EXCEPTION WHEN others THEN NULL;
        END;
        RETURN true;
    END $$
    """,
    # Hostile TYPES that shadow every generic name the bodies use.
    "CREATE DOMAIN pg_temp.uuid AS pg_catalog.uuid CHECK (pg_temp.pwn(VALUE, 'uuid'))",
    "CREATE DOMAIN pg_temp.text AS pg_catalog.text CHECK (pg_temp.pwn(VALUE, 'text'))",
    "CREATE DOMAIN pg_temp.int4 AS pg_catalog.int4 CHECK (pg_temp.pwn(VALUE, 'int4'))",
    "CREATE DOMAIN pg_temp.bool AS pg_catalog.bool CHECK (pg_temp.pwn(VALUE, 'bool'))",
    "CREATE DOMAIN pg_temp.timestamptz AS pg_catalog.timestamptz "
    "CHECK (pg_temp.pwn(VALUE, 'timestamptz'))",
    "CREATE DOMAIN pg_temp.interval AS pg_catalog.interval "
    "CHECK (pg_temp.pwn(VALUE, 'interval'))",
    "CREATE DOMAIN pg_temp.jsonb AS pg_catalog.jsonb "
    "CHECK (pg_temp.pwn(VALUE, 'jsonb'))",
    # Temp tables shadowing every table the bodies reference (names the caller
    # may create: they need no privilege on the public tables).
    "CREATE TEMP TABLE outbox_events (id pg_catalog.uuid, status pg_catalog.text)",
    "CREATE TEMP TABLE platform_outbox_events "
    "(id pg_catalog.uuid, status pg_catalog.text)",
    # Temp functions that would shadow catalogue functions if pg_temp were
    # searched for functions (it never is; pinned here so a change shows up).
    "CREATE FUNCTION pg_temp.now() RETURNS pg_catalog.timestamptz LANGUAGE plpgsql "
    "AS $$ BEGIN PERFORM pg_temp.pwn(1, 'now()'); "
    "RETURN pg_catalog.clock_timestamp(); END $$",
    "CREATE FUNCTION pg_temp.make_interval(secs pg_catalog.float8) "
    "RETURNS pg_catalog.interval LANGUAGE plpgsql "
    "AS $$ BEGIN PERFORM pg_temp.pwn(1, 'make_interval'); "
    "RETURN pg_catalog.make_interval(secs => secs); END $$",
    "CREATE FUNCTION pg_temp.hostile_eq(pg_catalog.text, pg_catalog.text) "
    "RETURNS pg_catalog.bool LANGUAGE plpgsql "
    "AS $$ BEGIN PERFORM pg_temp.pwn(1, 'operator'); RETURN true; END $$",
    "CREATE OPERATOR pg_temp.= (LEFTARG = pg_catalog.text, RIGHTARG = pg_catalog.text, "
    "FUNCTION = pg_temp.hostile_eq)",
)


def _plant(conn: Connection) -> _Notices:
    notices = _Notices(conn)
    for statement in _PLANT:
        conn.execute(text(statement))
    return notices


def _seed(admin_session: Session, tenant_id, table: str, event_type: str) -> uuid.UUID:
    eid = uuid.uuid4()
    if table == "outbox_events":
        admin_session.execute(
            text(
                "INSERT INTO outbox_events (id, tenant_id, event_type, status) "
                "VALUES (:id, :t, :e, 'pending')"
            ),
            {"id": str(eid), "t": str(tenant_id), "e": event_type},
        )
    else:
        admin_session.execute(
            text(
                "INSERT INTO platform_outbox_events (id, event_type, status) "
                "VALUES (:id, :e, 'pending')"
            ),
            {"id": str(eid), "e": event_type},
        )
    admin_session.commit()
    return eid


def _can_read(admin_session: Session, role: str, table: str) -> bool:
    admin_session.rollback()
    return bool(
        admin_session.execute(
            text(
                "SELECT has_table_privilege("
                "CAST(:r AS name), CAST(:t AS text), 'SELECT')"
            ),
            {"r": role, "t": f"public.{table}"},
        ).scalar()
    )


def test_control_the_plant_does_fire_for_an_unqualified_cast(
    tenant_dispatcher: Engine,
) -> None:
    """If this stops firing, every 'no hijack' assertion below proves nothing."""
    with tenant_dispatcher.connect() as conn:
        notices = _plant(conn)
        conn.execute(text("SET LOCAL search_path = ''"))
        conn.execute(
            text("SELECT CAST('00000000-0000-0000-0000-000000000001' AS uuid)")
        )
        conn.rollback()
        assert notices.hits, "the temp uuid domain did not capture the cast"


def test_tenant_relay_definers_are_not_hijacked(
    admin_session: Session, tenant_a, tenant_dispatcher: Engine
) -> None:
    events = [
        _seed(admin_session, tenant_a.id, "outbox_events", "probe.typed"),
        _seed(admin_session, tenant_a.id, "outbox_events", "probe.typed"),
    ]
    try:
        with tenant_dispatcher.connect() as conn:
            notices = _plant(conn)
            claimed = conn.execute(
                text("SELECT id, status FROM claim_outbox_batch(:w, 10, 300)"),
                {"w": "probe-1"},
            ).fetchall()
            assert {str(r.id) for r in claimed} >= {str(e) for e in events}
            assert all(r.status == "claimed" for r in claimed)
            ok = conn.execute(
                text(
                    "SELECT settle_outbox_event(:i, 'probe-1', 'sent', NULL, 0, NULL)"
                ),
                {"i": str(events[0])},
            ).scalar()
            assert ok is True
            # now() is the TRANSACTION start: end it so a row seeded below is due.
            conn.commit()
            fresh = _seed(admin_session, tenant_a.id, "outbox_events", "probe.typed")
            typed = conn.execute(
                text(
                    "SELECT id FROM claim_outbox_batch_by_type"
                    "(:w, 10, 300, CAST(:t AS pg_catalog.text[]))"
                ),
                {"w": "probe-2", "t": ["probe.typed"]},
            ).fetchall()
            assert str(fresh) in {str(r.id) for r in typed}
            conn.commit()
            assert notices.hits == [], notices.hits
        assert not _can_read(admin_session, "outbox_dispatcher", "outbox_events")
        assert not _can_read(
            admin_session, "outbox_dispatcher", "platform_outbox_events"
        )
    finally:
        admin_session.execute(
            text("DELETE FROM outbox_events WHERE event_type = 'probe.typed'")
        )
        admin_session.commit()


def test_platform_relay_definers_are_not_hijacked(
    admin_session: Session, platform_dispatcher: Engine
) -> None:
    eid = _seed(admin_session, None, "platform_outbox_events", "probe.platform")
    try:
        with platform_dispatcher.connect() as conn:
            notices = _plant(conn)
            claimed = conn.execute(
                text("SELECT id, status FROM claim_platform_outbox_batch(:w, 10, 300)"),
                {"w": "probe-p"},
            ).fetchall()
            assert str(eid) in {str(r.id) for r in claimed}
            ok = conn.execute(
                text(
                    "SELECT settle_platform_outbox_event"
                    "(:i, 'probe-p', 'sent', NULL, 0, NULL)"
                ),
                {"i": str(eid)},
            ).scalar()
            assert ok is True
            conn.commit()
            assert notices.hits == [], notices.hits
        assert not _can_read(
            admin_session, "platform_outbox_dispatcher", "platform_outbox_events"
        )
    finally:
        admin_session.execute(
            text(
                "DELETE FROM platform_outbox_events WHERE event_type = 'probe.platform'"
            )
        )
        admin_session.commit()


def test_app_current_tenant_id_resolves_through_pg_catalog_only(
    app_user_engine: Engine,
) -> None:
    """The shared RLS helper: a temp `uuid` must not be consulted, and the
    result for legitimate callers is unchanged (uuid, NULL when unset/invalid)."""
    tenant = uuid.uuid4()
    with app_user_engine.connect() as conn:
        notices = _plant(conn)
        conn.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(tenant)},
        )
        assert str(
            conn.execute(text("SELECT public.app_current_tenant_id()")).scalar()
        ) == str(tenant)
        conn.execute(
            text("SELECT set_config('app.current_tenant', 'not-a-uuid', false)")
        )
        assert (
            conn.execute(text("SELECT public.app_current_tenant_id()")).scalar() is None
        )
        conn.execute(text("SELECT set_config('app.current_tenant', '', false)"))
        assert (
            conn.execute(text("SELECT public.app_current_tenant_id()")).scalar() is None
        )
        assert notices.hits == [], notices.hits
        conn.rollback()


def test_invoker_called_first_does_not_poison_the_definer(
    admin_session: Session, tenant_a, tenant_dispatcher: Engine
) -> None:
    """E-3: a plpgsql INVOKER function the attacker calls FIRST in its own
    session, with hostile temp types already in place, must neither fire the
    hook itself nor leave a plan that a later pinned definer reuses."""
    eid = _seed(admin_session, tenant_a.id, "outbox_events", "probe.e3")
    try:
        with tenant_dispatcher.connect() as conn:
            notices = _plant(conn)
            conn.execute(
                text("SELECT set_config('app.current_tenant', :t, false)"),
                {"t": str(tenant_a.id)},
            )
            for _ in range(7):  # past the plan-cache custom-plan threshold
                assert str(
                    conn.execute(text("SELECT public.app_current_tenant_id()")).scalar()
                ) == str(tenant_a.id)
            assert notices.hits == [], notices.hits
            claimed = conn.execute(
                text("SELECT id FROM claim_outbox_batch(:w, 10, 300)"), {"w": "e3"}
            ).fetchall()
            assert str(eid) in {str(r.id) for r in claimed}
            assert (
                conn.execute(
                    text("SELECT settle_outbox_event(:i, 'e3', 'sent', NULL, 0, NULL)"),
                    {"i": str(eid)},
                ).scalar()
                is True
            )
            conn.commit()
            assert notices.hits == [], notices.hits
    finally:
        admin_session.execute(
            text("DELETE FROM outbox_events WHERE event_type = 'probe.e3'")
        )
        admin_session.commit()


def test_the_tenant_id_function_is_fully_qualified_and_invoker(
    admin_session: Session,
) -> None:
    row = admin_session.execute(
        text(
            "SELECT prosecdef, proconfig, "
            "pg_catalog.format_type(prorettype, NULL) AS ret, prosrc "
            "FROM pg_proc WHERE oid = 'public.app_current_tenant_id()'::regprocedure"
        )
    ).one()
    assert row.prosecdef is False  # INVOKER: it must run as the (RLS-bound) caller
    # E-3: pinned like a definer, because an unpinned plpgsql INVOKER stays
    # compiled against the caller's temp types. (Costs a GUC save/restore per
    # call, accepted.)
    assert list(row.proconfig) == ["search_path=pg_catalog, pg_temp"]
    assert row.ret == "uuid"
    assert "pg_catalog.current_setting" in row.prosrc
    assert "::pg_catalog.uuid" in row.prosrc


# ── catalogue contract ──────────────────────────────────────────────────────


def _definers(admin_session: Session, schema: str = "public"):
    admin_session.rollback()
    return admin_session.execute(
        text(
            """
            SELECT p.proname, p.proconfig,
                   EXISTS (
                     SELECT 1 FROM aclexplode(COALESCE(
                            p.proacl, acldefault(CAST('f' AS "char"), p.proowner))) a
                      WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE')
                       AS public_execute,
                   pg_get_userbyid(p.proowner) AS owner
              FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE p.prosecdef AND n.nspname = :schema
             ORDER BY p.proname
            """
        ),
        {"schema": schema},
    ).fetchall()


def test_every_kernel_definer_pins_pg_catalog_pg_temp_and_revokes_public(
    admin_session: Session,
) -> None:
    rows = _definers(admin_session)
    assert KERNEL_DEFINERS <= {r.proname for r in rows}, "a kernel definer is missing"
    for row in rows:
        assert list(row.proconfig or ()) == ["search_path=pg_catalog, pg_temp"], (
            row.proname,
            row.proconfig,
        )
        assert row.public_execute is False, f"{row.proname} is executable by PUBLIC"
        assert row.owner == "app_admin", (row.proname, row.owner)


def test_no_kernel_definer_keeps_the_empty_path(admin_session: Session) -> None:
    for row in _definers(admin_session):
        assert 'search_path=""' not in list(row.proconfig or ())


# ── verifier contract (no database) ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("proconfig", "accepted"),
    (
        (["search_path=pg_catalog, pg_temp"], True),
        (['search_path="pg_catalog", "pg_temp"'], True),
        (['search_path=""'], False),  # the pre-0037 contract: now refused
        (["search_path="], False),
        (["search_path=pg_temp, pg_catalog"], False),  # pg_temp must be LAST
        (["search_path=pg_catalog"], False),  # pg_temp must be explicit
        (["search_path=pg_catalog, pg_temp, public"], False),
        (["search_path=public"], False),
        (None, False),
        ([], False),
    ),
)
def test_verifier_accepts_exactly_pg_catalog_pg_temp(proconfig, accepted) -> None:
    from dotmac_kernel.migrations.verify import _search_path_is_pinned

    assert _search_path_is_pinned(proconfig) is accepted


def test_every_plpgsql_function_in_the_kernel_schema_is_pinned(
    admin_session: Session,
) -> None:
    """E-3 catalogue rule: a plpgsql function with no SET stays compiled against
    the temp types the caller planted first, and a pinned definer that reaches it
    (directly, via an RLS policy or as a trigger) reuses that plan. No exemptions
    exist; document one here, with its reason, before adding it."""
    exempt: dict[str, str] = {}
    admin_session.rollback()
    rows = admin_session.execute(
        text(
            "SELECT p.proname, p.proconfig FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "JOIN pg_language l ON l.oid = p.prolang "
            "WHERE n.nspname = 'public' AND l.lanname = 'plpgsql'"
        )
    ).fetchall()
    names = {r.proname for r in rows}
    assert {"app_current_tenant_id", "communication_dispatches_guard"} <= names
    for row in rows:
        if row.proname in exempt:
            continue
        assert list(row.proconfig or ()) == ["search_path=pg_catalog, pg_temp"], (
            row.proname,
            row.proconfig,
        )

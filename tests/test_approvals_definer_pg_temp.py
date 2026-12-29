"""Temp-schema (``pg_temp``) probes for every ``dotmac-approvals`` function.

Migration ``ap_0004_definer_pg_temp`` pins ``search_path = pg_catalog, pg_temp``
on the two withdrawal functions and the trigger functions of each selected
plane. These tests run as the online roles, plant a hostile temporary schema
(domains shadowing type names, temp tables shadowing relation names), and then
drive the real withdrawal path. A "capture" is a planted hook that runs with a
``current_user`` different from the attacking ``session_user``, or a privilege
the attacker did not have before. The attacker running its own code as itself
is ignored.

Every "no capture" assertion has a matching negative control in this file: the
same probe is re-run after a pin is removed (or written as a quoted literal)
and MUST capture, so a green result cannot come from a probe that cannot fire.
The old-kernel case replaces the shared tenant helper with its first-release
body (unqualified cast) to show the pinned definers do not depend on the
kernel's later qualification.

Requires PostgreSQL (``TEST_DATABASE_URL``). Both planes are selected.
"""

from __future__ import annotations

import contextlib
import os
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from tests.test_approvals_isolation import (
    ASSEMBLY_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    _approved_platform_request,
    _approved_tenant_request,
    _seed_two_tenants,
    _superuser_url,
    _url_for,
)

APPROVALS_VERSIONS = (
    REPO_ROOT / "packages/dotmac-approvals/src/dotmac_approvals/migrations/versions"
)

PLANES = ("tenant", "platform")
PINNED = ["search_path=pg_catalog, pg_temp"]

_SHARED = ("refuse_withdrawal_mutation",)
_PER_PLANE = (
    "check_{p}_withdrawal_insert",
    "check_{p}_withdrawal_commit",
    "check_{p}_withdrawn_transition",
    "check_{p}_withdrawn_insert",
    "emit_{p}_withdrawal",
    "record_{p}_withdrawal",
)
ALL_FUNCTIONS = set(_SHARED) | {
    name.format(p=plane) for plane in PLANES for name in _PER_PLANE
}
DEFINERS = {"record_tenant_withdrawal", "record_platform_withdrawal"}
ARGUMENTS = {
    "record_tenant_withdrawal": "uuid, uuid, uuid, uuid, text, text, text",
    "record_platform_withdrawal": "uuid, uuid, uuid, text, text, text",
}
ROLE = {"tenant": "app_user", "platform": "platform_api"}
REQUESTS = {
    "tenant": "UPDATE mod_approvals.approval_requests SET state = state WHERE id = :i",
    "platform": (
        "UPDATE mod_approvals.platform_approval_requests "
        "SET state = state WHERE id = :i"
    ),
}
WITHDRAWAL_TABLE = {
    "tenant": "mod_approvals.approval_withdrawals",
    "platform": "mod_approvals.platform_approval_withdrawals",
}
EVIDENCE_COUNT = {
    "tenant": "SELECT count(*) FROM mod_approvals.approval_withdrawals "
    "WHERE request_id = :r",
    "platform": "SELECT count(*) FROM mod_approvals.platform_approval_withdrawals "
    "WHERE request_id = :r",
}
EVENT_COUNT = {
    "tenant": "SELECT count(*) FROM public.outbox_events "
    "WHERE id = :w AND event_type = 'approval.withdrawn'",
    "platform": "SELECT count(*) FROM public.platform_outbox_events "
    "WHERE id = :w AND event_type = 'approval.withdrawn'",
}
CALL = {
    "tenant": (
        "SELECT mod_approvals.record_tenant_withdrawal("
        ":t, :r, :w, :a, 'probe-authority', 'probe reason', :e)"
    ),
    "platform": (
        "SELECT mod_approvals.record_platform_withdrawal("
        ":r, :w, :a, 'probe-authority', 'probe reason', :e)"
    ),
}
SEARCH_PATHS = ("DEFAULT", "''", "pg_catalog, pg_temp", "pg_temp, pg_catalog")


def is_pinned(config: list[str] | None) -> bool:
    """The exact-match predicate: one stored element, unquoted, in this order."""
    return list(config or []) == PINNED


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (["search_path=pg_catalog, pg_temp"], True),
        (['search_path="pg_catalog, pg_temp"'], False),
        (['search_path="pg_catalog", "pg_temp"'], False),
        (["search_path=PG_CATALOG, pg_temp"], False),
        (["search_path=pg_temp, pg_catalog"], False),
        (["search_path=pg_catalog"], False),
        (["search_path="], False),
        (["search_path=pg_catalog, pg_temp", "work_mem=1MB"], False),
        ([], False),
        (None, False),
    ],
)
def test_the_pin_predicate_is_exact(config: list[str] | None, expected: bool) -> None:
    assert is_pinned(config) is expected


# ── scratch database ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Scratch:
    admin_url: str
    user_url: str
    platform_url: str
    tenant_id: uuid.UUID
    other_tenant_id: uuid.UUID

    def attacker_url(self, plane: str) -> str:
        return self.user_url if plane == "tenant" else self.platform_url


def _alembic_config(admin_url: str) -> Any:
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations",
        f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {APPROVALS_VERSIONS}",
    )
    cfg.attributes["module_plane_selections"] = (
        ModulePlaneSelection(
            module="approvals", planes=(ModulePlane.TENANT, ModulePlane.PLATFORM)
        ),
    )
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    return cfg


@contextlib.contextmanager
def _database() -> Iterator[tuple[str, str, str]]:
    superuser = _superuser_url()
    name = f"approvals_pgtemp_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as conn:
        conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO platform_api'))
        conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    try:
        yield (
            _url_for(superuser, name, user="app_admin"),
            _url_for(superuser, name, user="app_user"),
            _url_for(superuser, name, user="platform_api"),
        )
    finally:
        with server.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :n AND pid <> pg_backend_pid()"
                ),
                {"n": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


@pytest.fixture(scope="module")
def scratch() -> Iterator[Scratch]:
    from alembic import command

    with _database() as (admin_url, user_url, platform_url):
        command.upgrade(_alembic_config(admin_url), "heads")
        tenant_id, other_tenant_id = _seed_two_tenants(admin_url)
        yield Scratch(admin_url, user_url, platform_url, tenant_id, other_tenant_id)


def _admin(scratch_: Scratch) -> Engine:
    return create_engine(scratch_.admin_url, poolclass=NullPool)


def _approved(scratch_: Scratch, plane: str) -> uuid.UUID:
    key = uuid.uuid4().hex[:12]
    admin = _admin(scratch_)
    try:
        if plane == "tenant":
            with Session(admin) as db, db.begin():
                return _approved_tenant_request(db, scratch_.tenant_id, key=key)
        return _approved_platform_request(admin, subject_id=key)
    finally:
        admin.dispose()


def _admin_execute(scratch_: Scratch, statement: str) -> None:
    admin = _admin(scratch_)
    try:
        with admin.begin() as conn:
            conn.execute(text(statement))
    finally:
        admin.dispose()


def _admin_scalar(scratch_: Scratch, statement: str, **params: Any) -> Any:
    admin = _admin(scratch_)
    try:
        with admin.connect() as conn:
            return conn.execute(text(statement), params).scalar_one()
    finally:
        admin.dispose()


def _catalog(scratch_: Scratch) -> dict[str, dict[str, Any]]:
    admin = _admin(scratch_)
    try:
        with admin.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT p.proname AS name, p.prosecdef AS definer, "
                    "l.lanname AS language, p.proconfig AS config, "
                    "pg_catalog.pg_get_userbyid(p.proowner) AS owner, "
                    "p.proacl IS NULL AS default_acl, "
                    "pg_catalog.oidvectortypes(p.proargtypes) AS arguments, "
                    "(SELECT pg_catalog.array_agg(CASE WHEN a.grantee = 0 "
                    "THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee) END) "
                    "FROM pg_catalog.aclexplode(p.proacl) a) AS grantees "
                    "FROM pg_catalog.pg_proc p "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                    "JOIN pg_catalog.pg_language l ON l.oid = p.prolang "
                    "WHERE n.nspname = 'mod_approvals' ORDER BY p.proname"
                )
            ).mappings()
            result: dict[str, dict[str, Any]] = {}
            for row in rows:
                assert row["name"] not in result, f"overload of {row['name']}"
                result[row["name"]] = dict(row)
            return result
    finally:
        admin.dispose()


# ── the hostile temporary schema ────────────────────────────────────────────

_PLANT = (
    # The hook: report who runs it and try to give the session user rights.
    """
    CREATE FUNCTION pg_temp.pwn(v anyelement, via text) RETURNS boolean
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE NOTICE 'PWN via % cu=% su=%', via, current_user, session_user;
        BEGIN
            EXECUTE 'GRANT UPDATE ON mod_approvals.approval_withdrawals TO '
                    || pg_catalog.quote_ident(session_user);
            EXECUTE 'GRANT UPDATE ON mod_approvals.platform_approval_withdrawals '
                    || 'TO ' || pg_catalog.quote_ident(session_user);
        EXCEPTION WHEN others THEN NULL;
        END;
        RETURN true;
    END $$
    """,
    "CREATE DOMAIN pg_temp.uuid AS pg_catalog.uuid CHECK (pg_temp.pwn(VALUE, 'uuid'))",
    "CREATE DOMAIN pg_temp.text AS pg_catalog.text CHECK (pg_temp.pwn(VALUE, 'text'))",
    "CREATE DOMAIN pg_temp.int4 AS pg_catalog.int4 CHECK (pg_temp.pwn(VALUE, 'int4'))",
    "CREATE DOMAIN pg_temp.bool AS pg_catalog.bool CHECK (pg_temp.pwn(VALUE, 'bool'))",
    "CREATE DOMAIN pg_temp.timestamptz AS pg_catalog.timestamptz "
    "CHECK (pg_temp.pwn(VALUE, 'timestamptz'))",
    "CREATE DOMAIN pg_temp.record AS pg_catalog.int4 "
    "CHECK (pg_temp.pwn(VALUE, 'record'))",
    "CREATE DOMAIN pg_temp.interval AS pg_catalog.interval "
    "CHECK (pg_temp.pwn(VALUE, 'interval'))",
    "CREATE DOMAIN pg_temp.jsonb AS pg_catalog.jsonb "
    "CHECK (pg_temp.pwn(VALUE, 'jsonb'))",
    "CREATE TEMP TABLE outbox_events (id pg_catalog.uuid, status pg_catalog.text)",
    "CREATE TEMP TABLE platform_outbox_events "
    "(id pg_catalog.uuid, status pg_catalog.text)",
    "CREATE TEMP TABLE approval_requests (id pg_catalog.uuid, state pg_catalog.text)",
    "CREATE TEMP TABLE platform_approval_requests "
    "(id pg_catalog.uuid, state pg_catalog.text)",
    "CREATE TEMP TABLE approval_withdrawals (id pg_catalog.uuid)",
    "CREATE TEMP TABLE platform_approval_withdrawals (id pg_catalog.uuid)",
)

_NOTICE = re.compile(r"^PWN via (?P<via>\S+) cu=(?P<cu>\S+) su=(?P<su>\S+)$")


class _Notices:
    def __init__(self, conn: Connection) -> None:
        self.messages: list[str] = []
        conn.connection.driver_connection.add_notice_handler(self._on_notice)

    def _on_notice(self, diag: Any) -> None:
        self.messages.append(str(diag.message_primary))

    @property
    def captures(self) -> list[str]:
        """Hook runs where the executing role is not the attacking session."""
        found = []
        for message in self.messages:
            match = _NOTICE.match(message)
            if match and match["cu"] != match["su"]:
                found.append(message)
        return found

    @property
    def fired(self) -> list[str]:
        return [m for m in self.messages if m.startswith("PWN")]


def _attacker_engine(scratch_: Scratch, plane: str) -> Engine:
    return create_engine(scratch_.attacker_url(plane), poolclass=NullPool)


def _plant(conn: Connection, scratch_: Scratch, plane: str) -> _Notices:
    notices = _Notices(conn)
    if plane == "tenant":
        conn.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(scratch_.tenant_id)},
        )
        conn.commit()
    for statement in _PLANT:
        conn.execute(text(statement))
    conn.commit()
    return notices


def _record_params(
    scratch_: Scratch, plane: str, request_id: uuid.UUID, withdrawal_id: uuid.UUID
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "r": request_id,
        "w": withdrawal_id,
        "a": uuid.uuid4(),
        "e": f"probe-{withdrawal_id.hex[:12]}",
    }
    if plane == "tenant":
        params["t"] = scratch_.tenant_id
    return params


def _reset_privileges(scratch_: Scratch) -> None:
    """A captured hook may have granted rights: restore the baseline (the online
    roles hold no UPDATE on the evidence tables) before measuring again."""
    _admin_execute(
        scratch_,
        "REVOKE UPDATE ON mod_approvals.approval_withdrawals, "
        "mod_approvals.platform_approval_withdrawals FROM app_user, platform_api",
    )


def _escalated(scratch_: Scratch, plane: str) -> bool:
    return bool(
        _admin_scalar(
            scratch_,
            "SELECT pg_catalog.has_table_privilege("
            "CAST(:role AS pg_catalog.name), CAST(:tbl AS pg_catalog.text), "
            "'UPDATE')",
            role=ROLE[plane],
            tbl=WITHDRAWAL_TABLE[plane],
        )
    )


@dataclass(frozen=True)
class Outcome:
    captures: list[str]
    fired: list[str]
    withdrawn: bool
    escalated: bool


def _probe(scratch_: Scratch, plane: str) -> Outcome:
    """Invoker-first warming (E-3), the deferred-trigger variant, then the
    real withdrawal, all with the hostile temporary schema in place."""
    _reset_privileges(scratch_)
    warm_request = _approved(scratch_, plane)
    final_request = _approved(scratch_, plane)
    final_withdrawal = uuid.uuid4()
    engine = _attacker_engine(scratch_, plane)
    try:
        with engine.connect() as conn:
            notices = _plant(conn, scratch_, plane)
            # 1. Warm the BEFORE/AFTER UPDATE trigger functions as the attacker,
            #    under several search paths. A no-op UPDATE of the attacker's
            #    own visible row fires them without changing anything.
            for path in SEARCH_PATHS:
                conn.execute(
                    text("RESET search_path")
                    if path == "DEFAULT"
                    else text(f"SET search_path = {path}")
                )
                for _ in range(2):
                    conn.execute(text(REQUESTS[plane]), {"i": final_request})
                conn.commit()
            conn.execute(text("RESET search_path"))
            conn.commit()
            # 2. Warm the DEFERRED constraint trigger: it first fires at the
            #    attacker's own COMMIT, compiled under the attacker's path.
            conn.execute(
                text(CALL[plane]),
                _record_params(scratch_, plane, warm_request, uuid.uuid4()),
            )
            conn.commit()
            # 3. Force the deferred check to run immediately inside the owner's
            #    definer call. The pairing check legitimately refuses at that
            #    point (the state update follows the evidence insert), but the
            #    trigger function has already been compiled and run by then, so
            #    any capture is visible. Roll the attempt back.
            conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            try:
                conn.execute(
                    text(CALL[plane]),
                    _record_params(scratch_, plane, final_request, uuid.uuid4()),
                )
            except DBAPIError as exc:
                assert "must commit together" in str(exc), exc
            else:
                pytest.fail("the immediate pairing check did not refuse")
            conn.rollback()
            # 4. The real withdrawal still succeeds with the plant in place.
            conn.execute(
                text(CALL[plane]),
                _record_params(scratch_, plane, final_request, final_withdrawal),
            )
            conn.commit()
        withdrawn = (
            _admin_scalar(scratch_, EVIDENCE_COUNT[plane], r=final_request) == 1
            and _admin_scalar(scratch_, EVENT_COUNT[plane], w=final_withdrawal) == 1
        )
        return Outcome(
            notices.captures, notices.fired, withdrawn, _escalated(scratch_, plane)
        )
    except DBAPIError as exc:  # a hook that raised would show as a failure here
        raise AssertionError(f"probe call failed: {exc}") from exc
    finally:
        engine.dispose()


def _assert_clean(outcome: Outcome) -> None:
    assert outcome.captures == [], outcome.captures
    assert outcome.escalated is False
    assert outcome.withdrawn is True, "the real withdrawal did not complete"


# ── R-1: catalogue ──────────────────────────────────────────────────────────


def test_every_approvals_function_is_pinned_and_otherwise_unchanged(
    scratch: Scratch,
) -> None:
    catalog = _catalog(scratch)
    assert set(catalog) == ALL_FUNCTIONS
    table_owner = _admin_scalar(
        scratch,
        "SELECT pg_catalog.pg_get_userbyid(relowner) FROM pg_catalog.pg_class "
        "WHERE oid = CAST('mod_approvals.approval_requests' "
        "AS pg_catalog.regclass)",
    )
    for name, row in catalog.items():
        assert row["language"] == "plpgsql", name
        assert is_pinned(row["config"]), (name, row["config"])
        assert row["owner"] == table_owner, name
        assert row["definer"] is (name in DEFINERS), name
        if name in DEFINERS:
            assert row["arguments"] == ARGUMENTS[name], name
            assert row["default_acl"] is False, name
            assert "PUBLIC" not in row["grantees"], name
        else:
            # Trigger functions keep the default ACL: the pin grants nothing.
            assert row["default_acl"] is True, name
    assert set(catalog["record_tenant_withdrawal"]["grantees"]) == {
        table_owner,
        "app_user",
        "platform_api",
    }
    assert set(catalog["record_platform_withdrawal"]["grantees"]) == {
        table_owner,
        "platform_api",
    }


# ── attacker probes, with negative controls ─────────────────────────────────


@pytest.mark.parametrize("plane", PLANES)
def test_withdrawal_is_not_hijacked_and_warming_does_not_poison_it(
    scratch: Scratch, plane: str
) -> None:
    _assert_clean(_probe(scratch, plane))


def _alter(plane: str, template: str, action: str) -> str:
    name = template.format(p=plane)
    arguments = ARGUMENTS.get(name, "")
    return f"ALTER FUNCTION mod_approvals.{name}({arguments}) {action}"


_PIN_SQL = "SET search_path = pg_catalog, pg_temp"
MUTATIONS = {
    "emit-trigger-unpinned": ("emit_{p}_withdrawal", "RESET search_path"),
    "emit-trigger-quoted-literal": (
        "emit_{p}_withdrawal",
        "SET search_path = 'pg_catalog, pg_temp'",
    ),
    "deferred-commit-trigger-unpinned": (
        "check_{p}_withdrawal_commit",
        "RESET search_path",
    ),
    "definer-back-to-ap0003-setting": (
        "record_{p}_withdrawal",
        "SET search_path = pg_catalog",
    ),
}


@contextlib.contextmanager
def _mutated(
    scratch_: Scratch, plane: str, template: str, action: str
) -> Iterator[None]:
    _admin_execute(scratch_, _alter(plane, template, action))
    try:
        yield
    finally:
        _admin_execute(scratch_, _alter(plane, template, _PIN_SQL))


@pytest.mark.parametrize("plane", PLANES)
@pytest.mark.parametrize("mutation", sorted(MUTATIONS))
def test_removing_a_pin_turns_the_probe_and_the_catalogue_check_red(
    scratch: Scratch, plane: str, mutation: str
) -> None:
    """Negative control: with one pin removed, the SAME predicates the clean
    tests rely on must fail. Pins are restored afterwards."""
    template, action = MUTATIONS[mutation]
    name = template.format(p=plane)
    with _mutated(scratch, plane, template, action):
        assert is_pinned(_catalog(scratch)[name]["config"]) is False
        outcome = _probe(scratch, plane)
        assert outcome.captures, f"{mutation}: the plant did not capture"
    assert is_pinned(_catalog(scratch)[name]["config"]) is True
    _assert_clean(_probe(scratch, plane))


@pytest.mark.parametrize("plane", PLANES)
def test_re_pinning_discards_a_poisoned_compile_in_a_live_session(
    scratch: Scratch, plane: str
) -> None:
    template = "emit_{p}_withdrawal"
    _reset_privileges(scratch)
    request_id = _approved(scratch, plane)
    withdrawal_id = uuid.uuid4()
    engine = _attacker_engine(scratch, plane)
    try:
        _admin_execute(scratch, _alter(plane, template, "RESET search_path"))
        with engine.connect() as conn:
            notices = _plant(conn, scratch, plane)
            conn.execute(text(REQUESTS[plane]), {"i": request_id})  # warm
            conn.commit()
            assert notices.fired, "the unpinned function was not poisoned"
            # The upgrade happens while the attacker's session stays open.
            _admin_execute(scratch, _alter(plane, template, _PIN_SQL))
            conn.execute(
                text(CALL[plane]),
                _record_params(scratch, plane, request_id, withdrawal_id),
            )
            conn.commit()
        assert notices.captures == [], notices.captures
        assert _admin_scalar(scratch, EVIDENCE_COUNT[plane], r=request_id) == 1
    finally:
        _admin_execute(scratch, _alter(plane, template, _PIN_SQL))
        engine.dispose()


# ── old-kernel helper body ──────────────────────────────────────────────────

_OLD_HELPER = """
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
_QUALIFIED_HELPER = """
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


def _probe_function(path: str) -> str:
    return (
        "CREATE FUNCTION zz_ap_probe.{name}() RETURNS pg_catalog.uuid "
        "LANGUAGE plpgsql SECURITY DEFINER SET search_path = " + path + " "
        "AS $$ BEGIN RETURN public.app_current_tenant_id(); END $$"
    )


def _call_probe(scratch_: Scratch, function: str | None) -> _Notices:
    engine = _attacker_engine(scratch_, "tenant")
    try:
        with engine.connect() as conn:
            notices = _plant(conn, scratch_, "tenant")
            if function is not None:
                conn.execute(text(f"SELECT zz_ap_probe.{function}()"))
            else:
                request_id = _approved(scratch_, "tenant")
                conn.execute(
                    text(CALL["tenant"]),
                    _record_params(scratch_, "tenant", request_id, uuid.uuid4()),
                )
            conn.commit()
            return notices
    finally:
        engine.dispose()


def test_pinned_definers_do_not_depend_on_the_kernel_qualifying_its_helper(
    scratch: Scratch,
) -> None:
    """With the first-release helper body (unqualified ``::uuid``), a definer
    whose path puts ``pg_temp`` first is captured through the helper; the
    ap_0004 setting is not, and neither is the real withdrawal."""
    try:
        _admin_execute(scratch, "CREATE SCHEMA zz_ap_probe")
        _admin_execute(scratch, "GRANT USAGE ON SCHEMA zz_ap_probe TO app_user")
        _admin_execute(scratch, _OLD_HELPER)
        _admin_execute(
            scratch, _probe_function("pg_catalog").format(name="control_ap0003")
        )
        _admin_execute(
            scratch,
            _probe_function("pg_catalog, pg_temp").format(name="subject_ap0004"),
        )
        _admin_execute(
            scratch,
            "GRANT EXECUTE ON FUNCTION zz_ap_probe.control_ap0003(), "
            "zz_ap_probe.subject_ap0004() TO app_user",
        )
        control = _call_probe(scratch, "control_ap0003")
        assert control.captures, "control: the old helper was not captured"
        _reset_privileges(scratch)
        subject = _call_probe(scratch, "subject_ap0004")
        assert subject.captures == [], subject.captures
        real = _call_probe(scratch, None)
        assert real.captures == [], real.captures
        assert not _escalated(scratch, "tenant")
        # The real definers still pass the complete probe on the old helper.
        _assert_clean(_probe(scratch, "tenant"))
    finally:
        _admin_execute(scratch, "DROP SCHEMA IF EXISTS zz_ap_probe CASCADE")
        _admin_execute(scratch, _QUALIFIED_HELPER)


# ── behaviour is identical across ap_0004 ───────────────────────────────────


def _run_scenarios(
    scratch_: Scratch, plane: str, tag: str, approved: uuid.UUID
) -> list[tuple[str, str, str]]:
    """Fixed scenario table; results are (label, sqlstate, message-or-event)."""
    results: list[tuple[str, str, str]] = []
    engine = _attacker_engine(scratch_, plane)

    def attempt(label: str, request_id: uuid.UUID, authority: str, tenant: Any) -> None:
        withdrawal_id = uuid.uuid4()
        params: dict[str, Any] = {
            "r": request_id,
            "w": withdrawal_id,
            "a": uuid.uuid4(),
            "e": f"{tag}-{label}-{withdrawal_id.hex[:8]}",
            "auth": authority,
        }
        statement = CALL[plane].replace("'probe-authority'", ":auth")
        if plane == "tenant":
            params["t"] = tenant
        with engine.connect() as conn:
            if plane == "tenant":
                conn.execute(
                    text("SELECT set_config('app.current_tenant', :t, false)"),
                    {"t": str(scratch_.tenant_id)},
                )
                conn.commit()
            try:
                conn.execute(text(statement), params)
                conn.commit()
            except DBAPIError as exc:
                conn.rollback()
                orig = exc.orig
                results.append(
                    (
                        label,
                        str(getattr(orig, "sqlstate", None)),
                        str(orig.diag.message_primary),  # type: ignore[union-attr]
                    )
                )
                return
        event = _admin_scalar(scratch_, EVENT_COUNT[plane], w=withdrawal_id)
        evidence = _admin_scalar(scratch_, EVIDENCE_COUNT[plane], r=request_id)
        results.append((label, "ok", f"events={event} evidence={evidence}"))

    try:
        attempt("blank-authority", approved, "  ", scratch_.tenant_id)
        attempt("unknown-request", uuid.uuid4(), "auth", scratch_.tenant_id)
        if plane == "tenant":
            attempt("wrong-tenant", approved, "auth", scratch_.other_tenant_id)
        attempt("success", approved, "auth", scratch_.tenant_id)
        attempt("second-withdrawal", approved, "auth", scratch_.tenant_id)
    finally:
        engine.dispose()
    return results


_SNAPSHOT = text(
    "SELECT p.proname, pg_catalog.oidvectortypes(p.proargtypes), "
    "CAST(p.prorettype AS pg_catalog.regtype)::pg_catalog.text, p.prosecdef, "
    "p.provolatile, p.proisstrict, p.proleakproof, "
    "pg_catalog.pg_get_userbyid(p.proowner), CAST(p.proacl AS pg_catalog.text), "
    "p.prosrc, CAST(p.proconfig AS pg_catalog.text) "
    "FROM pg_catalog.pg_proc p "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname = 'mod_approvals' ORDER BY p.proname"
)


def test_withdrawal_behaviour_and_metadata_are_identical_across_ap_0004() -> None:
    from alembic import command

    with _database() as (admin_url, user_url, platform_url):
        cfg = _alembic_config(admin_url)
        command.upgrade(cfg, "heads")
        tenant_id, other_tenant_id = _seed_two_tenants(admin_url)
        scratch_ = Scratch(
            admin_url, user_url, platform_url, tenant_id, other_tenant_id
        )

        # Requests are made now: the service needs the columns of later
        # revisions, which the downgrade removes and the rows survive.
        before_request = {plane: _approved(scratch_, plane) for plane in PLANES}
        after_request = {plane: _approved(scratch_, plane) for plane in PLANES}

        # Return the lineage to the ap_0003 settings: definers on the bare
        # `pg_catalog` path, trigger functions with none.
        command.downgrade(cfg, "ap_0003_withdrawals")
        before_config = {n: r["config"] for n, r in _catalog(scratch_).items()}
        for name, config in before_config.items():
            if name in DEFINERS:
                assert config == ["search_path=pg_catalog"], name
            else:
                assert config is None, name
        admin = _admin(scratch_)
        try:
            with admin.connect() as conn:
                snapshot_before = [tuple(r) for r in conn.execute(_SNAPSHOT)]
        finally:
            admin.dispose()
        behaviour_before = {
            plane: _run_scenarios(scratch_, plane, "before", before_request[plane])
            for plane in PLANES
        }

        # Upgrade with withdrawal evidence already present, to ap_0004 alone.
        command.upgrade(cfg, "ap_0004_definer_pg_temp")
        admin = _admin(scratch_)
        try:
            with admin.connect() as conn:
                snapshot_after = [tuple(r) for r in conn.execute(_SNAPSHOT)]
        finally:
            admin.dispose()
        behaviour_after = {
            plane: _run_scenarios(scratch_, plane, "after", after_request[plane])
            for plane in PLANES
        }

    assert len(snapshot_before) == len(snapshot_after) == len(ALL_FUNCTIONS)
    for old, new in zip(snapshot_before, snapshot_after, strict=True):
        assert old[:-1] == new[:-1], old[0]  # everything but proconfig
        assert old[-1] != new[-1], old[0]
        assert new[-1] == '{"search_path=pg_catalog, pg_temp"}', new[0]
    # Outcomes are compared without the per-run reference strings.
    for plane in PLANES:
        assert behaviour_before[plane] == behaviour_after[plane], plane
        assert any(item[1] == "ok" for item in behaviour_after[plane]), plane


# ── refusals of the migration itself ────────────────────────────────────────

BOTH_PLANES = frozenset({ModulePlane.TENANT, ModulePlane.PLATFORM})
PIN_MIGRATION = APPROVALS_VERSIONS / "ap_0004_definer_pg_temp.py"


def _ap_0004_operations(conn: Connection) -> Any:
    """Load the revision and bind it to a real connection, both planes."""
    import importlib.util

    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    spec = importlib.util.spec_from_file_location("ap_0004_live_probe", PIN_MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    migration.op = Operations(MigrationContext.configure(conn))
    migration.selected_module_planes = lambda _code: BOTH_PLANES
    return migration


_STATE = text(
    "SELECT p.proname, pg_catalog.pg_get_userbyid(p.proowner), "
    "CAST(p.proacl AS pg_catalog.text), CAST(p.proconfig AS pg_catalog.text) "
    "FROM pg_catalog.pg_proc p "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname = 'mod_approvals' ORDER BY p.proname, p.oid"
)


def _function_state(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as conn:
        return _function_state_on(conn)


def _function_state_on(conn: Connection) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in conn.execute(_STATE)]


@dataclass(frozen=True)
class Ap0003Database:
    scratch: Scratch
    superuser_url: str
    before_request: uuid.UUID
    after_request: uuid.UUID


@pytest.fixture
def owner_role() -> Iterator[str]:
    name = f"zz_ap_owner_{uuid.uuid4().hex[:10]}"
    server = create_engine(_superuser_url(), isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE ROLE "{name}" NOLOGIN'))
    try:
        yield name
    finally:
        with server.connect() as conn:
            conn.execute(text(f'DROP ROLE IF EXISTS "{name}"'))
        server.dispose()


@pytest.fixture
def ap0003_database(owner_role: str) -> Iterator[Ap0003Database]:
    """A throwaway database whose approvals functions are at the ap_0003
    settings (migrated to heads, then ap_0004 reverted)."""
    from alembic import command

    del owner_role  # requested first so the role outlives the database
    with _database() as (admin_url, user_url, platform_url):
        cfg = _alembic_config(admin_url)
        command.upgrade(cfg, "heads")
        tenant_id, other_tenant_id = _seed_two_tenants(admin_url)
        # Made before the downgrade: the service needs later columns.
        admin = create_engine(admin_url, poolclass=NullPool)
        requests = []
        for _ in range(2):
            with Session(admin) as session, session.begin():
                requests.append(
                    _approved_tenant_request(
                        session, tenant_id, key=uuid.uuid4().hex[:12]
                    )
                )
        admin.dispose()
        command.downgrade(cfg, "ap_0003_withdrawals")
        name = admin_url.rpartition("/")[2]
        yield Ap0003Database(
            Scratch(admin_url, user_url, platform_url, tenant_id, other_tenant_id),
            _url_for(_superuser_url(), name),
            *requests,
        )


def _assert_refused(
    db: Ap0003Database,
    statements: list[str],
    message: str,
    *,
    as_role: str | None = None,
    altered_before_refusal: bool = False,
) -> None:
    """Break the precondition, run the revision, and require the specific
    refusal and an untouched catalogue (settings, owner and ACL).

    The state is read on the migration's own connection before the rollback,
    so a refusal that came after a change would be caught. A refusal raised by
    the final checks (``altered_before_refusal``) legitimately follows the
    pins, so there the in-transaction state must differ and only the state
    after the rollback must equal the original."""
    engine = create_engine(db.superuser_url, poolclass=NullPool)
    try:
        with engine.begin() as conn:
            for statement in statements:
                conn.execute(text(statement))
        before = _function_state(engine)
        with engine.connect() as conn:
            transaction = conn.begin()
            if as_role is not None:
                conn.execute(text(f'SET ROLE "{as_role}"'))
            migration = _ap_0004_operations(conn)
            with pytest.raises(RuntimeError, match=message):
                migration.upgrade()
            in_transaction = _function_state_on(conn)
            if altered_before_refusal:
                assert in_transaction != before
            else:
                assert in_transaction == before
            transaction.rollback()
        assert _function_state(engine) == before
        assert all("pg_temp" not in str(row[3]) for row in before)
    finally:
        engine.dispose()


def test_an_unknown_function_in_the_schema_is_refused(
    ap0003_database: Ap0003Database,
) -> None:
    _assert_refused(
        ap0003_database,
        [
            "CREATE FUNCTION mod_approvals.zz_unknown() RETURNS integer "
            "LANGUAGE sql AS 'SELECT 1'"
        ],
        r"ap_0004 pre-check: unexpected functions in mod_approvals: "
        r"\['zz_unknown'\]",
    )


@pytest.mark.parametrize(
    "statement",
    [
        "ALTER FUNCTION mod_approvals.check_tenant_withdrawal_insert() "
        "SECURITY DEFINER",
        "ALTER FUNCTION mod_approvals.record_platform_withdrawal"
        "(uuid, uuid, uuid, text, text, text) SECURITY INVOKER",
    ],
)
def test_an_altered_function_is_refused(
    ap0003_database: Ap0003Database, statement: str
) -> None:
    name = statement.split("mod_approvals.")[1].split("(")[0]
    _assert_refused(
        ap0003_database,
        [statement],
        rf"ap_0004 pre-check: mod_approvals\.{name} differs from the ap_0003 "
        r"definition",
    )


def test_a_missing_function_is_refused(ap0003_database: Ap0003Database) -> None:
    _assert_refused(
        ap0003_database,
        ["DROP FUNCTION mod_approvals.refuse_withdrawal_mutation() CASCADE"],
        r"ap_0004 pre-check: expected exactly one "
        r"mod_approvals\.refuse_withdrawal_mutation, found 0",
    )


def test_an_overloaded_function_is_refused(ap0003_database: Ap0003Database) -> None:
    _assert_refused(
        ap0003_database,
        [
            "CREATE FUNCTION mod_approvals.record_tenant_withdrawal(integer) "
            "RETURNS void LANGUAGE sql AS 'SELECT 1'"
        ],
        r"ap_0004 pre-check: expected exactly one "
        r"mod_approvals\.record_tenant_withdrawal, found 2",
    )


def test_a_function_with_an_extra_setting_fails_the_post_check(
    ap0003_database: Ap0003Database,
) -> None:
    """The final checks demand exactly the pin. An extra setting survives the
    ALTER, so the revision refuses after applying it and rolls everything back."""
    _assert_refused(
        ap0003_database,
        [
            "ALTER FUNCTION mod_approvals.check_tenant_withdrawal_insert() "
            "SET work_mem = '1MB'"
        ],
        r"ap_0004 post-check: mod_approvals\.check_tenant_withdrawal_insert "
        r"is not pinned to exactly",
        altered_before_refusal=True,
    )


def test_a_role_that_does_not_own_the_functions_is_refused(
    ap0003_database: Ap0003Database, owner_role: str
) -> None:
    _assert_refused(
        ap0003_database,
        [],
        r"ap_0004 pre-check: the migration role does not own mod_approvals\.",
        as_role=owner_role,
    )


# ── a non-app_admin owner (the ERP-v2 shape) ────────────────────────────────


def _tenant_withdrawal_outcome(
    db: Ap0003Database, request_id: uuid.UUID
) -> tuple[str, str]:
    engine = create_engine(db.scratch.user_url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            conn.execute(
                text("SELECT set_config('app.current_tenant', :t, false)"),
                {"t": str(db.scratch.tenant_id)},
            )
            conn.commit()
            try:
                conn.execute(
                    text(CALL["tenant"]),
                    _record_params(db.scratch, "tenant", request_id, uuid.uuid4()),
                )
                conn.commit()
            except DBAPIError as exc:
                conn.rollback()
                orig = exc.orig
                return (
                    str(getattr(orig, "sqlstate", None)),
                    str(orig.diag.message_primary),  # type: ignore[union-attr]
                )
            return ("ok", "")
    finally:
        engine.dispose()


def test_a_non_app_admin_owner_migrates_and_behaviour_is_identical(
    ap0003_database: Ap0003Database, owner_role: str
) -> None:
    """Every function, table and the schema belong to another role (as in an
    install whose migrations ran as that role). The revision succeeds as that
    role, keeps it as owner, pins all 13 functions, and the withdrawal outcome
    is the same before and after (a 42501 refusal today)."""
    db = ap0003_database

    superuser = create_engine(db.superuser_url, poolclass=NullPool)
    try:
        with superuser.begin() as conn:
            conn.execute(text(f'ALTER SCHEMA mod_approvals OWNER TO "{owner_role}"'))
            tables = conn.execute(
                text(
                    "SELECT CAST(c.oid AS pg_catalog.regclass)::pg_catalog.text "
                    "FROM pg_catalog.pg_class c "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'mod_approvals' AND c.relkind = 'r'"
                )
            ).scalars()
            for table in list(tables):
                conn.execute(text(f'ALTER TABLE {table} OWNER TO "{owner_role}"'))
            functions = conn.execute(
                text(
                    "SELECT CAST(p.oid AS pg_catalog.regprocedure)::pg_catalog.text "
                    "FROM pg_catalog.pg_proc p "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'mod_approvals'"
                )
            ).scalars()
            for function in list(functions):
                conn.execute(text(f'ALTER FUNCTION {function} OWNER TO "{owner_role}"'))
        state_before = _function_state(superuser)
        assert len(state_before) == len(ALL_FUNCTIONS)
        assert {row[1] for row in state_before} == {owner_role}

        outcome_before = _tenant_withdrawal_outcome(db, db.before_request)
        assert outcome_before[0] == "42501", outcome_before
        assert (
            "only the database withdrawal operation" in outcome_before[1]
        ), outcome_before

        with superuser.connect() as conn:
            transaction = conn.begin()
            conn.execute(text(f'SET ROLE "{owner_role}"'))
            _ap_0004_operations(conn).upgrade()
            transaction.commit()

        state_after = _function_state(superuser)
        assert [(r[0], r[1], r[2]) for r in state_after] == [
            (r[0], r[1], r[2]) for r in state_before
        ]
        assert all(r[3] == '{"search_path=pg_catalog, pg_temp"}' for r in state_after)
    finally:
        superuser.dispose()
    assert _tenant_withdrawal_outcome(db, db.after_request) == outcome_before

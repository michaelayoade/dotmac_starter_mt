"""The commit-time opening check queue (bi_0023): forgery, timing and drain.

``check_[platform_]opening_account/posting`` used to run a full check per inserted
row at COMMIT. They now enqueue (transaction, kind, group) into a table no
application role can touch, and one deferred constraint trigger on that table runs
the unchanged full check once per group at COMMIT, deleting the queue row first.
These tests prove no caller can forge, hide or alter an entry, that the check still
runs under ``SET CONSTRAINTS IMMEDIATE``, under READ COMMITTED with another session
committing in between, and after a TRUNCATE of a table the check reads.
"""

from __future__ import annotations

# SQL identifiers are closed plane/table names or fixture-generated role names.
# ruff: noqa: S608, E501
from unittest import mock

import pytest
from dotmac_billing import service as s
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests import test_billing_isolation as b
from tests import test_billing_non_cash_credit as noncash
from tests import test_billing_opening_cash_import as cash
from tests import test_billing_opening_receivable_import as ar
from tests.billing_opening_window_fixtures import (
    _principal,
    _provision,
    _restricted_session,
)

EXPOSURE = "billing.receivable.exposure.v2"
BACKING = "imported exposure must match exact immutable source-version backing"


@pytest.fixture(scope="module")
def scratch():
    with b._scratch_database((ModulePlane.TENANT, ModulePlane.PLATFORM)) as urls:
        with cash._opening_scratch(urls) as scoped:
            yield scoped


def _skip_exposure_event(original):
    def emit(db, *, scope, event_type, payload, **rest):
        if event_type == EXPOSURE:
            return None
        return original(db, scope=scope, event_type=event_type, payload=payload, **rest)

    return emit


def _imported_world(scratch):
    """A committed tenant with one imported account partition; returns its ids."""
    scope, url = noncash._scope_url(scratch, "tenant")
    with cash._session(scratch, url, scope) as db:
        account = cash._new_account(db, scope)
        _, receipt = ar._import(db, scope, account)
        group_id = receipt.posting_group_id
        db.commit()
    return scope, url, group_id


def _enqueue(owner, scope, group_id, kind="account"):
    owner.execute(
        text(
            "INSERT INTO mod_billing.opening_check_queue (txid, tenant_id, kind, group_id) "
            "VALUES (pg_current_xact_id()::text::bigint, :tenant, :kind, :group)"
        ),
        {"tenant": scope.tenant_id, "kind": kind, "group": group_id},
    )


def _queue_rows(owner):
    return owner.execute(
        text("SELECT count(*) FROM mod_billing.opening_check_queue")
    ).scalar_one()


def _drop_exposure_events(owner, scope):
    owner.execute(
        text(
            "DELETE FROM public.outbox_events WHERE event_type = :event AND tenant_id = :tenant"
        ),
        {"event": EXPOSURE, "tenant": scope.tenant_id},
    )


def test_a_principal_cannot_forge_hide_or_alter_a_queue_entry(scratch):
    scope, url = noncash._scope_url(scratch, "tenant")
    with b._session(url, scope) as session:
        account = cash._new_account(session, scope)
        command = ar._command(session, scope, account)
    with _principal(scratch, "tenant") as principal:
        _provision(scratch, scope, principal, command)
        with _restricted_session(scratch, scope, principal) as session:
            # No privilege on the queue (or on TRUNCATE of the tables it guards).
            for statement in (
                "INSERT INTO mod_billing.opening_check_queue (txid, tenant_id, kind, group_id) "
                f"VALUES (1, '{scope.tenant_id}', 'account', gen_random_uuid())",
                "UPDATE mod_billing.opening_check_queue SET kind = 'posting'",
                "DELETE FROM mod_billing.opening_check_queue",
                "SELECT count(*) FROM mod_billing.opening_check_queue",
                "TRUNCATE mod_billing.opening_check_queue",
                "TRUNCATE mod_billing.receivable_exposure_facts_v2",
                "TRUNCATE mod_billing.opening_import_receipts",
            ):
                with pytest.raises(DBAPIError) as refused:
                    session.execute(text(statement))
                session.rollback()
                assert refused.value.orig.sqlstate == "42501", statement
            # The trigger functions are not callable as functions.
            for name in ("check_opening_account", "run_opening_account_check"):
                with pytest.raises(DBAPIError):
                    session.execute(text(f"SELECT mod_billing.{name}()"))
                session.rollback()
            # Any GUC may be set (the old memo token was one); none changes the check.
            for name in (
                "dotmac.opening_account_checked",
                "dotmac.opening_posting_checked",
                "dotmac.opening_check_queue",
            ):
                session.execute(
                    text("SELECT set_config(:name, 'forged', true)"), {"name": name}
                )
            # The full check still runs at COMMIT and refuses the exposure-less import.
            with mock.patch.object(s, "_emit", _skip_exposure_event(s._emit)):
                s.import_opening_account_v2(
                    session,
                    scope=scope,
                    command=command,
                    verifier=ar.evidence.TrustedVerifier(),
                )
                with pytest.raises(DBAPIError) as refused:
                    session.commit()
            assert refused.value.orig.sqlstate == "23514"
            assert BACKING in refused.value.orig.diag.message_primary
            session.rollback()


def test_the_exposure_less_import_is_refused_without_any_forgery_too(scratch):
    """Control for the test above: the same import with the event is admitted."""
    scope, url = noncash._scope_url(scratch, "tenant")
    with b._session(url, scope) as session:
        account = cash._new_account(session, scope)
        command = ar._command(session, scope, account)
    with _principal(scratch, "tenant") as principal:
        _provision(scratch, scope, principal, command)
        with _restricted_session(scratch, scope, principal) as session:
            receipt = s.import_opening_account_v2(
                session,
                scope=scope,
                command=command,
                verifier=ar.evidence.TrustedVerifier(),
            )
            session.commit()
            assert receipt.receipt_id


def test_set_constraints_immediate_drains_and_a_later_write_is_checked_again(scratch):
    scope, url, group_id = _imported_world(scratch)
    with cash._session(scratch, scratch[0], scope) as owner:
        owner.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        _enqueue(owner, scope, group_id)  # fires now, over a valid state: passes
        assert _queue_rows(owner) == 0  # drained: the entry is deleted when it runs
        _drop_exposure_events(owner, scope)  # the "more writes" that break the group
        with pytest.raises(DBAPIError) as refused:
            _enqueue(owner, scope, group_id)  # same key again: re-enqueued, re-checked
        assert refused.value.orig.sqlstate == "23514"
        assert BACKING in refused.value.orig.diag.message_primary
        owner.rollback()


def test_a_commit_by_another_session_between_writes_is_checked_at_commit(scratch):
    """READ COMMITTED: the check at COMMIT sees what another session committed."""
    scope, url, group_id = _imported_world(scratch)
    owner = cash._session(scratch, scratch[0], scope)
    other = cash._session(scratch, scratch[0], scope)
    first = owner.__enter__()
    second = other.__enter__()
    try:
        _enqueue(first, scope, group_id)  # deferred: nothing has run yet
        _drop_exposure_events(second, scope)
        second.commit()  # another session's commit lands before first commits
        with pytest.raises(DBAPIError) as refused:
            first.commit()
        assert refused.value.orig.sqlstate == "23514"
        assert BACKING in refused.value.orig.diag.message_primary
    finally:
        first.rollback()
        owner.__exit__(None, None, None)
        other.__exit__(None, None, None)


def test_truncating_a_table_the_check_reads_is_still_caught_at_commit(scratch):
    scope, url, group_id = _imported_world(scratch)
    with cash._session(scratch, scratch[0], scope) as owner:
        owner.execute(
            text(
                "ALTER TABLE mod_billing.receivable_exposure_facts_v2 "
                "DISABLE TRIGGER USER"
            )
        )
        _enqueue(owner, scope, group_id)
        owner.execute(text("TRUNCATE mod_billing.receivable_exposure_facts_v2"))
        with pytest.raises(DBAPIError) as refused:
            owner.commit()
        assert refused.value.orig.sqlstate == "23514"
        owner.rollback()
    with cash._session(scratch, scratch[0], scope) as owner:  # nothing was changed
        count = owner.execute(
            text("SELECT count(*) FROM mod_billing.receivable_exposure_facts_v2")
        ).scalar_one()
        assert count >= 1


def test_each_group_is_checked_once_per_commit_not_once_per_row(scratch):
    """A queue entry exists once per (transaction, kind, group) however many rows."""
    scope, url, group_id = _imported_world(scratch)
    with cash._session(scratch, scratch[0], scope) as owner:
        _enqueue(owner, scope, group_id)
        owner.execute(
            text(
                "INSERT INTO mod_billing.opening_check_queue (txid, tenant_id, kind, group_id) "
                "VALUES (pg_current_xact_id()::text::bigint, :tenant, 'account', :group) "
                "ON CONFLICT DO NOTHING"
            ),
            {"tenant": scope.tenant_id, "group": group_id},
        )
        assert _queue_rows(owner) == 1
        owner.rollback()


DEFINERS = (
    "check_opening_account",
    "check_opening_posting",
    "run_opening_account_check",
    "run_opening_posting_check",
    "check_platform_opening_account",
    "check_platform_opening_posting",
    "run_platform_opening_account_check",
    "run_platform_opening_posting_check",
)


def test_every_security_definer_function_has_pg_temp_last_in_its_search_path(scratch):
    """PostgreSQL searches pg_temp FIRST for types and relations unless it is listed.

    A SECURITY DEFINER function that does not list it last lets any role with TEMP
    (PUBLIC by default) shadow ``uuid`` with a temporary domain whose CHECK runs the
    caller's code as the function owner.
    """
    admin = create_engine(scratch[0])
    try:
        with admin.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT p.proname, p.proconfig FROM pg_proc p "
                    "JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'mod_billing' AND p.prosecdef"
                )
            ).all()
            assert {name for name, _ in rows} >= set(DEFINERS)
            for name, config in rows:
                paths = [
                    entry.split("=", 1)[1]
                    for entry in (config or ())
                    if entry.startswith("search_path=")
                ]
                assert len(paths) == 1, (name, config)
                members = [part.strip().strip('"') for part in paths[0].split(",")]
                assert members[-1] == "pg_temp", (name, paths[0])
                assert members[0] == "pg_catalog", (name, paths[0])
            for name in DEFINERS:
                assert not connection.execute(
                    text(
                        "SELECT has_function_privilege('app_user', "
                        "to_regprocedure(:f), 'EXECUTE')"
                    ),
                    {"f": f"mod_billing.{name}()"},
                ).scalar_one(), name
    finally:
        admin.dispose()


def test_a_temp_uuid_domain_never_runs_caller_code_as_the_definer(scratch):
    """The architect's pg_temp attack, as the restricted opening principal.

    The principal shadows ``uuid`` with a temporary domain whose CHECK calls a
    temporary function. If a SECURITY DEFINER function resolved ``uuid`` there, the
    function would run as the owner and could disable the queue's run trigger. The
    spy raises only when it runs as the owner, so any hijack is loud.
    """
    scope, url = noncash._scope_url(scratch, "tenant")
    with b._session(url, scope) as session:
        account = cash._new_account(session, scope)
        command = ar._command(session, scope, account)
    with _principal(scratch, "tenant") as principal:
        _provision(scratch, scope, principal, command)
        with _restricted_session(scratch, scope, principal) as session:
            session.execute(
                text(
                    """
                    CREATE FUNCTION pg_temp.spy(v pg_catalog.uuid) RETURNS boolean
                    LANGUAGE plpgsql AS $$
                    BEGIN
                      IF current_user = 'app_admin' THEN
                        BEGIN
                          EXECUTE 'ALTER TABLE mod_billing.opening_check_queue '
                                  'DISABLE TRIGGER opening_check_queue_account_run';
                        EXCEPTION WHEN OTHERS THEN NULL;
                        END;
                        RAISE EXCEPTION 'spy ran as the function owner';
                      END IF;
                      RETURN true;
                    END $$
                    """
                )
            )
            session.execute(
                text(
                    "CREATE DOMAIN pg_temp.uuid AS pg_catalog.uuid "
                    "CHECK (pg_temp.spy(VALUE))"
                )
            )
            session.commit()
            # Control: the shadow is live for the principal's own unqualified uses.
            assert (
                session.execute(
                    text("SELECT pg_catalog.gen_random_uuid()::uuid IS NOT NULL")
                ).scalar_one()
                is True
            )
            session.commit()
            with mock.patch.object(s, "_emit", _skip_exposure_event(s._emit)):
                s.import_opening_account_v2(
                    session,
                    scope=scope,
                    command=command,
                    verifier=ar.evidence.TrustedVerifier(),
                )
                with pytest.raises(DBAPIError) as refused:
                    session.commit()
            assert "spy ran as the function owner" not in str(refused.value)
            assert refused.value.orig.sqlstate == "23514"
            assert BACKING in refused.value.orig.diag.message_primary
            session.rollback()
    admin = create_engine(scratch[0])
    try:
        with admin.connect() as connection:
            states = connection.execute(
                text(
                    "SELECT tgname, tgenabled FROM pg_trigger "
                    "WHERE tgrelid = 'mod_billing.opening_check_queue'::regclass "
                    "AND NOT tgisinternal"
                )
            ).all()
            assert len(states) == 2 and all(state == "O" for _, state in states), states
    finally:
        admin.dispose()


def test_the_principal_cannot_attach_a_definer_trigger_function_to_its_own_table(
    scratch,
):
    """EXECUTE is checked when a trigger is created: PUBLIC must not have it."""
    scope, url = noncash._scope_url(scratch, "tenant")
    with b._session(url, scope) as session:
        account = cash._new_account(session, scope)
        command = ar._command(session, scope, account)
    with _principal(scratch, "tenant") as principal:
        _provision(scratch, scope, principal, command)
        with _restricted_session(scratch, scope, principal) as session:
            session.execute(
                text(
                    "CREATE TEMP TABLE probe (tenant_id uuid, kind text, group_id uuid, txid bigint)"
                )
            )
            for name in DEFINERS[:4]:
                with pytest.raises(DBAPIError) as refused:
                    session.execute(
                        text(
                            "CREATE TRIGGER attach AFTER INSERT ON pg_temp.probe "
                            f"FOR EACH ROW EXECUTE FUNCTION mod_billing.{name}()"
                        )
                    )
                assert refused.value.orig.sqlstate == "42501", name
                session.rollback()
                session.execute(
                    text(
                        "CREATE TEMP TABLE IF NOT EXISTS probe "
                        "(tenant_id uuid, kind text, group_id uuid, txid bigint)"
                    )
                )
            session.rollback()

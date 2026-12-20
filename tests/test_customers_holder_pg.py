"""Two-session PostgreSQL proof for ``ensure_party_account_holder``.

SQLite has one writer and no advisory locks, so only real PostgreSQL can show
that two first calls for one (tenant, party, role) converge on one account.
Needs ``TEST_DATABASE_URL`` (skipped without it) and runs in hosted CI only.
Each race is made deterministic by holding the winner's transaction open until
``pg_locks`` shows the loser's own backend waiting on an advisory lock. Every
session sets ``lock_timeout`` so a regression fails fast instead of hanging.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator

import pytest
from dotmac_customers import service
from dotmac_customers.contracts import (
    AccountStatus,
    Conflict,
    HolderIsolationRequired,
    PartyHolderAmbiguous,
    PartyReferenceRole,
)
from dotmac_customers.service import (
    PartyHolder,
    ensure_party_account_holder,
    reopen_account,
    transition_account,
)
from dotmac_kernel.cache import TenantScope
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from tests.test_customers_isolation import migrated_customers  # noqa: F401

HOLDER = PartyReferenceRole.ACCOUNT_HOLDER


@pytest.fixture
def engines(
    migrated_customers: tuple[str, str],  # noqa: F811
) -> Iterator[tuple[Engine, Engine]]:
    admin_url, app_url = migrated_customers
    admin, app = create_engine(admin_url), create_engine(app_url)
    try:
        yield admin, app
    finally:
        app.dispose()
        admin.dispose()


def _tenant(admin: Engine, slug: str) -> uuid.UUID:
    tenant = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, :n)"),
            {"i": tenant, "s": f"{slug}-{tenant.hex[:8]}", "n": slug},
        )
    return tenant


def _session(app: Engine, tenant: uuid.UUID, *, characteristics: str = "") -> Session:
    session = Session(app, expire_on_commit=False)
    if characteristics:
        # Must be the first statement of the transaction.
        session.execute(text(f"SET TRANSACTION {characteristics}"))
    session.execute(
        text("SELECT set_config('app.current_tenant', :tenant, true)"),
        {"tenant": str(tenant)},
    )
    # A tenant-blind or leaked lock fails fast instead of hanging the job.
    session.execute(text("SET LOCAL lock_timeout = '20s'"))
    return session


def _ensure(
    session: Session,
    tenant: uuid.UUID,
    *,
    party: str = "party-1",
    number: str,
    name: str = "Ada Ltd",
) -> PartyHolder:
    return ensure_party_account_holder(
        session,
        scope=TenantScope(tenant),
        party_system="dotmac-party",
        party_reference=party,
        role=HOLDER,
        display_name=name,
        account_number=lambda: number,
    )


def _counts(admin: Engine, tenant: uuid.UUID) -> tuple[int, int]:
    with admin.connect() as connection:
        accounts = connection.execute(
            text(
                "SELECT count(*) FROM mod_customers.customer_accounts "
                "WHERE tenant_id = :t"
            ),
            {"t": tenant},
        ).scalar_one()
        links = connection.execute(
            text(
                "SELECT count(*) FROM mod_customers.customer_party_references "
                "WHERE tenant_id = :t"
            ),
            {"t": tenant},
        ).scalar_one()
    return accounts, links


class _Loser:
    """A second session calling ``ensure`` (or ``call``) on its own backend."""

    def __init__(
        self,
        app: Engine,
        tenant: uuid.UUID,
        *,
        number: str = "NEVER-USED",
        commit: bool = True,
        call: Callable[[Session], object] | None = None,
    ) -> None:
        self.outcome: dict[str, object] = {}
        self._pid_ready = threading.Event()
        self._app, self._tenant = app, tenant
        self._commit = commit
        self._call: Callable[[Session], object] = call or (
            lambda session: _ensure(session, tenant, number=number)
        )
        self.thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        session = _session(self._app, self._tenant)
        try:
            self.outcome["pid"] = session.execute(
                text("SELECT pg_backend_pid()")
            ).scalar_one()
            self._pid_ready.set()
            self.outcome["holder"] = self._call(session)
            if self._commit:
                session.commit()
        except BaseException as exc:  # reported by the test's assertions
            self.outcome["error"] = exc
        finally:
            self._pid_ready.set()
            session.close()

    def start_and_wait_until_blocked(
        self, admin: Engine, *, locktypes: tuple[str, ...] = ("advisory",)
    ) -> None:
        self.thread.start()
        assert self._pid_ready.wait(timeout=15)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not self.thread.is_alive():
                raise AssertionError(f"loser ended early: {self.outcome}")
            with admin.connect() as connection:
                waiting = connection.execute(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE pid = :pid "
                        "AND locktype = ANY(:kinds) AND NOT granted"
                    ),
                    {"pid": self.outcome["pid"], "kinds": list(locktypes)},
                ).scalar_one()
            if waiting:
                return
            time.sleep(0.05)
        raise AssertionError(f"the second session never waited on {locktypes}")

    def join(self) -> None:
        self.thread.join(timeout=30)
        assert not self.thread.is_alive()


def test_concurrent_first_calls_converge_on_one_holder(
    engines: tuple[Engine, Engine],
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "race")
    winner = _session(app, tenant)
    won = _ensure(winner, tenant, number="HOLD-WIN")
    assert won.created is True
    loser = _Loser(app, tenant, number="HOLD-LOSE")
    loser.start_and_wait_until_blocked(admin)
    assert "holder" not in loser.outcome  # still blocked behind the winner
    winner.commit()
    winner.close()
    loser.join()
    assert "error" not in loser.outcome, loser.outcome.get("error")
    reused = loser.outcome["holder"]
    assert isinstance(reused, PartyHolder)
    assert reused.created is False
    assert reused.account.id == won.account.id
    assert _counts(admin, tenant) == (1, 1)


def test_winner_rollback_lets_the_loser_create(
    engines: tuple[Engine, Engine],
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "wrb")
    winner = _session(app, tenant)
    _ensure(winner, tenant, number="HOLD-WIN")
    loser = _Loser(app, tenant, number="HOLD-LOSE")
    loser.start_and_wait_until_blocked(admin)
    winner.rollback()
    winner.close()
    loser.join()
    assert "error" not in loser.outcome, loser.outcome.get("error")
    created = loser.outcome["holder"]
    assert isinstance(created, PartyHolder)
    assert created.created is True
    assert created.account.account_number == "HOLD-LOSE"
    assert _counts(admin, tenant) == (1, 1)


def test_the_lock_is_scoped_to_the_tenant(engines: tuple[Engine, Engine]) -> None:
    admin, app = engines
    tenant_a, tenant_b = _tenant(admin, "iso-a"), _tenant(admin, "iso-b")
    first = _session(app, tenant_a)
    a_id = _ensure(first, tenant_a, number="ISO-1").account.id
    # Same party, other tenant: not blocked by A's uncommitted lock (a blocked
    # call fails at lock_timeout), and it gets its own account.
    second = _session(app, tenant_b)
    b_id = _ensure(second, tenant_b, number="ISO-1").account.id
    second.commit()
    first.commit()
    assert a_id != b_id
    assert _counts(admin, tenant_a) == (1, 1)
    assert _counts(admin, tenant_b) == (1, 1)
    with _session(app, tenant_b) as session:
        reused = _ensure(session, tenant_b, number="ISO-X")
        assert (reused.account.id, reused.created) == (b_id, False)
        session.rollback()


def test_rollback_leaves_no_account_and_no_link(
    engines: tuple[Engine, Engine],
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "rb")
    with _session(app, tenant) as session:
        _ensure(session, tenant, number="RB-1")
        session.rollback()
    assert _counts(admin, tenant) == (0, 0)
    # The lock died with the transaction: a fresh call creates normally.
    with _session(app, tenant) as session:
        _ensure(session, tenant, number="RB-2")
        session.commit()
    assert _counts(admin, tenant) == (1, 1)


def test_link_failure_leaves_no_account(
    engines: tuple[Engine, Engine], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "lf")

    def refuse(*args: object, **kwargs: object) -> None:
        raise Conflict("link refused")

    monkeypatch.setattr(service, "link_party_reference", refuse)
    with _session(app, tenant) as session:
        with pytest.raises(Conflict, match="link refused"):
            _ensure(session, tenant, number="LF-1")
        session.commit()  # the caller's transaction is still usable
    assert _counts(admin, tenant) == (0, 0)


def test_existing_ambiguity_still_raises_conflict(
    engines: tuple[Engine, Engine],
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "amb")
    with admin.begin() as connection:
        for number in ("AMB-1", "AMB-2"):
            account = uuid.uuid4()
            connection.execute(
                text(
                    "INSERT INTO mod_customers.customer_accounts "
                    "(id, tenant_id, account_number, display_name, status) "
                    "VALUES (:i, :t, :n, :n, 'ACTIVE')"
                ),
                {"i": account, "t": tenant, "n": number},
            )
            connection.execute(
                text(
                    "INSERT INTO mod_customers.customer_party_references "
                    "(id, tenant_id, account_id, party_system, party_reference, role) "
                    "VALUES (:i, :t, :a, 'dotmac-party', 'party-1', 'ACCOUNT_HOLDER')"
                ),
                {"i": uuid.uuid4(), "t": tenant, "a": account},
            )
    with _session(app, tenant) as session:
        with pytest.raises(PartyHolderAmbiguous, match="multiple"):
            _ensure(session, tenant, number="AMB-3")
        session.rollback()
    assert _counts(admin, tenant) == (2, 2)


def test_empty_name_blocks_creation_but_never_reuse(
    engines: tuple[Engine, Engine],
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "name")
    with _session(app, tenant) as session:
        with pytest.raises(ValueError, match="display name"):
            _ensure(session, tenant, number="NM-1", name="   ")
        session.rollback()
    assert _counts(admin, tenant) == (0, 0)
    with _session(app, tenant) as session:
        created = _ensure(session, tenant, number="NM-1").account.id
        session.commit()
    with _session(app, tenant) as session:
        reused = _ensure(session, tenant, number="NM-2", name="")
        assert (reused.account.id, reused.created) == (created, False)
        session.rollback()
    assert _counts(admin, tenant) == (1, 1)


@pytest.mark.parametrize(
    "characteristics",
    ["ISOLATION LEVEL REPEATABLE READ", "ISOLATION LEVEL SERIALIZABLE", "READ ONLY"],
)
def test_wrong_transaction_characteristics_are_refused_typed(
    engines: tuple[Engine, Engine], characteristics: str
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "iso")
    with _session(app, tenant, characteristics=characteristics) as session:
        with pytest.raises(HolderIsolationRequired) as raised:
            _ensure(session, tenant, number="IS-1")
        assert not isinstance(raised.value, Conflict)
        session.rollback()
    assert _counts(admin, tenant) == (0, 0)


def test_two_callers_on_one_closed_holder_reopen_it_exactly_once(
    engines: tuple[Engine, Engine],
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "reopen")
    account = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO mod_customers.customer_accounts "
                "(id, tenant_id, account_number, display_name, status) "
                "VALUES (:i, :t, 'RO-1', 'Returning', 'CLOSED')"
            ),
            {"i": account, "t": tenant},
        )
        connection.execute(
            text(
                "INSERT INTO mod_customers.customer_party_references "
                "(id, tenant_id, account_id, party_system, party_reference, role) "
                "VALUES (:i, :t, :a, 'dotmac-party', 'party-1', 'ACCOUNT_HOLDER')"
            ),
            {"i": uuid.uuid4(), "t": tenant, "a": account},
        )
    winner = _session(app, tenant)
    first = _ensure(winner, tenant, number="NEVER-USED")
    assert (first.created, first.reopened) == (False, True)
    loser = _Loser(app, tenant, number="NEVER-USED")
    loser.start_and_wait_until_blocked(admin)
    winner.commit()
    winner.close()
    loser.join()
    assert "error" not in loser.outcome, loser.outcome.get("error")
    second = loser.outcome["holder"]
    assert isinstance(second, PartyHolder)
    assert (second.created, second.reopened) == (False, False)
    assert first.account.id == second.account.id == account
    assert _counts(admin, tenant) == (1, 1)
    with admin.connect() as connection:
        status = connection.execute(
            text("SELECT status FROM mod_customers.customer_accounts WHERE id = :i"),
            {"i": account},
        ).scalar_one()
    assert status == "PROSPECT"  # intake never activates a returning customer


def test_two_direct_reopens_of_one_closed_account_report_one_reopen(
    engines: tuple[Engine, Engine],
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "reopen2")
    account = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO mod_customers.customer_accounts "
                "(id, tenant_id, account_number, display_name, status) "
                "VALUES (:i, :t, 'RO-2', 'Returning', 'CLOSED')"
            ),
            {"i": account, "t": tenant},
        )
    first = _session(app, tenant)
    won = reopen_account(first, scope=TenantScope(tenant), account_id=account)
    assert won.reopened is True
    outcome: dict[str, object] = {}
    pid_ready = threading.Event()

    def second_caller() -> None:
        session = _session(app, tenant)
        try:
            outcome["pid"] = session.execute(
                text("SELECT pg_backend_pid()")
            ).scalar_one()
            pid_ready.set()
            outcome["result"] = reopen_account(
                session, scope=TenantScope(tenant), account_id=account
            )
            session.commit()
        except BaseException as exc:  # reported by the assertions below
            outcome["error"] = exc
        finally:
            pid_ready.set()
            session.close()

    thread = threading.Thread(target=second_caller)
    thread.start()
    assert pid_ready.wait(timeout=15)
    blocked = 0
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and thread.is_alive():
        with admin.connect() as connection:
            blocked = connection.execute(
                text(
                    "SELECT count(*) FROM pg_locks WHERE pid = :pid "
                    "AND locktype IN ('transactionid', 'tuple') AND NOT granted"
                ),
                {"pid": outcome["pid"]},
            ).scalar_one()
        if blocked:
            break
        time.sleep(0.05)
    assert blocked, "the second reopen never waited on the first caller's row lock"
    assert "result" not in outcome  # blocked on the row lock until commit
    first.commit()
    first.close()
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    result = outcome["result"]
    assert isinstance(result, type(won))
    assert result.reopened is False
    assert result.account.status.value == "PROSPECT"


def test_ensure_reuses_an_account_a_direct_reopen_activated_first(
    engines: tuple[Engine, Engine],
) -> None:
    """``ensure`` reads CLOSED, then waits on a direct reopen's row lock."""
    admin, app = engines
    tenant = _tenant(admin, "reopen3")
    setup = _session(app, tenant)
    account = _ensure(setup, tenant, number="RO-3").account.id
    setup.commit()
    setup.close()
    with admin.begin() as connection:
        connection.execute(
            text(
                "UPDATE mod_customers.customer_accounts SET status = 'CLOSED' "
                "WHERE id = :i"
            ),
            {"i": account},
        )
    direct = _session(app, tenant)
    won = reopen_account(
        direct,
        scope=TenantScope(tenant),
        account_id=account,
        target=AccountStatus.ACTIVE,
    )
    assert won.reopened is True
    loser = _Loser(app, tenant, number="NEVER-USED")
    loser.start_and_wait_until_blocked(admin, locktypes=("transactionid", "tuple"))
    direct.commit()
    direct.close()
    loser.join()
    assert "error" not in loser.outcome, loser.outcome.get("error")
    holder = loser.outcome["holder"]
    assert isinstance(holder, PartyHolder)
    assert (holder.created, holder.reopened) == (False, False)
    assert holder.account.id == account
    assert holder.account.status == AccountStatus.ACTIVE  # left as reopened
    assert _counts(admin, tenant) == (1, 1)


def test_a_concurrent_transition_never_overwrites_a_committed_close(
    engines: tuple[Engine, Engine],
) -> None:
    """The second change waits, re-reads CLOSED and is refused as terminal."""
    admin, app = engines
    tenant = _tenant(admin, "transition")
    scope = TenantScope(tenant)
    setup = _session(app, tenant)
    account = _ensure(setup, tenant, number="TR-1").account.id
    transition_account(
        setup, scope=scope, account_id=account, target=AccountStatus.ACTIVE
    )
    setup.commit()
    setup.close()
    closer = _session(app, tenant)
    transition_account(
        closer, scope=scope, account_id=account, target=AccountStatus.CLOSED
    )
    loser = _Loser(
        app,
        tenant,
        call=lambda session: transition_account(
            session, scope=scope, account_id=account, target=AccountStatus.SUSPENDED
        ),
    )
    loser.start_and_wait_until_blocked(admin, locktypes=("transactionid", "tuple"))
    closer.commit()
    closer.close()
    loser.join()
    assert "holder" not in loser.outcome
    assert isinstance(loser.outcome.get("error"), Conflict), loser.outcome
    with admin.connect() as connection:
        status = connection.execute(
            text("SELECT status FROM mod_customers.customer_accounts WHERE id = :i"),
            {"i": account},
        ).scalar_one()
    assert status == "CLOSED"

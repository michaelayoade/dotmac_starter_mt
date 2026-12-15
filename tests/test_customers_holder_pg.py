"""Two-session PostgreSQL proof for ``ensure_party_account_holder``.

SQLite has one writer and no advisory locks, so only real PostgreSQL can show
that two first calls for one (tenant, party, role) converge on one account.
Needs ``TEST_DATABASE_URL`` (skipped without it) and runs in hosted CI only.
Each race is made deterministic by holding the winner's transaction open until
``pg_locks`` shows the loser waiting on the advisory lock, then committing.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator

import pytest
from dotmac_customers.contracts import Conflict, PartyReferenceRole
from dotmac_customers.service import ensure_party_account_holder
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


def _session(app: Engine, tenant: uuid.UUID) -> Session:
    session = Session(app)
    session.execute(
        text("SELECT set_config('app.current_tenant', :tenant, true)"),
        {"tenant": str(tenant)},
    )
    return session


def _ensure(
    session: Session,
    tenant: uuid.UUID,
    *,
    party: str = "party-1",
    number: str,
    name: str = "Ada Ltd",
) -> uuid.UUID:
    return ensure_party_account_holder(
        session,
        scope=TenantScope(tenant),
        party_system="dotmac-party",
        party_reference=party,
        role=HOLDER,
        display_name=name,
        account_number=number,
    ).id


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


def _wait_for_advisory_waiter(admin: Engine) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        with admin.connect() as connection:
            waiting = connection.execute(
                text(
                    "SELECT count(*) FROM pg_locks "
                    "WHERE locktype = 'advisory' AND NOT granted"
                )
            ).scalar_one()
        if waiting:
            return
        time.sleep(0.05)
    raise AssertionError("the second session never waited on the advisory lock")


def test_concurrent_first_calls_converge_on_one_holder(
    engines: tuple[Engine, Engine],
) -> None:
    admin, app = engines
    tenant = _tenant(admin, "race")
    winner = _session(app, tenant)
    winner_id = _ensure(winner, tenant, number="HOLD-WIN")
    outcome: dict[str, object] = {}

    def loser() -> None:
        session = _session(app, tenant)
        try:
            outcome["id"] = _ensure(session, tenant, number="HOLD-LOSE")
            session.commit()
        except BaseException as exc:  # reported by the assertion below
            outcome["error"] = exc
            session.rollback()
        finally:
            session.close()

    thread = threading.Thread(target=loser)
    thread.start()
    _wait_for_advisory_waiter(admin)
    assert "id" not in outcome  # still blocked behind the winner
    winner.commit()
    winner.close()
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["id"] == winner_id
    assert _counts(admin, tenant) == (1, 1)


def test_the_lock_is_scoped_to_the_tenant(engines: tuple[Engine, Engine]) -> None:
    admin, app = engines
    tenant_a, tenant_b = _tenant(admin, "iso-a"), _tenant(admin, "iso-b")
    first = _session(app, tenant_a)
    a_id = _ensure(first, tenant_a, number="ISO-1")
    # Same party, other tenant: not blocked by A's uncommitted lock, own account.
    second = _session(app, tenant_b)
    b_id = _ensure(second, tenant_b, number="ISO-1")
    second.commit()
    first.commit()
    assert a_id != b_id
    assert _counts(admin, tenant_a) == (1, 1)
    assert _counts(admin, tenant_b) == (1, 1)
    with _session(app, tenant_b) as session:
        assert _ensure(session, tenant_b, number="ISO-X") == b_id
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
        with pytest.raises(Conflict, match="multiple"):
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
        created = _ensure(session, tenant, number="NM-1")
        session.commit()
    with _session(app, tenant) as session:
        assert _ensure(session, tenant, number="NM-2", name="") == created
        session.rollback()
    assert _counts(admin, tenant) == (1, 1)

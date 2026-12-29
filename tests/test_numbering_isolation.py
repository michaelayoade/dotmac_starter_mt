"""The PostgreSQL proofs for ``dotmac-numbering``.

This file is the module's entire correctness evidence base, and it is all new.
Neither source contributes a real-database numbering test: ERP's thirty-one
focused tests are `MagicMock` throughout, and Sub's run on SQLite, where
`with_for_update()` is a no-op and `FORCE ROW LEVEL SECURITY` does not exist.
That is how an identical locking shape went unproven for years.

Each guard has a **hostile companion** (ADR-0018) that removes the guard and
asserts the failure it was hiding. For the allocation race that means patching
the module to select WITHOUT `FOR UPDATE` and showing two concurrent callers
then take the same value — not merely showing that a hand-inserted duplicate
trips a unique index, which proves the index and says nothing about the lock.

Sessions sit on separate DBAPI connections and rendezvous on a
`threading.Barrier`, or the lock is trivially satisfied and every race passes
vacuously.
"""

from __future__ import annotations

import contextlib
import os
import threading
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from dotmac_kernel.cache import PlatformScope, TenantScope
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_numbering import (
    DocumentNumbers,
    NumberingError,
    SeriesConfiguration,
    advance_to_at_least,
    allocate,
    configure_series,
    ensure_series,
    format_number,
    numbering_findings,
    preview,
)
from dotmac_numbering.models import AllocationReceipt, NumberSeries, SeriesRepair
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parent.parent
KERNEL_VERSIONS = (
    REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)
ASSEMBLY_VERSIONS = REPO_ROOT / "alembic/versions"
NUMBERING_VERSIONS = (
    REPO_ROOT / "packages/dotmac-numbering/src/dotmac_numbering/migrations/versions"
)

TENANT_MUTABLE = ("number_series", "series_counters")
TENANT_IMMUTABLE = ("allocation_receipts", "series_repairs")
PLATFORM_TABLES = (
    "platform_number_series",
    "platform_series_counters",
    "platform_allocation_receipts",
    "platform_series_repairs",
)
PLATFORM_IMMUTABLE = ("platform_allocation_receipts", "platform_series_repairs")

JAN = date(2026, 1, 15)
FEB = date(2026, 2, 15)
DEC = date(2026, 12, 31)
NEXT_YEAR = date(2027, 1, 5)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — these proofs need Postgres")
    return url


def _url_for(base_url: str, dbname: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        host = userhost.rpartition("@")[2]
        scheme_userhost = f"{scheme}://{user}@{host}"
    return f"{scheme_userhost}/{dbname}"


@pytest.fixture
def scratch() -> Iterator[tuple[str, str, str]]:
    """A migrated database with BOTH planes, and a URL per online role."""
    superuser = _superuser_url()
    name = f"numbering_{uuid.uuid4().hex[:12]}"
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
        from alembic import command
        from alembic.config import Config

        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {NUMBERING_VERSIONS}",
        )
        cfg.attributes["module_plane_selections"] = (
            ModulePlaneSelection(
                module="numbering",
                planes=(ModulePlane.TENANT, ModulePlane.PLATFORM),
            ),
        )
        admin_url = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(cfg, "heads")
        yield (
            admin_url,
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


def _make_tenants(admin_url: str, count: int = 2) -> list[uuid.UUID]:
    ids = [uuid.uuid4() for _ in range(count)]
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        for tenant in ids:
            conn.execute(
                text(
                    "INSERT INTO public.tenants (id, name, slug, is_active) "
                    "VALUES (:id, :n, :s, true)"
                ),
                {"id": tenant, "n": f"t-{tenant.hex[:8]}", "s": tenant.hex[:8]},
            )
    engine.dispose()
    return ids


def _tenant_engine(url: str, tenant_id: uuid.UUID | None = None):
    """An engine whose every connection carries the tenant GUC.

    Setting the GUC once on a session is not enough: `commit()` returns the
    connection to the pool, and the next statement can arrive on a different
    one with no `app.current_tenant` set — at which point the RLS policy
    refuses the write and the failure looks like a module bug rather than a
    harness bug.
    """
    engine = create_engine(url)
    if tenant_id is not None:

        @event.listens_for(engine, "connect")
        def _set_tenant(dbapi_connection, _record):
            with dbapi_connection.cursor() as cur:
                cur.execute(
                    "SELECT set_config('app.current_tenant', %s, false)",
                    (str(tenant_id),),
                )

    return engine


def _session(url: str, tenant_id: uuid.UUID | None = None) -> Session:
    """A session on its OWN engine, so concurrency is real."""
    return Session(_tenant_engine(url, tenant_id))


def _configure(session: Session, scope, **kw) -> None:
    base: dict[str, object] = {"series_code": "invoice", "prefix": "INV"}
    base.update(kw)
    configure_series(
        session,
        scope=scope,
        configuration=SeriesConfiguration(**base),  # type: ignore[arg-type]
    )
    session.commit()


def _seed_one_row(admin_url: str, table: str) -> None:
    """Insert one row into an append-only table, as the owning role.

    Needed because a `BEFORE UPDATE OR DELETE ... FOR EACH ROW` trigger does
    not fire when the statement matches no rows — an UPDATE against an empty
    table succeeds trivially and would make the refusal proof vacuous.
    """
    tenant_cols, tenant_vals = "", ""
    if not table.startswith("platform_"):
        (tenant,) = _make_tenants(admin_url, 1)
        tenant_cols, tenant_vals = "tenant_id, ", f"'{tenant}', "

    if table.endswith("allocation_receipts"):
        columns = (
            "series_code, period_key, allocated_value, formatted_number, "
            "reference_date, idempotency_key"
        )
        values = "'seed', '*', 1, 'SEED-000001', DATE '2026-01-15', 'seed-key'"
    else:
        columns = (
            "series_code, period_key, previous_next_value, new_next_value, "
            "proven_minimum, reason, repaired_by"
        )
        values = "'seed', '*', 1, 2, 1, 'seed', 'ops:seed'"

    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(
            text(
                # Every interpolated part is a literal chosen above, not input.
                f"INSERT INTO mod_numbering.{table} "  # noqa: S608
                f"(id, {tenant_cols}{columns}) "
                f"VALUES (gen_random_uuid(), {tenant_vals}{values})"
            )
        )
    engine.dispose()


# ── Proof 1 — tenant RLS ────────────────────────────────────────────────────


def test_proof_1_a_tenant_sees_neither_series_counters_nor_receipts_of_another(scratch):
    admin_url, user_url, _ = scratch
    left, right = _make_tenants(admin_url)

    with _session(user_url, left) as s:
        _configure(s, TenantScope(tenant_id=left))
        allocate(
            s,
            scope=TenantScope(tenant_id=left),
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="left-1",
        )
        s.commit()

    with _session(user_url, right) as s:
        assert s.query(NumberSeries).count() == 0
        assert s.query(AllocationReceipt).count() == 0


def test_proof_1_hostile_without_the_policy_the_rows_are_visible(scratch):
    """Removes the guard and asserts the leak, so proof 1 is measuring RLS and
    not merely an empty table."""
    admin_url, user_url, _ = scratch
    left, right = _make_tenants(admin_url)
    with _session(user_url, left) as s:
        _configure(s, TenantScope(tenant_id=left))

    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        table = "mod_numbering.number_series"
        conn.execute(text(f"DROP POLICY number_series_tenant_isolation ON {table}"))
        conn.execute(text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
        conn.execute(text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
    engine.dispose()

    with _session(user_url, right) as s:
        assert s.query(NumberSeries).count() == 1, (
            "with RLS removed the other tenant's series must be visible; if it "
            "is not, proof 1 is measuring something other than the policy"
        )


# ── Proof 2 — platform revocation, and control-plane reachability ───────────


@pytest.mark.parametrize("table", PLATFORM_TABLES)
def test_proof_2_the_tenant_role_is_revoked_from_every_platform_table(scratch, table):
    _, user_url, _ = scratch
    engine = create_engine(user_url)
    with engine.connect() as conn, pytest.raises(DBAPIError) as exc:
        # Table name is a module-level literal, not input. noqa: the
        # check cannot see that.
        conn.execute(
            text(f"SELECT 1 FROM mod_numbering.{table} LIMIT 1")  # noqa: S608
        )
    assert "permission denied" in str(exc.value).lower()
    engine.dispose()


@pytest.mark.parametrize("table", PLATFORM_TABLES)
def test_proof_2_the_control_plane_role_can_still_read(scratch, table):
    """A revocation that also locked out `platform_api` would pass the test
    above and break the control plane."""
    _, _, platform_url = scratch
    engine = create_engine(platform_url)
    with engine.connect() as conn:
        # Table name is a module-level literal, not input. noqa: the
        # check cannot see that.
        conn.execute(
            text(f"SELECT 1 FROM mod_numbering.{table} LIMIT 1")  # noqa: S608
        )
    engine.dispose()


@pytest.mark.parametrize("table", (*TENANT_MUTABLE, *TENANT_IMMUTABLE))
def test_proof_2_tenant_tables_force_rls(scratch, table):
    admin_url, _, _ = scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE oid = CAST(:t AS regclass)"
            ),
            {"t": f"mod_numbering.{table}"},
        ).one()
    assert row == (True, True)
    engine.dispose()


# ── Proof 3 — the allocation race, and a hostile version without the lock ───


def _race(
    url: str,
    tenant: uuid.UUID,
    keys: tuple[str, str],
    *,
    barrier_before: bool = True,
    also_abort: tuple[threading.Barrier, ...] = (),
) -> tuple[list, list]:
    """Two allocations in parallel.

    `barrier_before` rendezvouses before `allocate()`, which is right when the
    lock is present: it proves both transactions are open. The hostile variant
    passes False and rendezvouses INSIDE the counter read instead — waiting
    twice would deadlock, and waiting only before the call is exactly the weak
    version this replaced.
    """
    barrier = threading.Barrier(2)
    results: list = []
    errors: list[BaseException] = []

    def worker(key: str) -> None:
        try:
            with _session(url, tenant) as s:
                s.execute(text("SELECT 1"))
                if barrier_before:
                    barrier.wait(timeout=15)
                out = allocate(
                    s,
                    scope=TenantScope(tenant_id=tenant),
                    series_code="invoice",
                    reference_date=JAN,
                    idempotency_key=key,
                )
                s.commit()
                results.append(out)
        except BaseException as exc:
            errors.append(exc)
            # Release a peer that may be waiting, on either barrier, so a
            # failure surfaces as an error rather than a 40-second hang.
            for b in (barrier, *also_abort):
                # A barrier already broken by the peer raises here; the point
                # is only to release anyone still waiting, so there is nothing
                # to handle and nothing to log.
                with contextlib.suppress(Exception):
                    b.abort()

    threads = [threading.Thread(target=worker, args=(k,)) for k in keys]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=40)
    return results, errors


def test_proof_3_concurrent_allocations_never_take_the_same_value(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant))

    results, errors = _race(user_url, tenant, ("k1", "k2"))
    assert not errors, errors
    assert sorted(r.formatted_number for r in results) == ["INV-000001", "INV-000002"]


def test_proof_3_hostile_without_for_update_the_race_takes_the_same_value(
    scratch, monkeypatch
):
    """THE sensitivity proof for the lock, made deterministic.

    The barrier sits INSIDE the patched counter read, after both transactions
    have observed the same counter state, so neither can finish before the
    other looks. A barrier placed before `allocate()` only guarantees both
    threads *started*; one can still complete the whole allocation before the
    other reads, and the test then sees two valid numbers and passes for the
    wrong reason.

    Removing `FOR UPDATE` must make the race fail: either both format the same
    number, or the second insert trips a receipt unique constraint. A duplicate
    hand-inserted by the test would prove the index and say nothing about the
    lock.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant))

    from dotmac_numbering import service as svc

    read_barrier = threading.Barrier(2)

    def unlocked_counter(db, scope, series, period_key):
        counter_model = svc._models(scope)[1]
        stmt = select(counter_model).where(
            counter_model.series_code == series.series_code,
            counter_model.period_key == period_key,
        )
        stmt = svc._tenant_filter(stmt, scope, counter_model)
        row = db.execute(stmt).scalar_one_or_none()

        # Both actors have now read the SAME counter state — or both observed
        # its absence. Only then may either proceed.
        read_barrier.wait(timeout=15)

        if row is None:
            values = {
                "id": uuid.uuid4(),
                "series_code": series.series_code,
                "period_key": period_key,
                "next_value": series.start_value,
            }
            if isinstance(scope, TenantScope):
                values["tenant_id"] = scope.tenant_id
            row = counter_model(**values)
            db.add(row)
            db.flush()
        return row

    monkeypatch.setattr(svc, "_locked_counter", unlocked_counter)

    results, errors = _race(
        user_url,
        tenant,
        ("h1", "h2"),
        barrier_before=False,
        also_abort=(read_barrier,),
    )
    numbers = [r.formatted_number for r in results]
    assert errors or len(set(numbers)) < 2, (
        "with FOR UPDATE removed and both readers held at the same counter "
        f"state, the race must duplicate a value or fail; it produced {numbers} "
        "cleanly, so proof 3 is not measuring the lock"
    )


def test_proof_3_concurrent_identical_keys_replay_rather_than_conflict(scratch):
    """The hole a hand-rolled receipt lookup leaves.

    Both callers miss the receipt before locking, so a home-grown
    implementation has the loser allocate a second number and raise
    IntegrityError. The kernel ledger converts that race into a replay.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant))

    results, errors = _race(user_url, tenant, ("same", "same"))
    assert not errors, errors
    assert len({r.formatted_number for r in results}) == 1
    assert sorted(r.replayed for r in results) == [False, True]

    with _session(user_url, tenant) as s:
        assert s.query(AllocationReceipt).count() == 1


# ── Proof 4 — rollback with the consuming transaction ───────────────────────


def test_proof_4_a_rolled_back_caller_consumes_no_number(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)

    with _session(user_url, tenant) as s:
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="doomed",
        )
        s.rollback()

    with _session(user_url, tenant) as s:
        assert s.query(AllocationReceipt).count() == 0
        out = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="real",
        )
        s.commit()
    assert out.formatted_number == "INV-000001"


# ── Proof 5 — replay and conflict, through the kernel ledger ────────────────


def test_proof_5_same_key_same_request_replays(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)
        first = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="retry",
        )
        s.commit()
        second = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="retry",
        )
        s.commit()
        assert second.formatted_number == first.formatted_number
        assert second.replayed is True
        assert s.query(AllocationReceipt).count() == 1


def test_proof_5_same_key_different_request_conflicts(scratch):
    """The kernel raises its own conflict type — this module does not
    reimplement the comparison (hard rule 23)."""
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="reused",
        )
        s.commit()
        with pytest.raises(IdempotencyConflict):
            allocate(
                s,
                scope=scope,
                series_code="invoice",
                reference_date=FEB,
                idempotency_key="reused",
            )


# ── Proof 6 — per-period counters ───────────────────────────────────────────


def test_proof_6_each_period_has_its_own_counter(scratch):
    """Yearly reset reuses value 1, which is only sound because the receipt
    identity includes the period."""
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True)
        this_year = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="y1",
        )
        s.commit()
        next_year = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=NEXT_YEAR,
            idempotency_key="y2",
        )
        s.commit()

    assert this_year.formatted_number == "INV-2026-000001"
    assert next_year.formatted_number == "INV-2027-000001"
    assert (this_year.period_key, next_year.period_key) == ("2026", "2027")


def test_proof_6_a_backdated_allocation_continues_its_own_period(scratch):
    """The failure a single counter cannot avoid.

    After rolling into 2027, a backdated 2026 allocation must take the NEXT
    2026 value — not the current 2027 counter formatted with a 2026 year,
    which could duplicate a 2026 number already issued.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True)
        for i in range(3):
            allocate(
                s,
                scope=scope,
                series_code="invoice",
                reference_date=DEC,
                idempotency_key=f"d{i}",
            )
            s.commit()
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=NEXT_YEAR,
            idempotency_key="n1",
        )
        s.commit()
        backdated = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=DEC,
            idempotency_key="late",
        )
        s.commit()

    # Three 2026 numbers already issued, so the backdated one is the fourth of
    # 2026 — not the second of 2027 wearing a 2026 year.
    assert backdated.formatted_number == "INV-2026-000004"
    assert backdated.period_key == "2026"


def test_proof_6_preview_reads_the_period_of_the_date_it_is_given(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="p1",
        )
        s.commit()
        assert preview(s, scope=scope, series_code="invoice", reference_date=JAN) == (
            "INV-2026-000002"
        )
        assert (
            preview(s, scope=scope, series_code="invoice", reference_date=NEXT_YEAR)
            == "INV-2027-000001"
        )


# ── Proof 7 — structural immutability, and repair evidence ──────────────────


@pytest.mark.parametrize("table", TENANT_IMMUTABLE)
def test_proof_7_raw_update_and_delete_are_refused_on_append_only_tables(
    scratch, table
):
    """Not a service promise — a database property.

    A service-level rule would not survive the first hand-written migration
    that "fixes up" a number, which is exactly what ERP's reset_sequence does.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="k1",
        )
        advance_to_at_least(
            s,
            scope=scope,
            series_code="invoice",
            period_key="*",
            proven_minimum=50,
            reason="backfill",
            repaired_by="ops:ada",
        )
        s.commit()

    engine = _tenant_engine(user_url, tenant)
    with engine.connect() as conn:
        with pytest.raises(DBAPIError):
            conn.execute(
                text(
                    # Table name is a literal from a fixed tuple, not input.
                    f"UPDATE mod_numbering.{table} SET series_code = 'x'"  # noqa: S608
                )
            )
    engine.dispose()

    engine = _tenant_engine(user_url, tenant)
    with engine.connect() as conn:
        with pytest.raises(DBAPIError):
            conn.execute(
                text(f"DELETE FROM mod_numbering.{table}")  # noqa: S608
            )
    engine.dispose()


@pytest.mark.parametrize("table", (*TENANT_IMMUTABLE, *PLATFORM_IMMUTABLE))
def test_proof_7_even_the_owner_role_cannot_rewrite_history(scratch, table):
    """The trigger covers roles the grants do not — `app_admin` owns the schema
    and would otherwise be able to update freely."""
    admin_url, _, _ = scratch
    # A row must exist: `BEFORE UPDATE ... FOR EACH ROW` never fires on an
    # empty table, so an UPDATE affecting nothing would "pass" this test while
    # proving nothing at all.
    _seed_one_row(admin_url, table)

    engine = create_engine(admin_url)
    with engine.connect() as conn, pytest.raises(DBAPIError) as exc:
        conn.execute(
            text(
                # Table name is a literal from a fixed tuple, not input.
                f"UPDATE mod_numbering.{table} SET series_code = 'x'"  # noqa: S608
            )
        )
    assert "append-only" in str(exc.value).lower()
    engine.dispose()


@pytest.mark.parametrize("table", (*TENANT_IMMUTABLE, *PLATFORM_IMMUTABLE))
def test_proof_7_append_only_tables_have_no_updated_at(scratch, table):
    """A column recording a change to a row that cannot change is dead or a lie."""
    admin_url, _, _ = scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        columns = {
            r[0]
            for r in conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'mod_numbering' AND table_name = :t"
                ),
                {"t": table},
            )
        }
    assert "updated_at" not in columns
    engine.dispose()


def test_proof_7_repair_advances_names_its_period_and_leaves_evidence(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="k1",
        )
        s.commit()

        repair = advance_to_at_least(
            s,
            scope=scope,
            series_code="invoice",
            period_key="2026",
            proven_minimum=500,
            reason="ledger backfill",
            repaired_by="ops:ada",
        )
        s.commit()
        assert (repair.changed, repair.new_next_value) == (True, 501)

        # Below the current value is a no-op, and still leaves evidence that it
        # was attempted.
        again = advance_to_at_least(
            s,
            scope=scope,
            series_code="invoice",
            period_key="2026",
            proven_minimum=3,
            reason="mistake",
            repaired_by="ops:ada",
        )
        s.commit()
        assert (again.changed, again.new_next_value) == (False, 501)

        rows = s.query(SeriesRepair).order_by(SeriesRepair.repaired_at).all()
        assert [r.proven_minimum for r in rows] == [500, 3]
        assert {r.repaired_by for r in rows} == {"ops:ada"}
        assert [r.period_key for r in rows] == ["2026", "2026"]

        # The other period is untouched: repair names one counter.
        nxt = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=NEXT_YEAR,
            idempotency_key="k2",
        )
        s.commit()
    assert nxt.formatted_number == "INV-2027-000001"


def test_proof_7_a_malformed_period_key_is_refused(scratch):
    """A typo would silently create a counter nothing ever reads."""
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True)
        s.commit()
        for bad in ("*", "26", "2026-13", "2026-1", "nope"):
            with pytest.raises(NumberingError) as exc:
                advance_to_at_least(
                    s,
                    scope=scope,
                    series_code="invoice",
                    period_key=bad,
                    proven_minimum=5,
                    reason="r",
                    repaired_by="ops:ada",
                )
            assert exc.value.code.endswith("invalid_period_key")


# ── Proof 8 — both planes run the same behaviour ────────────────────────────


def test_proof_8_both_planes_produce_the_same_number_for_the_same_input(scratch):
    admin_url, user_url, platform_url = scratch
    (tenant,) = _make_tenants(admin_url, 1)

    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant))
        tenant_number = allocate(
            s,
            scope=TenantScope(tenant_id=tenant),
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="same",
        ).formatted_number
        s.commit()

    with _session(platform_url) as s:
        _configure(s, PlatformScope())
        platform_number = allocate(
            s,
            scope=PlatformScope(),
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="same",
        ).formatted_number
        s.commit()

    assert tenant_number == platform_number == "INV-000001"


def test_an_unconfigured_series_fails_closed(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s, pytest.raises(NumberingError) as exc:
        allocate(
            s,
            scope=TenantScope(tenant_id=tenant),
            series_code="typo",
            reference_date=JAN,
            idempotency_key="k",
        )
    assert exc.value.code.endswith("series_not_configured")


# ── Configuration cannot reissue a rendered number ──────────────────────────


def test_reconfiguring_a_series_that_has_allocated_is_refused(scratch):
    """The gap the value-and-period key cannot close.

    Switching an allocated series to a new period scheme would restart at the
    start value and re-render a string already issued, and the counter-value
    unique would permit it because the period differs.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="k1",
        )
        s.commit()

        with pytest.raises(NumberingError) as exc:
            _configure(s, scope, reset_policy="yearly", include_year=True)
    assert exc.value.code.endswith("unsafe_configuration_change")


def test_reconfiguring_before_any_allocation_is_allowed(scratch):
    """Sensitivity proof for the freeze: it must not refuse everything."""
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)
        _configure(s, scope, reset_policy="yearly", include_year=True, min_digits=4)
        out = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="k1",
        )
        s.commit()
    assert out.formatted_number == "INV-2026-0001"


def test_the_rendered_number_is_unique_even_if_a_transition_slips(scratch):
    """The database backstop behind the service rule.

    Written raw, as a migration or a psql session would, so the constraint is
    proven rather than the service path that avoids it.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="k1",
        )
        s.commit()

    engine = _tenant_engine(user_url, tenant)
    with engine.connect() as conn:
        with pytest.raises(DBAPIError) as exc:
            conn.execute(
                text(
                    "INSERT INTO mod_numbering.allocation_receipts "
                    "(id, tenant_id, series_code, period_key, allocated_value, "
                    " formatted_number, reference_date, idempotency_key) "
                    "VALUES (:id, :t, 'invoice', '2099', 1, 'INV-000001', "
                    " :d, 'other')"
                ),
                {"id": uuid.uuid4(), "t": tenant, "d": JAN},
            )
    assert "uq_allocation_receipts_rendered" in str(exc.value)
    engine.dispose()


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("min_digits", 0),
        ("min_digits", 19),
        ("year_digits", 3),
        ("start_value", 0),
    ],
)
def test_check_constraints_refuse_a_bad_configuration_written_directly(
    scratch, column, value
):
    """The online role can write this table, so Python validation alone is not
    enforcement."""
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant))

    engine = _tenant_engine(user_url, tenant)
    with engine.connect() as conn:
        with pytest.raises(DBAPIError) as exc:
            conn.execute(
                text(
                    # Column name is a parametrize literal, not input.
                    f"UPDATE mod_numbering.number_series SET {column} = :v "  # noqa: S608
                    "WHERE tenant_id = :t"
                ),
                {"v": value, "t": tenant},
            )
    assert "violates check constraint" in str(exc.value).lower()
    engine.dispose()


def test_a_resetting_series_must_print_its_period_at_the_database(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant))

    engine = _tenant_engine(user_url, tenant)
    with engine.connect() as conn:
        with pytest.raises(DBAPIError) as exc:
            conn.execute(
                text(
                    "UPDATE mod_numbering.number_series "
                    "SET reset_policy = 'yearly', include_year = 0 "
                    "WHERE tenant_id = :t"
                ),
                {"t": tenant},
            )
    assert "violates check constraint" in str(exc.value).lower()
    engine.dispose()


# ── Configuration and allocation linearize on the series row ────────────────


def _configure_vs_allocate(
    user_url: str, tenant: uuid.UUID, *, lock_removed: bool = False
) -> tuple[list, list]:
    """Race a reconfiguration against the series' FIRST allocation.

    Both threads open a transaction, rendezvous, then proceed. With the series
    lock exactly two serial orders are possible:

    * allocate first — the counter and receipt exist, so the later
      `configure_series` sees history and refuses;
    * configure first — the allocation reads the NEW configuration and formats
      with it.

    The state that must never occur is the torn one: the configuration commits
    AND the allocation renders from the old configuration.
    """
    barrier = threading.Barrier(2)
    results: dict[str, object] = {}
    errors: list[BaseException] = []

    def allocator() -> None:
        try:
            with _session(user_url, tenant) as s:
                s.execute(text("SELECT 1"))
                barrier.wait(timeout=15)
                out = allocate(
                    s,
                    scope=TenantScope(tenant_id=tenant),
                    series_code="invoice",
                    reference_date=JAN,
                    idempotency_key="race",
                )
                s.commit()
                results["number"] = out.formatted_number
        except BaseException as exc:
            errors.append(exc)
            with contextlib.suppress(Exception):
                barrier.abort()

    def configurer() -> None:
        try:
            with _session(user_url, tenant) as s:
                s.execute(text("SELECT 1"))
                barrier.wait(timeout=15)
                _configure(s, TenantScope(tenant_id=tenant), min_digits=3)
                results["configured"] = True
        except NumberingError as exc:
            results["configure_refused"] = exc.code
        except BaseException as exc:
            errors.append(exc)
            with contextlib.suppress(Exception):
                barrier.abort()

    threads = [threading.Thread(target=t) for t in (allocator, configurer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=40)
    return [results], errors


def test_configuration_and_first_allocation_linearize(scratch):
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant), min_digits=6)

    (results,), errors = _configure_vs_allocate(user_url, tenant)
    assert not errors, errors

    number = results.get("number")
    assert number is not None, "the allocation must complete under either order"
    if results.get("configured"):
        # Configure won the row: the allocation must have used the new width.
        assert number == "INV-001", (
            f"configuration committed but the number is {number!r} — that is a "
            "torn read of the series row"
        )
    else:
        # Allocate won: history now exists, so the configuration is refused.
        assert number == "INV-000001"
        assert results.get("configure_refused", "").endswith(
            "unsafe_configuration_change"
        )


def test_hostile_without_the_series_lock_configuration_and_allocation_tear(
    scratch, monkeypatch
):
    """Sensitivity proof for the series lock, driven rather than raced.

    A shared release barrier is not enough here: after it, either thread may
    win, and an allocation that wins legitimately causes the configuration to
    be refused. That outcome is correct, so the test would fail on it — the
    assertion could only be salvaged with an `or errors` escape that accepts
    almost anything.

    Directed events force the one interleaving that exposes the missing lock:

        allocation takes a STALE read  ->  configuration commits  ->  allocation resumes

    With the lock present that ordering cannot occur, because the
    configuration would block on the series row. With it removed the
    allocation renders from configuration that no longer exists, and the exact
    torn state is asserted — no disjunction, no error escape.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    with _session(user_url, tenant) as s:
        _configure(s, TenantScope(tenant_id=tenant), min_digits=6)

    from dotmac_numbering import service as svc

    allocation_has_read = threading.Event()
    configuration_committed = threading.Event()
    original = svc._find_series

    def unlocked_and_directed(db, scope, series_code, *, lock=False):
        # The guard under test: the FOR UPDATE is dropped.
        row = original(db, scope, series_code, lock=False)
        if threading.current_thread().name == "allocator":
            allocation_has_read.set()
            # Hold the stale read until the reconfiguration has committed.
            configuration_committed.wait(timeout=20)
        return row

    monkeypatch.setattr(svc, "_find_series", unlocked_and_directed)

    results: dict[str, object] = {}
    errors: list[BaseException] = []

    def allocator() -> None:
        try:
            with _session(user_url, tenant) as s:
                out = allocate(
                    s,
                    scope=TenantScope(tenant_id=tenant),
                    series_code="invoice",
                    reference_date=JAN,
                    idempotency_key="torn",
                )
                s.commit()
                results["number"] = out.formatted_number
        except BaseException as exc:
            errors.append(exc)
            configuration_committed.set()

    def configurer() -> None:
        try:
            assert allocation_has_read.wait(timeout=20), "allocator never read"
            with _session(user_url, tenant) as s:
                _configure(s, TenantScope(tenant_id=tenant), min_digits=3)
                results["configured"] = True
        except BaseException as exc:
            errors.append(exc)
        finally:
            configuration_committed.set()

    threads = [
        threading.Thread(target=allocator, name="allocator"),
        threading.Thread(target=configurer, name="configurer"),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=40)

    assert not errors, errors
    assert results.get("configured") is True, (
        "the reconfiguration must commit while the allocation holds its stale "
        "read — it is what makes the read stale"
    )
    assert results.get("number") == "INV-000001", (
        "with FOR UPDATE removed the allocation must render from the "
        f"superseded six-digit configuration; got {results.get('number')!r}. "
        "If this is 'INV-001' the allocation somehow saw the new value and the "
        "linearization proof is not measuring the series lock."
    )


# ── start_value is a prospective seed, never part of the identity ───────────


def test_start_value_only_seeds_periods_that_have_not_opened(scratch):
    """Three claims in one, because they are one rule.

    Raising `start_value` must leave an already-open period's counter exactly
    where it is, seed a period that has not opened yet, and — for a
    non-resetting series, whose single `*` counter is always already open —
    change nothing at all.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)

    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True, start_value=1)
        first = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="a",
        )
        s.commit()
        assert first.formatted_number == "INV-2026-000001"

        # Permitted after history: start_value is not an identity field.
        _configure(s, scope, reset_policy="yearly", include_year=True, start_value=500)

        # The OPEN period is untouched — its counter already exists.
        same_period = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=FEB,
            idempotency_key="b",
        )
        s.commit()
        assert same_period.formatted_number == "INV-2026-000002"

        # A period that has not opened yet inherits the new seed.
        future = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=NEXT_YEAR,
            idempotency_key="c",
        )
        s.commit()
        assert future.formatted_number == "INV-2027-000500"


def test_start_value_does_not_move_an_existing_non_resetting_counter(scratch):
    """The `*` counter is always already open, so nothing can reseed it."""
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)

    with _session(user_url, tenant) as s:
        _configure(s, scope, start_value=1)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="a",
        )
        s.commit()
        _configure(s, scope, start_value=9000)
        nxt = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="b",
        )
        s.commit()
    assert nxt.formatted_number == "INV-000002"


#: PostgreSQL `lock_not_available`. Raised when `lock_timeout` expires waiting
#: for a row lock — the specific, unambiguous evidence that a statement reached
#: the server and blocked there, rather than merely being slow to arrive.
_LOCK_NOT_AVAILABLE = "55P03"


def _sqlstate(exc: BaseException) -> str | None:
    return getattr(getattr(exc, "orig", None), "sqlstate", None)


def _reseed_while_a_period_opens(user_url: str, tenant: uuid.UUID) -> dict[str, object]:
    """Hold a new period open, then attempt a reseed under a short lock timeout.

    The allocation opens a period and keeps its transaction — and therefore the
    series row — until the reseed has been attempted. The reseeder sets a
    transaction-local `lock_timeout` and tries to reconfigure.

    Timing is not the observable. Either the reseeder waits on the row and
    PostgreSQL raises `lock_not_available`, or it does not wait at all. A
    thread that is merely slow produces neither, so it cannot be mistaken for
    a lock wait the way a `join(timeout=...)` check can.
    """
    scope = TenantScope(tenant_id=tenant)
    allocation_open = threading.Event()
    reseed_attempted = threading.Event()
    observed: dict[str, object] = {}
    errors: list[BaseException] = []

    def opener() -> None:
        try:
            with _session(user_url, tenant) as s:
                out = allocate(
                    s,
                    scope=scope,
                    series_code="invoice",
                    reference_date=NEXT_YEAR,
                    idempotency_key="new-period",
                )
                # Transaction still open: the series row stays held.
                allocation_open.set()
                reseed_attempted.wait(timeout=30)
                s.commit()
                observed["value"] = out.value
        except BaseException as exc:
            errors.append(exc)
            allocation_open.set()

    def reseeder() -> None:
        try:
            assert allocation_open.wait(timeout=20), "allocation never opened"
            with _session(user_url, tenant) as s:
                s.execute(text("SET LOCAL lock_timeout = '750ms'"))
                try:
                    _configure(
                        s,
                        scope,
                        reset_policy="yearly",
                        include_year=True,
                        start_value=700,
                    )
                    observed["succeeded"] = True
                except Exception as exc:
                    observed["error"] = exc
        except BaseException as exc:
            errors.append(exc)
        finally:
            reseed_attempted.set()

    threads = [threading.Thread(target=opener), threading.Thread(target=reseeder)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    observed["errors"] = errors
    return observed


def test_start_value_reconfiguration_waits_on_the_series_row(scratch):
    """The lock is observed by PostgreSQL refusing to wait any longer.

    Two earlier versions of this test were weaker. The first asserted only that
    the new period seeded from 1 or 700 — both reachable with no lock at all.
    The second asserted that a thread was still alive after a two-second join,
    which a merely-delayed thread satisfies without ever reaching the server.

    A transaction-local `lock_timeout` removes timing from the question: the
    reseeder must fail with SQLSTATE 55P03, which PostgreSQL raises only after
    actually waiting on a lock it could not take.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True, start_value=1)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="seed",
        )
        s.commit()

    observed = _reseed_while_a_period_opens(user_url, tenant)

    assert not observed["errors"], observed["errors"]
    assert "succeeded" not in observed, (
        "the reconfiguration completed while the allocation still held the "
        "series row — the series lock is not being taken"
    )
    failure = observed.get("error")
    assert failure is not None, "the reseed neither blocked nor completed"
    assert _sqlstate(failure) == _LOCK_NOT_AVAILABLE, (
        f"expected PostgreSQL {_LOCK_NOT_AVAILABLE} (lock_not_available) from "
        f"waiting on the series row; got {type(failure).__name__} with "
        f"sqlstate {_sqlstate(failure)!r}. Any other failure means the reseed "
        "did not reach the row lock, so this proves nothing about the lock."
    )

    # The period that opened first seeded from the value in force at the time.
    assert observed["value"] == 1

    # Once nothing holds the row, the same change is permitted: `start_value`
    # is a prospective seed, not part of the rendered identity.
    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True, start_value=700)

    # And it governs the next period that has not opened yet.
    with _session(user_url, tenant) as s:
        later = allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=date(2028, 3, 1),
            idempotency_key="later",
        )
        s.commit()
    assert later.value == 700


def test_hostile_without_the_series_lock_the_reseed_never_waits(scratch, monkeypatch):
    """Guard-removal companion.

    With `FOR UPDATE` dropped the reseed takes no row lock, so it completes
    while the allocation is still holding its transaction — no timeout, no
    waiting. If this ever fails, the proof above is attributing to the lock
    something the lock does not cause.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope, reset_policy="yearly", include_year=True, start_value=1)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="seed",
        )
        s.commit()

    from dotmac_numbering import service as svc

    original = svc._find_series

    def unlocked(db, scope, series_code, *, lock=False):
        return original(db, scope, series_code, lock=False)

    monkeypatch.setattr(svc, "_find_series", unlocked)

    observed = _reseed_while_a_period_opens(user_url, tenant)

    assert not observed["errors"], observed["errors"]
    assert observed.get("succeeded") is True, (
        "with the series lock removed the reconfiguration must complete while "
        "the allocation still holds its transaction; instead it failed with "
        f"{observed.get('error')!r}, so the wait in the proof above is not "
        "caused by the lock"
    )


# ── The freeze is enforced by the database, not only by the service ─────────


@pytest.mark.parametrize(
    ("column", "value"),
    [("prefix", "'XX'"), ("min_digits", "3"), ("reset_policy", "'yearly'")],
)
def test_raw_sql_cannot_change_an_identity_field_after_history(scratch, column, value):
    """`configure_series` refuses first and explains better, but the online
    roles can write this table directly, so the rule has to live in the
    database too."""
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="k1",
        )
        s.commit()

    engine = _tenant_engine(user_url, tenant)
    with engine.connect() as conn, pytest.raises(DBAPIError) as exc:
        conn.execute(
            text(
                # Column and value are parametrize literals, not input.
                f"UPDATE mod_numbering.number_series SET {column} = {value} "  # noqa: S608
                "WHERE tenant_id = :t"
            ),
            {"t": tenant},
        )
    assert "frozen" in str(exc.value).lower()
    engine.dispose()


def test_raw_sql_may_still_change_start_value_after_history(scratch):
    """Sensitivity proof for the freeze trigger: it must not refuse everything.

    `start_value` is a prospective seed, not part of the rendered identity, so
    the trigger has to let it through.
    """
    admin_url, user_url, _ = scratch
    (tenant,) = _make_tenants(admin_url, 1)
    scope = TenantScope(tenant_id=tenant)
    with _session(user_url, tenant) as s:
        _configure(s, scope)
        allocate(
            s,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key="k1",
        )
        s.commit()

    engine = _tenant_engine(user_url, tenant)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE mod_numbering.number_series SET start_value = 42 "
                "WHERE tenant_id = :t"
            ),
            {"t": tenant},
        )
    engine.dispose()

    with _session(user_url, tenant) as s:
        assert s.query(NumberSeries).one().start_value == 42


# ── The at-most-once ledger is a DECLARED and VERIFIED prerequisite ─────────
#
# `allocate` writes the kernel ledger at request time, and nothing in `nu_0001`
# creates those tables. At 0.1.0a1 that dependency was undeclared: an adopter
# running its own tenant lineage migrated this module cleanly and raised
# `UndefinedTable` on its first allocation instead
# (`docs/inventories/numbering-erp-adoption-slice.md`). The declaration is only
# worth anything if it is checked against the database, so these run the real
# verifier against the migrated catalogue, then break one observable at a time.


@contextlib.contextmanager
def _bound_prerequisites() -> Iterator[None]:
    """Install this assembly's bindings, and put back whatever was there.

    Bindings are process state. A test that installs and walks away makes the
    NEXT test's result depend on file order, which is the failure mode a
    green suite hides best.
    """
    from dotmac_kernel.prerequisites import (
        install_prerequisite_bindings,
        installed_bindings,
    )

    from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

    previous = tuple(installed_bindings())
    install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
    try:
        yield
    finally:
        install_prerequisite_bindings(previous)


@contextlib.contextmanager
def _broken(admin_url: str, statement: str) -> Iterator[object]:
    """Apply one DDL break, hand back the connection, roll it back.

    The break happens in an open transaction on the SAME connection the
    verifier reads, so the damage is visible to the check and invisible to
    everything else — no second migrated database per hostile case.
    """
    engine = create_engine(admin_url)
    conn = engine.connect()
    transaction = conn.begin()
    try:
        conn.execute(text(statement))
        yield conn
    finally:
        transaction.rollback()
        conn.close()
        engine.dispose()


def test_the_ledger_prerequisite_is_satisfied_by_the_migrated_database(
    scratch: tuple[str, str, str],
) -> None:
    admin_url, _, _ = scratch
    from dotmac_kernel.migrations.verify import require_prerequisites

    engine = create_engine(admin_url)
    with _bound_prerequisites(), engine.connect() as conn:
        require_prerequisites(conn, ("idempotency_ledger.v1",))
    engine.dispose()


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        pytest.param(
            "DROP TABLE public.idempotency_records",
            "does not exist",
            id="tenant-ledger-absent",
        ),
        pytest.param(
            "DROP TABLE public.platform_idempotency_records",
            "does not exist",
            id="platform-ledger-absent",
        ),
        pytest.param(
            "ALTER TABLE public.idempotency_records "
            "DROP CONSTRAINT uq_idempotency_records_tenant_scope_key",
            "no unique constraint",
            id="tenant-key-widened",
        ),
        pytest.param(
            "ALTER TABLE public.platform_idempotency_records "
            "DROP CONSTRAINT uq_platform_idempotency_records_scope_key",
            "no unique constraint",
            id="platform-key-widened",
        ),
        pytest.param(
            "ALTER TABLE public.idempotency_records DROP COLUMN fingerprint",
            "columns differ",
            id="fingerprint-overloaded-away",
        ),
        pytest.param(
            "ALTER TABLE public.idempotency_records NO FORCE ROW LEVEL SECURITY",
            "FORCEd row-level security",
            id="tenant-ledger-unforced",
        ),
        pytest.param(
            "ALTER TABLE public.platform_idempotency_records "
            "ENABLE ROW LEVEL SECURITY",
            "must carry no",
            id="platform-ledger-policied",
        ),
        pytest.param(
            "DROP INDEX public.ix_idempotency_records_expires_at",
            "no index on",
            id="retention-unindexed",
        ),
    ],
)
def test_the_ledger_prerequisite_refuses_a_provider_missing_one_effect(
    scratch: tuple[str, str, str], statement: str, expected: str
) -> None:
    """The sensitivity proof for every clause of the summary.

    A verifier that only checked `has_table` would pass six of these eight, and
    the two it caught are the two an adopter is least likely to get wrong. Each
    case asserts the SPECIFIC refusal text, not merely that something raised —
    a verifier failing for the wrong reason is a verifier that will pass for
    the wrong reason later.
    """
    from dotmac_kernel.migrations.verify import (
        PrerequisiteNotSatisfiedError,
        verify_idempotency_ledger,
    )

    admin_url, _, _ = scratch
    with _bound_prerequisites(), _broken(admin_url, statement) as conn:
        with pytest.raises(PrerequisiteNotSatisfiedError, match=expected):
            verify_idempotency_ledger(conn)


def test_ensure_series_never_overwrites_one_created_meanwhile(scratch):
    """Two sessions ensure the same code; the loser waits for the winner's
    insert and takes the winner's definition."""
    admin_url, _app, _platform = scratch
    (tenant_id, _) = _make_tenants(admin_url)
    scope = TenantScope(tenant_id)
    theirs = SeriesConfiguration(series_code="ensured", prefix="THEIRS")
    ours = SeriesConfiguration(series_code="ensured", prefix="OURS")
    seen: list[str] = []

    def second() -> None:
        with _session(admin_url, tenant_id) as session:
            seen.append(ensure_series(session, scope=scope, configuration=ours).prefix)
            session.commit()

    with _session(admin_url, tenant_id) as session:
        ensure_series(session, scope=scope, configuration=theirs)
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive()
        session.commit()
    thread.join(timeout=30)
    assert seen == ["THEIRS"]


# ── Numbers that are already on documents ───────────────────────────────────


@pytest.mark.parametrize("plane", ["tenant", "platform"])
def test_used_numbers_are_passed_over_recorded_and_replayed(scratch, plane):
    admin_url, user_url, platform_url = scratch
    if plane == "tenant":
        tenant = _make_tenants(admin_url)[0]
        scope, session = TenantScope(tenant), _session(user_url, tenant)
        table = "mod_numbering.series_repairs"
    else:
        scope, session = PlatformScope(), _session(platform_url)
        table = "mod_numbering.platform_series_repairs"
    on_documents = {"INV-000001", "INV-000002", "INV-000003"}
    asked: list[str] = []

    def is_used(number: str) -> bool:
        asked.append(number)
        return number in on_documents

    def take(key: str):
        return allocate(
            session,
            scope=scope,
            series_code="invoice",
            reference_date=JAN,
            idempotency_key=key,
            allocated_by="billing",
            is_used=is_used,
        )

    with session:
        _configure(session, scope)
        first = take("one")
        assert (first.formatted_number, first.value) == ("INV-000004", 4)
        asked.clear()
        again = take("one")
        assert (again.formatted_number, again.replayed) == ("INV-000004", True)
        assert asked == []
        assert take("two").formatted_number == "INV-000005"
        session.commit()
    with create_engine(admin_url).connect() as conn:
        columns = "previous_next_value, new_next_value, proven_minimum, reason"
        rows = conn.execute(
            text(f"SELECT {columns}, repaired_by FROM {table}")  # noqa: S608
        ).all()
    assert len(rows) == 1
    assert tuple(rows[0][:3]) == (1, 4, 3)
    assert "INV-000001 to INV-000003" in rows[0][3]
    assert rows[0][4] == "billing"


def test_a_large_gap_is_bounded_and_highest_used_crosses_it(scratch):
    admin_url, user_url, _ = scratch
    tenant = _make_tenants(admin_url)[0]
    scope = TenantScope(tenant)
    asked: list[str] = []

    def is_used(number: str) -> bool:
        asked.append(number)
        return int(number.rsplit("-", 1)[1]) <= 5000

    with _session(user_url, tenant) as session:
        _configure(session, scope)
        request: dict[str, object] = {
            "scope": scope,
            "series_code": "invoice",
            "reference_date": JAN,
            "idempotency_key": "gap",
            "is_used": is_used,
        }
        with pytest.raises(NumberingError) as refused:
            allocate(session, max_skips=20, **request)
        assert refused.value.code == "numbering.too_many_used_numbers"
        assert len(asked) == 21
        assert (
            preview(session, scope=scope, series_code="invoice", reference_date=JAN)
            == "INV-000001"
        )
        assert session.scalar(select(SeriesRepair.id)) is None

        asked.clear()
        periods: list[str] = []

        def highest(period_key: str) -> int:
            periods.append(period_key)
            return 5000

        # The same key is still unspent after the refusal.
        issued = allocate(session, highest_used=highest, max_skips=20, **request)
        assert (issued.value, issued.replayed) == (5001, False)
        assert asked == ["INV-000001", "INV-005001"]
        assert periods == [issued.period_key]
        session.commit()


def test_highest_used_alone_moves_on_and_a_free_counter_never_asks_it(scratch):
    admin_url, user_url, _ = scratch
    tenant = _make_tenants(admin_url)[0]
    scope = TenantScope(tenant)

    def not_asked(period_key: str) -> int:
        raise AssertionError(period_key)

    with _session(user_url, tenant) as session:
        _configure(session, scope)

        def take(key: str, **kw):
            return allocate(
                session,
                scope=scope,
                series_code="invoice",
                reference_date=JAN,
                idempotency_key=key,
                **kw,
            )

        free = take("a", is_used=lambda number: False, highest_used=not_asked)
        assert free.value == 1
        assert take("b", highest_used=40).value == 41
        # A stale highest value never moves the counter back.
        assert take("c", highest_used=3).value == 42
        assert take("d").value == 43
        with pytest.raises(NumberingError) as refused:
            take("e", highest_used=-1)
        assert refused.value.code == "numbering.invalid_highest_used"
        session.commit()


def test_two_callers_past_used_numbers_take_different_numbers(scratch):
    admin_url, user_url, _ = scratch
    tenant = _make_tenants(admin_url)[0]
    scope = TenantScope(tenant)
    with _session(user_url, tenant) as session:
        _configure(session, scope)
        session.commit()
    barrier = threading.Barrier(2)
    issued: list[int] = []
    failures: list[BaseException] = []

    def is_used(number: str) -> bool:
        return int(number.rsplit("-", 1)[1]) <= 25

    def worker(key: str) -> None:
        try:
            with _session(user_url, tenant) as session:
                session.execute(text("SELECT 1"))
                barrier.wait(timeout=30)
                result = allocate(
                    session,
                    scope=scope,
                    series_code="invoice",
                    reference_date=JAN,
                    idempotency_key=key,
                    is_used=is_used,
                )
                session.commit()
                issued.append(result.value)
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=worker, args=(k,)) for k in ("x", "y")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not failures, failures
    assert sorted(issued) == [26, 27]


@pytest.mark.parametrize("plane", ["tenant", "platform"])
def test_year_and_month_together_freezes_once_a_number_is_given(scratch, plane) -> None:
    admin_url, app_url, platform_url = scratch
    if plane == "tenant":
        tenant, _ = _make_tenants(admin_url)
        scope, url = TenantScope(tenant), app_url
    else:
        scope, url = PlatformScope(), platform_url
    engine = (
        _tenant_engine(url, scope.tenant_id)
        if plane == "tenant"
        else create_engine(url)
    )

    base = {
        "series_code": "expense",
        "prefix": "EXP",
        "min_digits": 4,
        "include_year": True,
        "include_month": True,
        "reset_policy": "monthly",
    }
    joined = SeriesConfiguration(**base, join_year_month=True)
    flip = text(
        "UPDATE mod_numbering.number_series SET join_year_month = 0"
        if plane == "tenant"
        else "UPDATE mod_numbering.platform_number_series SET join_year_month = 0"
    )
    with Session(engine) as db:
        configure_series(db, scope=scope, configuration=SeriesConfiguration(**base))
        # Unused: the setting may still change.
        configure_series(db, scope=scope, configuration=joined)
        given = allocate(
            db,
            scope=scope,
            series_code="expense",
            reference_date=date(2026, 12, 4),
            idempotency_key="one",
        ).formatted_number
        assert given == "EXP-202612-0001"
        with pytest.raises(NumberingError):
            configure_series(db, scope=scope, configuration=SeriesConfiguration(**base))
        with pytest.raises(DBAPIError, match="frozen"), db.begin_nested():
            db.execute(flip)
    engine.dispose()


# ── Numbers already on documents, asked in blocks ───────────────────────────

_USED = text(
    "SELECT DISTINCT (regexp_match(number, :pattern))[1]::bigint AS value "
    "FROM public.app_documents "
    "WHERE starts_with(number, :head) AND number ~ :pattern "
    "AND (regexp_match(number, :pattern))[1]::bigint >= :start "
    "ORDER BY value LIMIT :limit"
)


def _documents(series_code: str, **kwargs) -> DocumentNumbers:
    """An application's declaration over one made-up document table."""

    def used_values(db, scope, query):
        return list(
            db.scalars(
                _USED,
                {
                    "pattern": query.pattern,
                    "head": query.head,
                    "start": query.start,
                    "limit": query.limit,
                },
            )
        )

    def numbers(db, scope, head):
        return db.scalars(
            text(
                "SELECT number FROM public.app_documents "
                "WHERE starts_with(number, :head)"
            ),
            {"head": head},
        )

    return DocumentNumbers(series_code, used_values, numbers, **kwargs)


def _document_table(admin_url: str, numbers: list[str]) -> None:
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE public.app_documents (number text NOT NULL)"))
        conn.execute(text("GRANT SELECT, INSERT ON public.app_documents TO app_user"))
        conn.execute(
            text("INSERT INTO public.app_documents (number) VALUES (:n)"),
            [{"n": number} for number in numbers],
        )
    engine.dispose()


def _take(db: Session, scope, documents, *, key: str, on: date = JAN) -> str:
    return allocate(
        db,
        scope=scope,
        series_code=documents.series_code,
        reference_date=on,
        idempotency_key=key,
        documents=documents,
    ).formatted_number


def test_a_block_of_1500_used_numbers_is_passed_and_preview_says_the_same(
    scratch,
) -> None:
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    _document_table(admin_url, [f"PROJ-{n:04d}" for n in range(1, 1501)])
    documents = _documents("project")
    engine = _tenant_engine(app_url, tenant)
    with Session(engine) as db:
        configure_series(
            db,
            scope=scope,
            configuration=SeriesConfiguration("project", prefix="PROJ", min_digits=4),
        )
        db.commit()

        shown = preview(
            db,
            scope=scope,
            series_code="project",
            reference_date=JAN,
            documents=documents,
        )
        assert shown == "PROJ-1501"
        assert not db.new and not db.dirty
        for table in ("series_counters", "allocation_receipts", "series_repairs"):
            count = f"SELECT count(*) FROM mod_numbering.{table}"  # noqa: S608
            assert db.scalar(text(count)) == 0

        assert _take(db, scope, documents, key="one") == shown
        [repair] = db.scalars(select(SeriesRepair))
        assert (repair.previous_next_value, repair.new_next_value) == (1, 1501)
        assert "1500 already on documents" in repair.reason
        db.commit()
    engine.dispose()


def test_the_first_gap_is_taken_and_one_high_number_causes_no_jump(scratch) -> None:
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    _document_table(
        admin_url,
        [
            "EXP-202601-0001",
            "EXP-202601-0002",
            "EXP-202601-0004",
            "EXP-202601-900000",
            "EXP-202512-0003",
            "EXP-202601-abc",
        ],
    )
    # A series that does not exist yet answers from the declared default.
    documents = _documents(
        "expense",
        default=SeriesConfiguration(
            "expense",
            prefix="EXP",
            min_digits=4,
            include_year=True,
            include_month=True,
            join_year_month=True,
            reset_policy="monthly",
        ),
    )
    engine = _tenant_engine(app_url, tenant)
    with Session(engine) as db:

        def shown() -> str:
            return preview(
                db,
                scope=scope,
                series_code="expense",
                reference_date=JAN,
                documents=documents,
            )

        assert shown() == "EXP-202601-0003"
        ensure_series(db, scope=scope, configuration=documents.default)
        assert _take(db, scope, documents, key="a") == "EXP-202601-0003"
        assert shown() == "EXP-202601-0005"
        assert _take(db, scope, documents, key="b") == "EXP-202601-0005"
        # is_used still has its say after the declaration has had its own.
        taken = allocate(
            db,
            scope=scope,
            series_code="expense",
            reference_date=JAN,
            idempotency_key="c",
            documents=documents,
            is_used=lambda number: number.endswith("0006"),
        )
        assert taken.formatted_number == "EXP-202601-0007"
    engine.dispose()


def test_two_allocations_at_once_pass_a_block_and_get_two_numbers(scratch) -> None:
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    _document_table(admin_url, [f"PROJ-{n:04d}" for n in range(1, 1501)])
    documents = _documents("project")
    engine = _tenant_engine(app_url, tenant)
    with Session(engine) as db:
        configure_series(
            db,
            scope=scope,
            configuration=SeriesConfiguration("project", prefix="PROJ", min_digits=4),
        )
        db.commit()

    barrier = threading.Barrier(2)
    given: list[str] = []
    errors: list[BaseException] = []

    def one(key: str) -> None:
        try:
            with Session(engine) as db:
                barrier.wait(timeout=30)
                number = _take(db, scope, documents, key=key)
                db.execute(
                    text("INSERT INTO public.app_documents (number) VALUES (:n)"),
                    {"n": number},
                )
                db.commit()
                given.append(number)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=one, args=(key,)) for key in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    engine.dispose()

    assert not errors, errors
    assert sorted(given) == ["PROJ-1501", "PROJ-1502"]


def _by_text(series_code: str, **kwargs) -> DocumentNumbers:
    """``_documents``, also answering which exact numbers are on a document."""

    def taken(db, scope, numbers):
        return db.scalars(
            text("SELECT number FROM public.app_documents WHERE number = ANY(:n)"),
            {"n": list(numbers)},
        )

    return replace(_documents(series_code, **kwargs), taken=taken)


def _never_asked(*args):
    raise AssertionError("asked the wrong way for this format")


@pytest.mark.parametrize(
    "format_",
    [
        {"min_digits": 4},
        {"min_digits": 5, "suffix": "NG"},
        {"min_digits": 4, "include_year": True, "reset_policy": "yearly"},
        {
            "min_digits": 4,
            "include_year": True,
            "include_month": True,
            "join_year_month": True,
            "reset_policy": "monthly",
        },
    ],
    ids=["running", "suffix", "yearly", "monthly"],
)
def test_asked_by_text_the_numbers_are_the_same(scratch, format_) -> None:
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    series = SeriesConfiguration("project", prefix="PROJ", **format_)
    # A gap, wider spellings, a long run and one value far ahead.
    stored = [
        format_number(
            replace(series, min_digits=series.min_digits + value % 3),
            value=value,
            reference_date=JAN,
        )
        for value in [1, 2, *range(4, 1300), 999_999]
    ]
    _document_table(admin_url, stored)
    before = _documents("project")
    after = replace(_by_text("project"), used_values=_never_asked)
    engine = _tenant_engine(app_url, tenant)
    with Session(engine) as db:
        configure_series(db, scope=scope, configuration=series)
        db.commit()

        def give(documents) -> list[str]:
            given = [_take(db, scope, documents, key=f"k{index}") for index in range(3)]
            db.rollback()
            return given

        expected = give(before)
        assert give(after) == expected
        assert [
            preview(
                db,
                scope=scope,
                series_code="project",
                reference_date=JAN,
                documents=documents,
            )
            for documents in (before, after)
        ] == [expected[0], expected[0]]
    engine.dispose()


def test_a_year_that_does_not_restart_the_counter_is_read_as_before(scratch) -> None:
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    _document_table(admin_url, ["PROJ-2019-0001", "PROJ-2206-0002"])
    documents = replace(_documents("project"), taken=_never_asked)
    with _session(app_url, tenant) as db:
        configure_series(
            db,
            scope=scope,
            configuration=SeriesConfiguration(
                "project", prefix="PROJ", min_digits=4, include_year=True
            ),
        )
        assert _take(db, scope, documents, key="a") == "PROJ-2026-0003"


def test_two_allocations_at_once_asked_by_text_get_two_numbers(scratch) -> None:
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    _document_table(admin_url, [f"PROJ-{n:04d}" for n in range(1, 1501)])
    documents = _by_text("project")
    engine = _tenant_engine(app_url, tenant)
    with Session(engine) as db:
        configure_series(
            db,
            scope=scope,
            configuration=SeriesConfiguration("project", prefix="PROJ", min_digits=4),
        )
        db.commit()

    barrier = threading.Barrier(2)
    given: list[str] = []
    errors: list[BaseException] = []

    def some(name: str) -> None:
        try:
            barrier.wait(timeout=30)
            for index in range(20):
                with Session(engine) as db:
                    number = _take(db, scope, documents, key=f"{name}{index}")
                    db.execute(
                        text("INSERT INTO public.app_documents (number) VALUES (:n)"),
                        {"n": number},
                    )
                    db.commit()
                    given.append(number)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=some, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    engine.dispose()

    assert not errors, errors
    assert sorted(given) == [f"PROJ-{n}" for n in range(1501, 1541)]


def test_the_report_lists_duplicates_and_unreadable_numbers_and_reads_only(
    scratch,
) -> None:
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    _document_table(
        admin_url,
        [
            "INV-0001",
            "INV-00001",
            "INV-0002",
            "INV-0002",
            "INV-0003",
            "INV-7",
            "INV-old",
            "CN-0001",
        ],
    )
    documents = _documents(
        "invoice", default=SeriesConfiguration("invoice", prefix="INV", min_digits=4)
    )
    engine = _tenant_engine(app_url, tenant)
    with Session(engine) as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        found = numbering_findings(db, scope=scope, documents=[documents])

    assert [(f.kind, f.period_key, f.numbers) for f in found] == [
        ("duplicate", "*", ("INV-00001", "INV-0001")),
        ("duplicate", "*", ("INV-0002", "INV-0002")),
        ("unreadable", "", ("INV-7", "INV-old")),
    ]
    engine.dispose()


def test_with_is_used_the_documents_are_asked_only_past_a_used_number(scratch):
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    asked: list[int] = []
    on_documents = [2, 3, 4]

    def used_values(db, scope, query):
        asked.append(query.start)
        return [v for v in on_documents if v >= query.start][: query.limit]

    documents = DocumentNumbers("quote", used_values, lambda *a: [])
    with _session(app_url, tenant) as db:
        configure_series(
            db, scope=scope, configuration=SeriesConfiguration("quote", prefix="Q")
        )

        def take(key):
            return allocate(
                db,
                scope=scope,
                series_code="quote",
                reference_date=JAN,
                idempotency_key=key,
                documents=documents,
                is_used=lambda n: int(n.rsplit("-", 1)[1]) in on_documents,
            ).formatted_number

        first = take("a")
        assert first.endswith("000001") and asked == []
        assert take("b").endswith("000005") and asked == [2]


@pytest.mark.parametrize(
    "answer",
    [[3, 2], [2, 2], [1, 3]],
    ids=["descending", "repeated", "below-start"],
)
def test_an_answer_that_is_not_what_was_asked_is_refused(scratch, answer):
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    documents = DocumentNumbers("quote", lambda *a: answer, lambda *a: [])
    with _session(app_url, tenant) as db:
        configure_series(
            db,
            scope=scope,
            configuration=SeriesConfiguration("quote", prefix="Q", start_value=2),
        )
        with pytest.raises(NumberingError) as refused:
            _take(db, scope, documents, key="a")
        assert refused.value.code == "numbering.unusable_document_answer"


def test_a_limit_ignored_by_the_app_is_refused(scratch):
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    documents = DocumentNumbers("quote", lambda *a: list(range(1, 3001)), lambda *a: [])
    with _session(app_url, tenant) as db:
        configure_series(
            db, scope=scope, configuration=SeriesConfiguration("quote", prefix="Q")
        )
        with pytest.raises(NumberingError) as refused:
            _take(db, scope, documents, key="a")
        assert refused.value.code == "numbering.unusable_document_answer"


def test_the_findings_name_a_missing_series_and_go_on(scratch):
    admin_url, app_url, _ = scratch
    tenant, _ = _make_tenants(admin_url)
    scope = TenantScope(tenant)
    missing = DocumentNumbers("absent", lambda *a: [], lambda *a: [])
    present = DocumentNumbers("quote", lambda *a: [], lambda *a: ["Q-x"])
    with _session(app_url, tenant) as db:
        configure_series(
            db, scope=scope, configuration=SeriesConfiguration("quote", prefix="Q")
        )
        found = numbering_findings(db, scope=scope, documents=[missing, present])
    assert [(f.series_code, f.kind) for f in found] == [
        ("absent", "not_configured"),
        ("quote", "unreadable"),
    ]

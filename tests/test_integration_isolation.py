"""`mod_intg` composed and audited against a REAL Postgres, in a scratch database.

Why a scratch database rather than the reference assembly: `dotmac-integration`
is composed by the separate `dotmac_integrator` deployment, NOT by this
repository's runtime (ADR-0024 §§ 6-7). Adding it to `app/assembly.py` or the
shipped `alembic.ini` merely to get CI coverage would contradict the deployment
boundary the module exists to establish — every starter deployment would grow a
`mod_intg` schema it never uses.

So this follows the optional-module pattern `test_files_isolation.py` and
`test_imports_isolation.py` already use: create a throwaway database, compose
the kernel lineage plus the `ig` lineage in a temporary Alembic configuration,
migrate as `app_admin`, and audit.

**Without this file a normal CI push exercises neither `ig_0001` nor
`ig_0002`**, because neither lineage is part of the Starter composition. The
migrations would first run in production.

## What is proved here that a unit test cannot

* the two lineages actually compose and apply, in order;
* the live schema holds EXACTLY the tables the manifest declares — read from
  `module.platform_tables`, never a second hand-written list that can drift;
* the full platform-plane catalog contract: no `tenant_id`, no RLS, and
  `app_user` REVOKEd across all seven privileges and their column-level forms;
* the concurrency claims are real. The unit tests drive them through SQLite,
  which cannot demonstrate that two sessions racing one row produce one winner.
"""

from __future__ import annotations

import contextlib
import os
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError, OperationalError

from tests.record_app_key import record_app_key

REPO_ROOT = Path(__file__).resolve().parents[1]
KERNEL_VERSIONS = (
    REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)
INTEGRATION_VERSIONS = (
    REPO_ROOT / "packages/dotmac-integration/src/dotmac_integration/migrations/versions"
)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — the composition proof needs Postgres")
    return url


def _url_for(base: str, name: str, user: str | None = None) -> str:
    from sqlalchemy.engine import make_url

    url = make_url(base).set(database=name)
    if user:
        url = url.set(username=user, password=user)
    return url.render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def migrated_scratch() -> Iterator[tuple[str, str]]:
    """A throwaway database holding kernel + `ig`, migrated as `app_admin`."""
    superuser = _superuser_url()
    name = f"intg_compose_{uuid.uuid4().hex[:12]}"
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

    admin_url = _url_for(superuser, name, user="app_admin")
    try:
        from alembic.config import Config

        from alembic import command

        # A TEMPORARY composition. The shipped alembic.ini is untouched, because
        # this repository does not deploy the Integrator.
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations", f"{KERNEL_VERSIONS} {INTEGRATION_VERSIONS}"
        )
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(cfg, "heads")
        recorder = create_engine(_url_for(superuser, name))
        record_app_key(recorder)
        recorder.dispose()
        yield admin_url, _url_for(superuser, name, user="app_user")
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


# ── Composition ─────────────────────────────────────────────────────────────


def test_the_live_schema_holds_exactly_what_the_manifest_declares(
    migrated_scratch: tuple[str, str],
) -> None:
    """Read from `module.platform_tables`, never a second list.

    A hand-written expected set in this file would be a duplicate of the
    manifest that drifts from it — and it would pass while the manifest and the
    database disagreed, which is the one thing this test exists to catch.
    """
    from dotmac_integration import module

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        live = {
            row[0]
            for row in conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'mod_intg'")
            )
        }
    engine.dispose()

    # NOT vacuous: an empty manifest and an empty schema would satisfy the
    # equality above while proving nothing ran. The count is asserted against
    # the declaration's own length, so adding a table does not edit this test,
    # but a manifest that declares NOTHING fails it.
    assert live, "mod_intg holds no table — the ig lineage did not apply"
    assert len(module.platform_tables) == len(set(module.platform_tables)) >= 9
    assert live == set(module.platform_tables) | set(module.tables)
    assert not set(module.platform_tables) & set(module.tables)


def test_the_module_registers_and_claims_only_its_own_schema(
    migrated_scratch: tuple[str, str],
) -> None:
    """Registration is the first thing a kernel below the floor breaks.

    `from_manifests` raises `UnallocatedNamespaceError` without the ledger row,
    so this fails loudly on a kernel predating the allocation rather than
    surfacing as a confusing migration error later.
    """
    from dotmac_integration import module
    from dotmac_kernel.migrations.catalog import audited_schemas
    from dotmac_kernel.namespaces import NamespaceRegistry

    registry = NamespaceRegistry.from_manifests([module])
    assert set(audited_schemas(registry)) == {"mod_intg"}
    assert module.platform_tables, "a platform-only module with no platform table"


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        # The platform runtime role must REACH the plane: a table grant is
        # ineffective without schema USAGE, so a plane nobody can read is broken
        # even when every prohibition passes.
        ("platform_api", True),
        # The application role reaches the schema for its organisation tables
        # (`ig_0022`); it still holds nothing on any platform table, which
        # `test_app_user_holds_nothing_on_any_table` asserts.
        ("app_user", True),
    ],
)
def test_schema_usage_follows_reachability(
    migrated_scratch: tuple[str, str], role: str, expected: bool
) -> None:
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        held = conn.execute(
            text("SELECT has_schema_privilege(CAST(:r AS text), 'mod_intg', 'USAGE')"),
            {"r": role},
        ).scalar_one()
    engine.dispose()
    assert held is expected, (
        f"{role} {'lacks' if expected else 'holds'} USAGE on mod_intg — "
        "USAGE belongs to the role that must reach the plane, and only to it"
    )


def test_the_audit_actually_bites_on_this_schema(
    migrated_scratch: tuple[str, str],
) -> None:
    """The sensitivity proof for the clean audit above (ADR-0018).

    `audit_live_schemas` returning no violations is only evidence if it CAN
    return one here. A detector that silently skipped `mod_intg` — a bad schema
    filter, a plane misread as tenant-only, an exception swallowed — would look
    exactly like a passing contract.

    So a violation is manufactured against the live schema and the audit is made
    to report it. Rolled back inside the transaction it was granted in, because
    the scratch database is module-scoped and shared with the canaries below.
    """
    from dotmac_integration import module
    from dotmac_kernel.migrations.catalog import audit_live_schemas
    from dotmac_kernel.namespaces import NamespaceRegistry

    registry = NamespaceRegistry.from_manifests([module])
    victim = sorted(module.platform_tables)[0]

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.execute(text(f'GRANT SELECT ON mod_intg."{victim}" TO app_user'))
            violations = audit_live_schemas(conn, registry)
        finally:
            transaction.rollback()

        assert violations, (
            "app_user was granted SELECT on a platform table and the audit "
            "reported nothing — the clean run above proves nothing"
        )
        assert any(victim in v for v in violations)

        # and the rollback restored the contract, so the shared database is not
        # left poisoned for every test that runs after this one
        assert not audit_live_schemas(conn, registry)
    engine.dispose()


def test_the_platform_plane_catalog_contract_holds(
    migrated_scratch: tuple[str, str],
) -> None:
    """The kernel's own audit, run over the real schema.

    `audit_live_schemas` is what enforces ADR-0023's platform contract: no
    tenant column, no RLS, and `app_user` holding nothing. Running the module's
    registry through it is the whole point of composing a real database.
    """
    from dotmac_integration import module
    from dotmac_kernel.migrations.catalog import audit_live_schemas, audited_schemas
    from dotmac_kernel.namespaces import NamespaceRegistry

    registry = NamespaceRegistry.from_manifests([module])
    assert "mod_intg" in audited_schemas(registry)

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        violations = audit_live_schemas(conn, registry)
    engine.dispose()

    assert not violations, "platform-plane violations:\n" + "\n".join(violations)


@pytest.mark.parametrize(
    "privilege",
    ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"],
)
def test_app_user_holds_nothing_on_any_table(
    migrated_scratch: tuple[str, str], privilege: str
) -> None:
    """On this plane the REVOKE is the isolation, so it is checked directly and
    across ALL SEVEN privileges — a DML-only check would pass a table
    `app_user` could still TRUNCATE."""
    from dotmac_integration import module

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        for table in module.platform_tables:
            held = conn.execute(
                text(
                    "SELECT has_table_privilege('app_user', "
                    "  format('mod_intg.%I', CAST(:t AS text)), "
                    "  CAST(:p AS text))"
                ),
                {"t": table, "p": privilege},
            ).scalar_one()
            assert not held, f"app_user holds {privilege} on mod_intg.{table}"
    engine.dispose()


# ── Live concurrency canaries ───────────────────────────────────────────────
#
# SQLite cannot demonstrate that two sessions racing one row produce exactly one
# winner. These do, against the mechanism that actually ships.


def _installation_and_binding(conn, request=None) -> tuple[uuid.UUID, uuid.UUID]:  # type: ignore[no-untyped-def]
    """A distinctly-named installation per call.

    The scratch database is MODULE-scoped and stays that way: sharing it is what
    exposed `uq_connector_installations_key_name` doing its job when three
    canaries reused one name. The constraint is right; the factory was wrong.

    Deliberately NOT fixed by relaxing the constraint, truncating between tests,
    or making the database function-scoped — each of those hides the collision
    rather than removing the reason for it, and the last would also throw away
    the shared-state coverage that found it.

    The name carries the TEST NODE plus a random suffix: the node makes a
    failure traceable to the test that created the row, and the suffix keeps
    repeated calls inside one test distinct.
    """
    node = "shared"
    if request is not None:
        node = re.sub(r"[^a-z0-9]+", "-", request.node.name.lower()).strip("-")[:80]
    installation_id, binding_id = uuid.uuid4(), uuid.uuid4()
    unique_name = f"{node}-{uuid.uuid4().hex[:8]}"
    conn.execute(
        text(
            "INSERT INTO mod_intg.connector_installations ("
            "id, connector_key, connector_version, spi_range, manifest_digest, "
            "name, environment, state) VALUES ("
            ":id, 'fake', '1.0.0', '>=1.0,<2.0', :digest, :name, "
            "'production', 'enabled')"
        ),
        {"id": installation_id, "digest": "d" * 64, "name": unique_name},
    )
    conn.execute(
        text(
            "INSERT INTO mod_intg.capability_bindings ("
            "id, installation_id, capability_id, state) VALUES ("
            ":id, :installation, 'conformance.echo.v1', 'enabled')"
        ),
        {"id": binding_id, "installation": installation_id},
    )
    return installation_id, binding_id


#: The one capability every fixture here binds. Synthetic, and declared below
#: so the ADR-0024 § 10.4 payload gates on `enqueue_delivery` and `record_batch`
#: can resolve it — those seams ask the INSTALLED registry what the capability
#: means, and `capability_registry()` fails closed when nothing was installed.
#: This canary proves Postgres concurrency and platform-plane grants, so the
#: contract is in an explicit `SchemaGrace` rather than carrying a schema it
#: never exercises.
_CANARY_CAPABILITY = "conformance.echo.v1"


@pytest.fixture(autouse=True)
def _installed_capability_registry() -> Iterator[None]:
    from datetime import date

    from dotmac_integration import (
        CapabilityContract,
        CapabilityOwner,
        CapabilityRegistry,
        SchemaGrace,
        install_capability_registry,
    )
    from dotmac_integration.capability_registry import _reset_capability_registry

    install_capability_registry(
        CapabilityRegistry.from_declarations(
            [
                CapabilityContract(
                    capability_id=_CANARY_CAPABILITY,
                    owner=CapabilityOwner(application="testlab", module="fixtures"),
                    summary="the synthetic contract this isolation canary binds",
                    schema_grace=SchemaGrace(
                        reason=(
                            "an isolation canary that proves grants and "
                            "concurrency, not payload shape"
                        ),
                        retire_after=date(2099, 12, 31),
                        tracked_by="tests/test_integration_isolation.py",
                    ),
                )
            ]
        )
    )
    yield
    # Removed again: the installed registry is a module global, and leaving one
    # behind would silently supply a vocabulary to every later test file.
    _reset_capability_registry()


def test_inbox_deduplication_is_enforced_by_the_database(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Two workers racing one redelivery is the NORMAL case, not the edge case,
    so the constraint must be in the database rather than in a service."""
    from sqlalchemy.exc import IntegrityError

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        _, binding_id = _installation_and_binding(conn, request)
        installation_id = conn.execute(
            text(
                "SELECT installation_id FROM mod_intg.capability_bindings WHERE id=:b"
            ),
            {"b": binding_id},
        ).scalar_one()

        insert = text(
            "INSERT INTO mod_intg.inbox_receipts ("
            "id, installation_id, capability_binding_id, provider_event_id, "
            "event_type, payload_digest, state) VALUES ("
            ":id, :inst, :binding, 'evt_1', 'e', :digest, 'verified')"
        )
        conn.execute(
            insert,
            {
                "id": uuid.uuid4(),
                "inst": installation_id,
                "binding": binding_id,
                "digest": "a" * 64,
            },
        )
        with pytest.raises(IntegrityError):
            conn.execute(
                insert,
                {
                    "id": uuid.uuid4(),
                    "inst": installation_id,
                    "binding": binding_id,
                    "digest": "a" * 64,
                },
            )
    engine.dispose()


def test_only_one_session_can_claim_a_delivery(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The lease, proved as a race rather than asserted.

    Two sessions issue the same conditional UPDATE; exactly one must report a
    row. If both did, two dispatchers would call the provider with one payload.
    """
    admin_url, _ = migrated_scratch
    setup = create_engine(admin_url)
    delivery_id = uuid.uuid4()
    with setup.begin() as conn:
        installation_id, binding_id = _installation_and_binding(conn, request)
        conn.execute(
            text(
                "INSERT INTO mod_intg.delivery_attempts ("
                "id, installation_id, capability_binding_id, event_type, "
                "idempotency_key, payload_digest, state) VALUES ("
                ":id, :inst, :binding, 'e', 'k1', :digest, 'pending')"
            ),
            {
                "id": delivery_id,
                "inst": installation_id,
                "binding": binding_id,
                "digest": "c" * 64,
            },
        )
    setup.dispose()

    claim = text(
        "UPDATE mod_intg.delivery_attempts SET state='in_flight', "
        "attempt_count = attempt_count + 1, "
        "leased_until = now() + interval '300 seconds' "
        "WHERE id = :id AND state NOT IN "
        "('delivered','dead_letter','reconciliation_required') "
        "AND (leased_until IS NULL OR leased_until < now())"
    )
    first, second = create_engine(admin_url), create_engine(admin_url)
    with first.begin() as a:
        won = a.execute(claim, {"id": delivery_id}).rowcount
    with second.begin() as b:
        lost = b.execute(claim, {"id": delivery_id}).rowcount
    first.dispose()
    second.dispose()

    assert (won, lost) == (1, 0)


def test_only_one_session_can_advance_a_checkpoint(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The optimistic version, proved as a race.

    Without it the slower writer wins and the window between the two cursors is
    never polled again — a silent gap, not a visible failure.
    """
    admin_url, _ = migrated_scratch
    setup = create_engine(admin_url)
    checkpoint_id = uuid.uuid4()
    with setup.begin() as conn:
        _, binding_id = _installation_and_binding(conn, request)
        conn.execute(
            text(
                "INSERT INTO mod_intg.polling_checkpoints ("
                "id, capability_binding_id, job_key, version) VALUES ("
                ":id, :binding, 'live_tail', 1)"
            ),
            {"id": checkpoint_id, "binding": binding_id},
        )
    setup.dispose()

    advance = text(
        "UPDATE mod_intg.polling_checkpoints SET version = version + 1, "
        "advanced_at = now() WHERE id = :id AND version = 1"
    )
    first, second = create_engine(admin_url), create_engine(admin_url)
    with first.begin() as a:
        won = a.execute(advance, {"id": checkpoint_id}).rowcount
    with second.begin() as b:
        lost = b.execute(advance, {"id": checkpoint_id}).rowcount
    first.dispose()
    second.dispose()

    assert (won, lost) == (1, 0)


def test_two_concurrent_checkpoint_declarations_converge_on_one_row(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The declaration lifecycle contains its SELECT-then-INSERT race."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from dotmac_integration import (
        CapabilityBinding,
        ConnectorInstallation,
        ConnectorRegistry,
        ensure_polling_checkpoint,
    )
    from dotmac_integration.conformance import FAKE_CAPABILITY, fake_plugin
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_scratch
    plugin = fake_plugin()
    registry = ConnectorRegistry((plugin,))
    installation_id, binding_id = uuid.uuid4(), uuid.uuid4()
    setup = create_engine(admin_url)
    with Session(setup) as db:
        db.add(
            ConnectorInstallation(
                id=installation_id,
                connector_key=plugin.manifest.connector_key,
                connector_version=plugin.manifest.version,
                spi_range=str(plugin.manifest.spi_range),
                manifest_digest=plugin.manifest.digest,
                name=f"{request.node.name}-{uuid.uuid4().hex[:8]}",
                state="enabled",
            )
        )
        db.flush()
        db.add(
            CapabilityBinding(
                id=binding_id,
                installation_id=installation_id,
                capability_id=FAKE_CAPABILITY,
                state="enabled",
            )
        )
        db.commit()
    setup.dispose()

    engine = create_engine(admin_url)
    rendezvous = threading.Barrier(2, timeout=20.0)

    def synchronize_first_checkpoint_read(  # type: ignore[no-untyped-def]
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            "FROM mod_intg.polling_checkpoints" in statement
            and "job_key" in statement
            and not conn.info.get("checkpoint_declaration_synchronized")
        ):
            conn.info["checkpoint_declaration_synchronized"] = True
            rendezvous.wait()

    event.listen(engine, "before_cursor_execute", synchronize_first_checkpoint_read)

    def declare():  # type: ignore[no-untyped-def]
        with Session(engine) as db:
            result = ensure_polling_checkpoint(
                db,
                capability_binding_id=binding_id,
                job_key="concurrent-live-tail",
                initial_cursor="origin",
                registry=registry,
            )
            db.commit()
            return result

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = (pool.submit(declare), pool.submit(declare))
            results = tuple(future.result(timeout=20.0) for future in futures)
    finally:
        event.remove(engine, "before_cursor_execute", synchronize_first_checkpoint_read)

    assert sorted(result.created for result in results) == [False, True]
    assert len({result.checkpoint.id for result in results}) == 1
    with engine.connect() as conn:
        surviving = conn.execute(
            text(
                "SELECT count(*) FROM mod_intg.polling_checkpoints "
                "WHERE capability_binding_id = :binding AND job_key = :job_key"
            ),
            {"binding": binding_id, "job_key": "concurrent-live-tail"},
        ).scalar_one()
    engine.dispose()
    assert surviving == 1


def test_only_one_session_can_settle_a_delivery(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The settlement race, proved with two real sessions.

    The reviewed implementation read the row, compared in Python, then wrote —
    leaving a window in which a takeover lands between the read and the write
    and the loser overwrites the winner's outcome. Two outcomes for one attempt,
    with nothing recording which actually ran.

    Both sessions here issue the guarded UPDATE for the SAME claimed attempt.
    Exactly one must report a row; the loser must change nothing.
    """
    admin_url, _ = migrated_scratch
    setup = create_engine(admin_url)
    delivery_id = uuid.uuid4()
    with setup.begin() as conn:
        installation_id, binding_id = _installation_and_binding(conn, request)
        conn.execute(
            text(
                "INSERT INTO mod_intg.delivery_attempts ("
                "id, installation_id, capability_binding_id, event_type, "
                "idempotency_key, payload_digest, state, attempt_count, "
                "leased_until) VALUES ("
                ":id, :inst, :binding, 'e', 'settle-race', :digest, 'in_flight', "
                "1, now() + interval '300 seconds')"
            ),
            {
                "id": delivery_id,
                "inst": installation_id,
                "binding": binding_id,
                "digest": "e" * 64,
            },
        )
    setup.dispose()

    # The guard settle() issues: state, attempt number and a live lease.
    settle_sql = text(
        "UPDATE mod_intg.delivery_attempts SET state = :state, "
        "leased_until = NULL, delivered_at = now() "
        "WHERE id = :id AND state = 'in_flight' AND attempt_count = 1 "
        "AND leased_until IS NOT NULL AND leased_until >= now()"
    )
    first, second = create_engine(admin_url), create_engine(admin_url)
    with first.begin() as a:
        won = a.execute(settle_sql, {"id": delivery_id, "state": "delivered"}).rowcount
    with second.begin() as b:
        lost = b.execute(
            settle_sql, {"id": delivery_id, "state": "dead_letter"}
        ).rowcount
    first.dispose()
    second.dispose()

    assert (won, lost) == (1, 0)

    check = create_engine(admin_url)
    with check.connect() as conn:
        state = conn.execute(
            text("SELECT state FROM mod_intg.delivery_attempts WHERE id = :id"),
            {"id": delivery_id},
        ).scalar_one()
    check.dispose()
    assert state == "delivered", "the loser overwrote the winner's outcome"


def test_a_delivery_scheduled_for_the_future_is_not_claimable(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Backoff, enforced by the claim predicate against a real clock.

    Without the `next_attempt_at` guard the public dispatch seam claims work the
    engine deliberately deferred, and a failing provider is hammered instead of
    backed off.
    """
    admin_url, _ = migrated_scratch
    setup = create_engine(admin_url)
    delivery_id = uuid.uuid4()
    with setup.begin() as conn:
        installation_id, binding_id = _installation_and_binding(conn, request)
        conn.execute(
            text(
                "INSERT INTO mod_intg.delivery_attempts ("
                "id, installation_id, capability_binding_id, event_type, "
                "idempotency_key, payload_digest, state, next_attempt_at) VALUES ("
                ":id, :inst, :binding, 'e', 'backoff', :digest, 'retryable', "
                "now() + interval '1 hour')"
            ),
            {
                "id": delivery_id,
                "inst": installation_id,
                "binding": binding_id,
                "digest": "f" * 64,
            },
        )

        claim = text(
            "UPDATE mod_intg.delivery_attempts SET state='in_flight', "
            "attempt_count = attempt_count + 1, "
            "leased_until = now() + interval '300 seconds' "
            "WHERE id = :id AND state NOT IN "
            "('delivered','dead_letter','reconciliation_required') "
            "AND (leased_until IS NULL OR leased_until < now()) "
            "AND (next_attempt_at IS NULL OR next_attempt_at <= now())"
        )
        assert conn.execute(claim, {"id": delivery_id}).rowcount == 0
    setup.dispose()


# ── The minted ingress endpoint (ig_0003) ───────────────────────────────────
#
# SQLite treats a unique index over NULLs the same way Postgres does, so the
# unit tests appear to cover this. What they cannot cover is the migration
# actually applying, the column-privilege assumption `ig_0003` relies on, the
# savepoint the mint retry depends on, and the concurrent-insert path that turns
# a raw driver error into a typed refusal.


def test_the_ingress_endpoint_column_is_unique_and_nullable(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """A unique INDEX, not a UniqueConstraint.

    Every UNMINTED binding must coexist — Postgres treats NULLs as distinct in a
    unique index, which is exactly the property that lets "an endpoint is a
    deliberate act" be expressed as a nullable column rather than a second
    table. And a minted key must never be claimable twice, or one provider's
    traffic would resolve to another operator's configuration.
    """
    from sqlalchemy.exc import IntegrityError

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        installation_id, first = _installation_and_binding(conn, request)
        second = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO mod_intg.capability_bindings ("
                "id, installation_id, capability_id, state) VALUES ("
                ":id, :installation, 'conformance.other.v1', 'enabled')"
            ),
            {"id": second, "installation": installation_id},
        )
        # Two unminted bindings coexist: both keys are NULL.
        assert (
            conn.execute(
                text(
                    "SELECT count(*) FROM mod_intg.capability_bindings "
                    "WHERE ingress_endpoint_key IS NULL AND id IN (:a, :b)"
                ),
                {"a": first, "b": second},
            ).scalar_one()
            == 2
        )

        key = "a" * 48
        conn.execute(
            text(
                "UPDATE mod_intg.capability_bindings SET ingress_endpoint_key = :k "
                "WHERE id = :id"
            ),
            {"k": key, "id": first},
        )
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "UPDATE mod_intg.capability_bindings "
                    "SET ingress_endpoint_key = :k WHERE id = :id"
                ),
                {"k": key, "id": second},
            )
    engine.dispose()


@pytest.mark.parametrize("privilege", ["SELECT", "INSERT", "UPDATE", "REFERENCES"])
def test_app_user_holds_nothing_on_the_new_column(
    migrated_scratch: tuple[str, str], privilege: str
) -> None:
    """`ig_0003` issues no GRANT and no REVOKE, and this is why that is safe.

    Table-level privileges cover columns added later, and column-level
    privileges exist only where an explicit per-column GRANT created one.
    `app_user` holds nothing on `capability_bindings` (revoked in `ig_0001`), so
    it acquires nothing here. Re-issuing the REVOKE would read as load-bearing
    when it is not — so the assumption is ASSERTED instead, at the column grain
    a table-level check would miss.

    This matters more for this column than for any other in the schema: it holds
    a BEARER credential, and a tenant role that could read it could drive every
    connector the fleet receives through.
    """
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        held = conn.execute(
            text(
                "SELECT has_column_privilege('app_user', "
                "  'mod_intg.capability_bindings', 'ingress_endpoint_key', "
                "  CAST(:p AS text))"
            ),
            {"p": privilege},
        ).scalar_one()
    engine.dispose()
    assert not held, (
        f"app_user holds {privilege} on the ingress endpoint column — the "
        "table-level-covers-new-columns assumption in ig_0003 is wrong"
    )


def test_the_ig_lineage_added_exactly_what_it_declared(
    migrated_scratch: tuple[str, str],
) -> None:
    """Every kind of change the lineage makes, accounted for.

    `ig_0003` and `ig_0005` add COLUMNS to existing tables; `ig_0004` and
    `ig_0006` and `ig_0010` add exactly one table each, and `ig_0017` adds the
    two PROVISION runtime tables (plus a column). Asserted from both sides
    — the declaration says ten and the live schema holds exactly those ten — plus
    the ADR-0023 contract, which either a new column or a new table could break
    by carrying a tenant scope.

    The count is stated rather than derived on purpose: a table arriving in a
    migration without arriving in `platform_tables` is precisely the drift this
    catches, and comparing the schema only to the declaration would let both
    move together silently.
    """
    from dotmac_integration import module
    from dotmac_kernel.migrations.catalog import audit_live_schemas
    from dotmac_kernel.namespaces import NamespaceRegistry

    assert len(module.platform_tables) == 17
    assert "provision_operations" in module.platform_tables
    assert "provision_step_attempts" in module.platform_tables
    assert "provision_step_secrets" in module.platform_tables
    assert "capability_destination_revisions" in module.platform_tables
    assert "receipt_legal_holds" in module.platform_tables
    assert "delivery_legal_holds" in module.platform_tables
    assert "shadow_comparison_evidence" in module.platform_tables
    assert "polling_attempt_failures" in module.platform_tables
    assert len(module.tables) == 15

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        live = {
            row[0]
            for row in conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'mod_intg'")
            )
        }
        column = conn.execute(
            text(
                "SELECT is_nullable, data_type FROM information_schema.columns "
                "WHERE table_schema='mod_intg' AND table_name='capability_bindings' "
                "AND column_name='ingress_endpoint_key'"
            )
        ).one()
        violations = audit_live_schemas(
            conn, NamespaceRegistry.from_manifests([module])
        )
    engine.dispose()

    assert live == set(module.platform_tables) | set(module.tables)
    assert column.is_nullable == "YES", "an unminted binding must stay unminted"
    assert not violations, "platform-plane violations:\n" + "\n".join(violations)


def test_shadow_evidence_is_append_reachable_without_tenant_sequence_access(
    migrated_scratch: tuple[str, str],
) -> None:
    """A BIGSERIAL sequence is a second privilege object, not table INSERT."""

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        platform_table = conn.execute(
            text(
                "SELECT has_table_privilege('platform_api', "
                "'mod_intg.shadow_comparison_evidence', 'INSERT')"
            )
        ).scalar_one()
        platform_sequence = conn.execute(
            text(
                "SELECT has_sequence_privilege('platform_api', "
                "'mod_intg.shadow_comparison_evidence_id_seq', 'USAGE')"
            )
        ).scalar_one()
        tenant_sequence = conn.execute(
            text(
                "SELECT has_sequence_privilege('app_user', "
                "'mod_intg.shadow_comparison_evidence_id_seq', 'USAGE')"
            )
        ).scalar_one()
    engine.dispose()

    assert platform_table and platform_sequence
    assert not tenant_sequence


def test_released_legal_hold_history_outlives_replay_evidence(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The exact failure `ig_0006` encoded: CASCADE erased the hold record.

    This drives the live PostgreSQL catalogue, not the SQLite ORM fixture where
    foreign keys are disabled. A released hold must survive deletion with its
    original receipt UUID, while a newly invented orphan is still refused by
    the replacement trigger.
    """
    from sqlalchemy.exc import IntegrityError

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        installation_id, binding_id = _installation_and_binding(conn, request)
        receipt_id, hold_id = uuid.uuid4(), uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO mod_intg.inbox_receipts ("
                "id, installation_id, capability_binding_id, provider_event_id, "
                "event_type, payload_digest, state) VALUES ("
                ":id, :installation, :binding, 'released-hold', 'message', "
                ":digest, 'processed')"
            ),
            {
                "id": receipt_id,
                "installation": installation_id,
                "binding": binding_id,
                "digest": "a" * 64,
            },
        )
        conn.execute(
            text(
                "INSERT INTO mod_intg.receipt_legal_holds ("
                "id, receipt_id, reason, policy_owner, placed_by, released_at, "
                "released_by, release_reason) VALUES ("
                ":id, :receipt, 'regulator', 'DPO', 'ops', now(), 'legal', "
                "'matter closed')"
            ),
            {"id": hold_id, "receipt": receipt_id},
        )

        conn.execute(
            text("DELETE FROM mod_intg.inbox_receipts WHERE id=:id"),
            {"id": receipt_id},
        )
        preserved = conn.execute(
            text(
                "SELECT receipt_id, released_by FROM mod_intg.receipt_legal_holds "
                "WHERE id=:id"
            ),
            {"id": hold_id},
        ).one()
        assert preserved.receipt_id == receipt_id
        assert preserved.released_by == "legal"

        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO mod_intg.receipt_legal_holds ("
                    "id, receipt_id, reason, policy_owner, placed_by) VALUES ("
                    ":id, :receipt, 'invented', 'DPO', 'ops')"
                ),
                {"id": uuid.uuid4(), "receipt": uuid.uuid4()},
            )
    engine.dispose()


def test_active_legal_hold_refuses_even_a_direct_receipt_delete(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The service predicate is not the only thing protecting a live hold."""
    from sqlalchemy.exc import IntegrityError

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        installation_id, binding_id = _installation_and_binding(conn, request)
        receipt_id = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO mod_intg.inbox_receipts ("
                "id, installation_id, capability_binding_id, provider_event_id, "
                "event_type, payload_digest, state) VALUES ("
                ":id, :installation, :binding, 'active-hold', 'message', "
                ":digest, 'processed')"
            ),
            {
                "id": receipt_id,
                "installation": installation_id,
                "binding": binding_id,
                "digest": "b" * 64,
            },
        )
        conn.execute(
            text(
                "INSERT INTO mod_intg.receipt_legal_holds ("
                "id, receipt_id, reason, policy_owner, placed_by) VALUES ("
                ":id, :receipt, 'regulator', 'DPO', 'ops')"
            ),
            {"id": uuid.uuid4(), "receipt": receipt_id},
        )

        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(
                text("DELETE FROM mod_intg.inbox_receipts WHERE id=:id"),
                {"id": receipt_id},
            )

        assert (
            conn.execute(
                text("SELECT count(*) FROM mod_intg.inbox_receipts WHERE id=:id"),
                {"id": receipt_id},
            ).scalar_one()
            == 1
        )
    engine.dispose()


@pytest.mark.parametrize("privilege", ["SELECT", "INSERT", "UPDATE", "DELETE"])
def test_a_route_is_not_reachable_by_the_tenant_application_role(
    migrated_scratch: tuple[str, str], privilege: str
) -> None:
    """`ig_0004` REVOKEs, and this proves the REVOKE took.

    The destination table is where routing decisions live, so `app_user`
    holding anything on it would be the most consequential privilege on this
    plane — a tenant-facing role able to read, or rewrite, where another
    application's traffic lands. On the platform plane there is no RLS to fall
    back on: the revoke IS the isolation (ADR-0023).

    Asked at the TABLE grain via `has_table_privilege`, which accounts for
    privileges held directly, by role membership, or through PUBLIC — a
    `pg_class.relacl` inspection would miss all three.
    """
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        held = conn.execute(
            text(
                "SELECT has_table_privilege('app_user', "
                "  'mod_intg.capability_destination_revisions', CAST(:p AS text))"
            ),
            {"p": privilege},
        ).scalar_one()
    engine.dispose()
    assert not held, (
        f"app_user holds {privilege} on capability_destination_revisions — a "
        "tenant-facing role can reach the table that decides where traffic goes"
    )


def test_a_product_descriptor_snapshot_is_group_complete_in_postgres(
    migrated_scratch: tuple[str, str], request: pytest.FixtureRequest
) -> None:
    """A partial provenance record must be impossible through direct SQL."""
    from sqlalchemy.exc import IntegrityError

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    revision_id = uuid.uuid4()
    product_binding_id = uuid.uuid4()
    with engine.begin() as conn:
        _, binding_id = _installation_and_binding(conn, request)
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    text(
                        "INSERT INTO mod_intg.capability_destination_revisions ("
                        "id, capability_binding_id, revision, application, "
                        "scope_kind, scope_ref, contract_version, descriptor_digest) "
                        "VALUES (:id, :binding, 1, 'sub', 'inbox', 'support', 1, "
                        ":digest)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "binding": binding_id,
                        "digest": "a" * 64,
                    },
                )

        conn.execute(
            text(
                "INSERT INTO mod_intg.capability_destination_revisions ("
                "id, capability_binding_id, revision, application, scope_kind, "
                "scope_ref, contract_version, descriptor_schema_version, "
                "descriptor_owner_module, descriptor_capability_summary, "
                "product_binding_id, delivery_path, mirror_path, "
                "product_activation_state, descriptor_source_revision, "
                "descriptor_digest) VALUES ("
                ":id, :binding, 1, 'sub', 'inbox', 'support', 1, :schema, "
                ":owner, :summary, :product_binding, :delivery, :mirror, "
                "'configured_disabled', :source_revision, :digest)"
            ),
            {
                "id": revision_id,
                "binding": binding_id,
                "schema": "dotmac.io/product-port-descriptor/v1",
                "owner": "communications.team_inbox_integrator_envelope",
                "summary": "Inbound provider observations",
                "product_binding": product_binding_id,
                "delivery": f"/api/v1/integration/observations/{product_binding_id}",
                "mirror": (
                    f"/api/v1/integration/observations/{product_binding_id}/mirror"
                ),
                "source_revision": "b" * 64,
                "digest": "c" * 64,
            },
        )
        persisted = conn.execute(
            text(
                "SELECT product_binding_id, product_activation_state "
                "FROM mod_intg.capability_destination_revisions WHERE id=:id"
            ),
            {"id": revision_id},
        ).one()

        v3_insert = text(
            "INSERT INTO mod_intg.capability_destination_revisions ("
            "id, capability_binding_id, revision, application, scope_kind, "
            "scope_ref, contract_version, descriptor_schema_version, "
            "descriptor_owner_module, descriptor_capability_summary, "
            "product_binding_id, delivery_path, mirror_path, "
            "product_activation_state, descriptor_source_revision, "
            "descriptor_digest, product_wire_schema_version, "
            "descriptor_contract_json) VALUES ("
            ":id, :binding, 2, 'sub', 'inbox', 'support', 1, :schema, "
            ":owner, :summary, :product_binding, :delivery, :mirror, "
            "'configured_disabled', :source_revision, :digest, :wire, "
            "CAST(:contract AS jsonb))"
        )
        v3_values = {
            "id": uuid.uuid4(),
            "binding": binding_id,
            "schema": "dotmac.io/product-port-descriptor/v3",
            "owner": "communications.product_port_descriptor",
            "summary": "Inbound provider observations",
            "product_binding": product_binding_id,
            "delivery": f"/api/v1/integration/observations/{product_binding_id}",
            "mirror": (f"/api/v1/integration/observations/{product_binding_id}/mirror"),
            "source_revision": "d" * 64,
            "digest": "e" * 64,
            "wire": "dotmac.io/integrator-observation-envelope/v1",
            "contract": "{}",
        }
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(v3_insert, {**v3_values, "wire": None})
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(v3_insert, {**v3_values, "contract": None})
        conn.execute(v3_insert, v3_values)
    engine.dispose()

    assert persisted.product_binding_id == product_binding_id
    assert persisted.product_activation_state == "configured_disabled"


def test_the_unique_index_is_the_one_the_mint_retry_depends_on(
    migrated_scratch: tuple[str, str],
) -> None:
    """`_fresh_endpoint_key` catches `IntegrityError` and tries once more.

    That is only a retry if the database actually refuses the duplicate — an
    index created non-unique, or on the wrong column, would make the retry
    unreachable and every "192 bits makes a collision fictional" claim
    unenforced.
    """
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        rows = {
            row[0]: row[1]
            for row in conn.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE schemaname='mod_intg' AND tablename='capability_bindings'"
                )
            )
        }
    engine.dispose()
    definition = rows.get("uq_capability_bindings_ingress_endpoint")
    assert definition, sorted(rows)
    assert "UNIQUE" in definition
    assert "ingress_endpoint_key" in definition


def test_a_colliding_mint_leaves_the_session_usable(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The SAVEPOINT, proved against a database that really aborts.

    `_fresh_endpoint_key` assigns inside `db.begin_nested()` rather than
    flushing bare. The reason only exists on a real transactional database:
    Postgres aborts the whole transaction on a failed statement, so a bare flush
    that violated the unique index would leave the caller's session unusable —
    and this module never rolls back a caller's unit of work, so it would have
    no way to recover. A savepoint scopes the failure to the attempt.

    Staged here at the mechanism grain, which is what a caller's session
    actually experiences. SQLite cannot show it: it does not abort the
    surrounding transaction, so the bare-flush version passes there.
    """
    from dotmac_integration import CapabilityBinding
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_scratch
    taken = "b" * 48
    setup = create_engine(admin_url)
    with setup.begin() as conn:
        _, other = _installation_and_binding(conn, request)
        _, mine = _installation_and_binding(conn, request)
        conn.execute(
            text(
                "UPDATE mod_intg.capability_bindings "
                "SET ingress_endpoint_key = :k WHERE id = :id"
            ),
            {"k": taken, "id": other},
        )
    setup.dispose()

    engine = create_engine(admin_url)
    session = Session(engine)
    binding = session.get(CapabilityBinding, mine)
    assert binding is not None

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            binding.ingress_endpoint_key = taken
            session.flush()

    # THE POINT: the session still works. Without the savepoint the transaction
    # would be aborted and every statement below would raise
    # `InFailedSqlTransaction`.
    binding.ingress_endpoint_key = "c" * 48
    session.flush()
    session.commit()
    session.close()

    check = create_engine(admin_url)
    with check.connect() as conn:
        stored = conn.execute(
            text(
                "SELECT ingress_endpoint_key FROM mod_intg.capability_bindings "
                "WHERE id = :id"
            ),
            {"id": mine},
        ).scalar_one()
    check.dispose()
    engine.dispose()
    assert stored == "c" * 48


def test_two_sessions_racing_one_provider_event_produce_one_typed_refusal(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """`receive_verified` is SELECT-then-INSERT with no upsert.

    Two workers racing one redelivery therefore reach the unique index, and the
    loser would otherwise surface a raw `IntegrityError` — which reaches a route
    handler as a 500 whose driver message embeds the bound parameters: the
    normalized payload and the provider event id, verbatim. Whole-batch rollback
    was already correct under that; it just was not typed, and an untyped
    refusal is one nobody can answer deliberately.

    SQLite cannot stage this: it needs two real sessions holding two real
    transactions against one index.

    ## The interleaving is staged, not raced

    The obvious script — insert on session one, insert on session two, THEN
    commit session one — cannot work in one thread. Session two's INSERT blocks
    on session one's uncommitted index entry, and session one's `commit()` is
    the next statement, which never runs: the job hangs until the runner's
    wall-clock kill rather than failing.

    So the interleaving is staged instead. Session two takes its snapshot under
    REPEATABLE READ BEFORE session one commits: its SELECT sees no receipt, and
    by the time it inserts, the winner's row is committed — a unique violation
    raised immediately with nothing to wait on. That is exactly the state a real
    loser is in, and it is deterministic. `lock_timeout` is set as well, so a
    future edit that reintroduces the blocking version FAILS rather than hangs.
    """
    from dotmac_integration import (
        InboundEvent,
        PreparedIngress,
        ReceiptWriteRaced,
        record_batch,
    )
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_scratch
    setup = create_engine(admin_url)
    with setup.begin() as conn:
        installation_id, binding_id = _installation_and_binding(conn, request)
    setup.dispose()

    prepared = PreparedIngress(
        installation_id=installation_id,
        binding_id=binding_id,
        connector_key="fake",
        capability_id="conformance.echo.v1",
        manifest_digest="d" * 64,
    )
    events = (
        InboundEvent(
            provider_event_id=f"race_{uuid.uuid4().hex[:8]}",
            event_type="thing.happened",
            payload={"n": 1},
        ),
    )

    first_engine, second_engine = create_engine(admin_url), create_engine(admin_url)
    first, second = Session(first_engine), Session(second_engine)
    try:
        # The loser opens first and pins a snapshot in which no receipt exists.
        # `lock_timeout` guarantees a fast failure rather than a hung job if a
        # later edit ever puts an uncommitted row in its way again.
        second.connection(
            execution_options={"isolation_level": "REPEATABLE READ"}
        ).execute(text("SET LOCAL lock_timeout = '5s'"))
        second.execute(text("SELECT 1"))

        # The winner records and COMMITS, so the index entry is live and no
        # transaction holds it.
        record_batch(first, prepared, events)
        first.commit()

        # The loser's SELECT still sees nothing under its older snapshot, so it
        # inserts — straight into the committed unique index entry.
        with pytest.raises(ReceiptWriteRaced):
            record_batch(second, prepared, events)
    finally:
        second.rollback()
        second.close()
        first.close()
        first_engine.dispose()
        second_engine.dispose()

    check = create_engine(admin_url)
    with check.connect() as conn:
        surviving = conn.execute(
            text(
                "SELECT count(*) FROM mod_intg.inbox_receipts "
                "WHERE capability_binding_id = :b"
            ),
            {"b": binding_id},
        ).scalar_one()
    check.dispose()
    assert surviving == 1, "the race produced two receipts for one provider event"


def test_a_delivery_enqueue_race_never_exposes_driver_parameters(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """A stale snapshot gets a typed retry instruction, not IntegrityError.

    The driver's unique-violation text contains the bound payload and key. A
    product command edge may log the exception class, so the module must contain
    the expected conflict inside a savepoint and surface only its own constant
    message.
    """
    from dotmac_integration import DeliveryEnqueueRaced, enqueue_delivery
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_scratch
    setup = create_engine(admin_url)
    with setup.begin() as conn:
        installation_id, binding_id = _installation_and_binding(conn, request)
    setup.dispose()

    first_engine, second_engine = create_engine(admin_url), create_engine(admin_url)
    first, second = Session(first_engine), Session(second_engine)
    idempotency_key = f"material-key-{uuid.uuid4().hex}"
    payload = {"content": f"material-payload-{uuid.uuid4().hex}"}
    try:
        second.connection(
            execution_options={"isolation_level": "REPEATABLE READ"}
        ).execute(text("SET LOCAL lock_timeout = '5s'"))
        second.execute(text("SELECT 1"))

        enqueue_delivery(
            first,
            installation_id=installation_id,
            capability_binding_id=binding_id,
            event_type="message.send",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        first.commit()

        with pytest.raises(DeliveryEnqueueRaced) as raised:
            enqueue_delivery(
                second,
                installation_id=installation_id,
                capability_binding_id=binding_id,
                event_type="message.send",
                idempotency_key=idempotency_key,
                payload=payload,
            )
        rendered = str(raised.value)
        assert idempotency_key not in rendered
        assert str(payload["content"]) not in rendered
        assert second.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        second.rollback()
        second.close()
        first.close()
        first_engine.dispose()
        second_engine.dispose()


def test_a_collision_mid_batch_leaves_no_partial_row_in_postgres(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The rollback proof against a REAL transaction, not SQLite's.

    A partial write leaves the provider believing the batch was accepted while
    some events were never recorded, and it will not resend the ones that
    landed — so it looks delivered and is not. SQLite appeared to give this;
    Postgres' abort semantics are what actually have to.
    """
    from dotmac_integration import (
        EventIdentityCollision,
        InboundEvent,
        PreparedIngress,
        receive_verified,
        record_batch,
    )
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_scratch
    setup = create_engine(admin_url)
    with setup.begin() as conn:
        installation_id, binding_id = _installation_and_binding(conn, request)
    setup.dispose()

    prepared = PreparedIngress(
        installation_id=installation_id,
        binding_id=binding_id,
        connector_key="fake",
        capability_id="conformance.echo.v1",
        manifest_digest="d" * 64,
    )
    events = tuple(
        InboundEvent(provider_event_id=i, event_type="e", payload={"i": i})
        for i in ("batch_a", "batch_b", "batch_c")
    )

    engine = create_engine(admin_url)
    seed = Session(engine)
    receive_verified(
        seed,
        installation_id=installation_id,
        capability_binding_id=binding_id,
        provider_event_id="batch_b",
        event_type="e",
        payload={"i": "something else"},
    )
    seed.commit()
    seed.close()

    session = Session(engine)
    with pytest.raises(EventIdentityCollision):
        record_batch(session, prepared, events)
    # The unit of work the deployment owns unwinds here; the module never did.
    session.rollback()
    session.close()

    with engine.connect() as conn:
        surviving = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT provider_event_id FROM mod_intg.inbox_receipts "
                    "WHERE capability_binding_id = :b"
                ),
                {"b": binding_id},
            )
        }
    engine.dispose()
    assert surviving == {"batch_b"}, (
        "an event recorded before the collision survived the rollback"
    )


# ── `ig_0007`: the at-most-once ledger is DECLARED and VERIFIED ─────────────
#
# `run_effect_once` writes `public.platform_idempotency_records` at request
# time and nothing in `ig_0001`..`ig_0006` creates it. Through `0.1.0a1` and
# `0.1.0a2` — both published — that was undeclared, so an adopter running its
# own lineage migrated this module cleanly and would have raised
# `UndefinedTable` on the first guarded delivery. `0.1.0a3` declares
# `idempotency_ledger.v1` and `ig_0007` proves it against the database.
#
# These drive `require_prerequisites` with the tuple `ig_0007` itself declares,
# NOT `verify_idempotency_ledger` directly. The kernel already proves its own
# verifier clause by clause (`tests/test_numbering_isolation.py`); what is
# unproven here is that THIS module's declaration reaches that verifier at all.
# Calling the verifier directly would pass with `REQUIRES` emptied.


def _ledger_requires() -> tuple[str, ...]:
    """`ig_0007`'s own `REQUIRES`, loaded from the revision file.

    Imported rather than retyped: a copy here would keep passing after someone
    emptied the migration's tuple, which is precisely the regression these
    tests exist to catch.
    """
    import importlib.util

    path = INTEGRATION_VERSIONS / "ig_0007_idempotency_ledger.py"
    spec = importlib.util.spec_from_file_location("ig_0007_under_test", path)
    assert spec is not None and spec.loader is not None
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    requires: tuple[str, ...] = revision.REQUIRES
    assert requires, "ig_0007 declares no prerequisites; it would verify nothing"
    return requires


@contextlib.contextmanager
def _broken(admin_url: str, statement: str) -> Iterator[Connection]:
    """Apply one DDL break, hand back the connection, roll it back.

    The break lives in an open transaction on the SAME connection the verifier
    reads, so the damage is visible to the check and invisible to everything
    else — no second migrated database per hostile case, and the module-scoped
    fixture survives them all.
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
    migrated_scratch: tuple[str, str],
) -> None:
    """The positive proof, and the reason `ig_0007` is not merely paperwork.

    The fixture ran `alembic upgrade heads` over kernel + `ig`, so
    `require_prerequisites` has ALREADY executed once inside `ig_0007` — this
    re-runs it against the finished catalogue, which is what a later adopter's
    database looks like.
    """
    from dotmac_kernel.migrations.verify import require_prerequisites

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        require_prerequisites(conn, _ledger_requires())
    engine.dispose()


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        # The half this module actually calls. `execute_once_platform` is the
        # only entry point `run_effect_once` uses, so this is the exact table
        # whose absence produced `UndefinedTable` in the field.
        pytest.param(
            "DROP TABLE public.platform_idempotency_records",
            "does not exist",
            id="platform-ledger-absent",
        ),
        # At-most-once IS the unique key. Widen it and every guarded delivery
        # silently becomes at-least-once — the failure that leaves a provider
        # charged twice and no error anywhere.
        pytest.param(
            "ALTER TABLE public.platform_idempotency_records "
            "DROP CONSTRAINT uq_platform_idempotency_records_scope_key",
            "no unique constraint",
            id="platform-key-widened",
        ),
        # ADR-0014's plane posture. A policy on the platform ledger means some
        # session's `app.current_tenant` decides whether a control-plane record
        # is visible — and an invisible record reads as "never ran".
        pytest.param(
            "ALTER TABLE public.platform_idempotency_records ENABLE ROW LEVEL SECURITY",
            "must carry no",
            id="platform-ledger-policied",
        ),
        # The whole-contract case, and the one specific to declaring a NAME
        # rather than a table. This module never touches the tenant ledger, yet
        # `idempotency_ledger.v1` is one indivisible spec: an adopter cannot
        # satisfy it by supplying only the half integration happens to call.
        pytest.param(
            "DROP TABLE public.idempotency_records",
            "does not exist",
            id="tenant-ledger-absent-still-refused",
        ),
    ],
)
def test_the_ledger_prerequisite_refuses_a_half_supplied_provider(
    migrated_scratch: tuple[str, str], statement: str, expected: str
) -> None:
    """Break one observable at a time, and assert the SPECIFIC refusal.

    Asserting only that something raised would pass on a typo in the table
    name, on a permissions error, on a rolled-back transaction — every reason
    except the one being tested. A verifier that fails for the wrong reason is
    a verifier that will pass for the wrong reason later.
    """
    from dotmac_kernel.migrations.verify import (
        PrerequisiteNotSatisfiedError,
        require_prerequisites,
    )

    admin_url, _ = migrated_scratch
    with _broken(admin_url, statement) as conn:
        with pytest.raises(PrerequisiteNotSatisfiedError, match=expected):
            require_prerequisites(conn, _ledger_requires())


def test_the_refusals_above_are_not_refusing_everything(
    migrated_scratch: tuple[str, str],
) -> None:
    """The sensitivity proof's other direction.

    Every case above damages the ledger and expects a refusal, so they would
    all still pass if `require_prerequisites` refused unconditionally — or if
    `_broken`'s transaction poisoned the connection for any query at all. This
    breaks something the ledger contract does not mention and requires the
    verifier to stay SILENT.
    """
    from dotmac_kernel.migrations.verify import require_prerequisites

    admin_url, _ = migrated_scratch
    with _broken(admin_url, "DROP TABLE mod_intg.receipt_legal_holds CASCADE") as conn:
        require_prerequisites(conn, _ledger_requires())


# ── Durable polling evidence, against the real database ─────────────────────
#
# The SQLite unit suite (`tests/unit/test_integration_poll_schedule.py`) proves
# the logic. Four of this feature's claims are not logic and cannot be proved
# there: the attempt counter is serialized by a row lock SQLite does not take,
# the crash path depends on two distinguishable transactions, the starvation
# property is about a keyset walk over rows that change under it, and the
# backoff floor is compared by the DATABASE. Those four live here.


#: The floor every polling canary starts from unless it says otherwise: an
#: hour in the past, so the job is already due without depending on the clock
#: ticking during the test.
_PAST_FLOOR = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)


def _polling_checkpoint(
    conn: Connection,
    request: pytest.FixtureRequest,
    *,
    job_key: str = "live-tail",
    next_attempt_at: datetime | None = None,
) -> uuid.UUID:
    """One enabled installation, binding and checkpoint, with a stated floor.

    The floor is a BOUND PARAMETER rather than an interpolated SQL fragment.
    Not a lint appeasement: a `timestamptz` sent as a parameter is the same
    round trip the module's own writes make, so a canary that passed here while
    the real path mishandled the timezone would be impossible.
    """
    _, binding_id = _installation_and_binding(conn, request)
    checkpoint_id = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO mod_intg.polling_checkpoints ("
            "id, capability_binding_id, job_key, version, next_attempt_at) "
            "VALUES (:id, :binding, :job, 1, :floor)"
        ),
        {
            "id": checkpoint_id,
            "binding": binding_id,
            "job": job_key,
            "floor": next_attempt_at or _PAST_FLOOR,
        },
    )
    return checkpoint_id


def test_the_checkpoint_floor_is_not_null_and_defaults_to_now(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The keyset ordering key must be TOTAL, or paging silently loses rows.

    A nullable floor would need a COALESCE in every comparison — and a COALESCE
    inside a keyset predicate is how a page boundary quietly stops using the
    index it was built for.
    """
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        column = conn.execute(
            text(
                "SELECT is_nullable, column_default FROM information_schema.columns "
                "WHERE table_schema='mod_intg' AND table_name='polling_checkpoints' "
                "AND column_name='next_attempt_at'"
            )
        ).one()
        # A checkpoint created without naming a floor is due immediately, which
        # is the only safe default: a new poll job that waited would be a poll
        # job nobody scheduled.
        _, binding_id = _installation_and_binding(conn, request)
        conn.execute(
            text(
                "INSERT INTO mod_intg.polling_checkpoints ("
                "id, capability_binding_id, job_key, version) VALUES ("
                ":id, :binding, 'defaulted', 1)"
            ),
            {"id": uuid.uuid4(), "binding": binding_id},
        )
        defaulted = conn.execute(
            text(
                "SELECT count(*) FROM mod_intg.polling_checkpoints "
                "WHERE job_key = 'defaulted' AND next_attempt_at IS NULL"
            )
        ).scalar_one()
    engine.dispose()

    assert column.is_nullable == "NO"
    assert column.column_default is not None
    assert defaulted == 0

    with pytest.raises(IntegrityError, match="null value|not-null"):
        broken = create_engine(admin_url)
        try:
            with broken.begin() as conn:
                _, binding_id = _installation_and_binding(conn, request)
                conn.execute(
                    text(
                        "INSERT INTO mod_intg.polling_checkpoints ("
                        "id, capability_binding_id, job_key, version, "
                        "next_attempt_at) VALUES (:id, :binding, 'nulled', 1, NULL)"
                    ),
                    {"id": uuid.uuid4(), "binding": binding_id},
                )
        finally:
            broken.dispose()


def test_two_workers_recording_a_failure_cannot_both_be_the_first_attempt(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The concurrency claim, and the reason `record_poll_failure` locks.

    Incrementing `attempt_count` is a read-modify-write. Unserialised, two
    workers both read 0, both write 1, and the second failure of a pair is
    recorded as a first — resetting the backoff curve every time two workers
    collide, which is exactly when backing off matters most.

    Proved WITHOUT threads, and deliberately: session B is given a short
    `lock_timeout` and must fail to acquire the row while A holds it. A test
    that merely ran two sequential transactions would pass with no lock at all.
    """
    from dotmac_integration import PollContractError, record_poll_failure
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_scratch
    setup = create_engine(admin_url)
    with setup.begin() as conn:
        checkpoint_id = _polling_checkpoint(conn, request)
    setup.dispose()

    first, second = create_engine(admin_url), create_engine(admin_url)
    try:
        with Session(first) as a:
            record_poll_failure(
                a, checkpoint_id=checkpoint_id, error=PollContractError("a")
            )
            # A holds the row lock; it has NOT committed.
            with Session(second) as b:
                b.execute(text("SET LOCAL lock_timeout = '750ms'"))
                with pytest.raises(
                    OperationalError, match="lock timeout|LockNotAvailable"
                ):
                    record_poll_failure(
                        b, checkpoint_id=checkpoint_id, error=PollContractError("b")
                    )
                b.rollback()
            a.commit()

        with Session(second) as b:
            recorded = record_poll_failure(
                b, checkpoint_id=checkpoint_id, error=PollContractError("b")
            )
            b.commit()
    finally:
        first.dispose()
        second.dispose()

    # The serialized outcome: 1 then 2, never 1 then 1.
    assert recorded.attempt_number == 2

    audit = create_engine(admin_url)
    with audit.connect() as conn:
        numbers = [
            row[0]
            for row in conn.execute(
                text(
                    "SELECT attempt_number FROM mod_intg.polling_attempt_failures "
                    "WHERE checkpoint_id = :id ORDER BY id"
                ),
                {"id": checkpoint_id},
            )
        ]
    audit.dispose()
    assert numbers == [1, 2]


def test_a_worker_that_dies_before_committing_leaves_the_job_eligible(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Crash/retry: the failure bookkeeping is one transaction or none of it.

    An advanced floor with no evidence row is the state this feature exists to
    end. An evidence row with no advanced floor is worse: the job is selected
    again immediately and appends an identical row on every pass — an unbounded
    log that is also a hot loop against a provider already refusing.

    So a crashed worker must leave BOTH untouched, and the job must still be
    selected. Degrading toward more polling is the only safe direction; a
    polling job that silently stops has no symptom but missing facts.
    """
    from dotmac_integration import (
        PollContractError,
        due_polling_jobs,
        record_poll_failure,
        retry_state,
    )
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            checkpoint_id = _polling_checkpoint(conn, request, job_key="crashy")

        with Session(engine) as crashing:
            record_poll_failure(
                crashing, checkpoint_id=checkpoint_id, error=PollContractError("x")
            )
            # The worker dies here. No commit.
            crashing.rollback()

        with Session(engine) as db:
            state = retry_state(db, checkpoint_id=checkpoint_id)
            orphans = db.execute(
                text(
                    "SELECT count(*) FROM mod_intg.polling_attempt_failures "
                    "WHERE checkpoint_id = :id"
                ),
                {"id": checkpoint_id},
            ).scalar_one()
            eligible = {job.checkpoint_id for job in due_polling_jobs(db, limit=1000)}

        assert state.attempt_count == 0
        assert state.last_failure_code is None
        assert orphans == 0
        assert checkpoint_id in eligible

        # And the retry that follows is attempt ONE, not attempt two: the
        # crashed attempt left no counter behind to inherit.
        with Session(engine) as db:
            recorded = record_poll_failure(
                db, checkpoint_id=checkpoint_id, error=PollContractError("x")
            )
            db.commit()
        assert recorded.attempt_number == 1
    finally:
        engine.dispose()


def test_backoff_grows_and_then_saturates_against_the_database_clock(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The floor is compared by PostgreSQL, not by Python.

    The unit suite proves the curve. What it cannot prove is that the stored
    `timestamptz` floor and the selection's `<=` agree — a column written in
    local time, or a comparison against a naive value, produces a job that is
    permanently due or permanently starved, and both look like a working query.
    """
    from dotmac_integration import (
        DEFAULT_POLICY,
        ExecutionPolicy,
        PollContractError,
        due_polling_jobs,
        record_poll_failure,
    )
    from sqlalchemy.orm import Session

    policy = ExecutionPolicy(base_delay_seconds=60, max_backoff_seconds=3_600)
    start = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            checkpoint_id = _polling_checkpoint(conn, request, job_key="backoff")

        delays: list[int] = []
        with Session(engine) as db:
            for index in range(9):
                recorded = record_poll_failure(
                    db,
                    checkpoint_id=checkpoint_id,
                    error=PollContractError("x"),
                    now=start + timedelta(seconds=index),
                    policy=policy,
                )
                delays.append(recorded.retry_in_seconds)
                last = recorded
            db.commit()

        assert delays[:3] == [60, 120, 240]
        assert delays == sorted(delays)
        assert delays[-1] == policy.max_backoff_seconds, "the ceiling never applied"
        assert last.next_attempt_at.tzinfo is not None

        # The boundary, judged by the database's own comparison.
        with Session(engine) as db:
            just_before = {
                job.checkpoint_id
                for job in due_polling_jobs(
                    db, now=last.next_attempt_at - timedelta(seconds=1), limit=1000
                )
            }
            exactly_at = {
                job.checkpoint_id
                for job in due_polling_jobs(db, now=last.next_attempt_at, limit=1000)
            }
        assert checkpoint_id not in just_before
        assert checkpoint_id in exactly_at
        assert DEFAULT_POLICY.max_backoff_seconds >= policy.max_backoff_seconds
    finally:
        engine.dispose()


def test_a_permanently_failing_checkpoint_cannot_starve_a_keyset_walk(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """Starvation, proved over a MULTI-PAGE walk of rows that change under it.

    This is the case an offset-paged selection gets wrong and a keyset one gets
    right, and it is not observable in a single-page test: the walk polls each
    row it is handed, which rewrites that row's floor, which is exactly the
    mutation that shifts every offset behind it. An offset walk would skip real
    work here — silently, and preferentially the rows just behind a busy one.

    The oldest checkpoint is the permanently failing one, so it starts at the
    FRONT of the queue. Its own backoff must move it out of the way.
    """
    from dotmac_integration import (
        PollContractError,
        due_polling_jobs,
        record_poll_failure,
        record_poll_success,
    )
    from sqlalchemy.orm import Session

    now = datetime(2026, 8, 25, 10, 0, tzinfo=UTC)
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    try:
        healthy: list[uuid.UUID] = []
        with engine.begin() as conn:
            stuck = _polling_checkpoint(
                conn, request, job_key="stuck", next_attempt_at=_PAST_FLOOR
            )
            for index in range(7):
                healthy.append(
                    _polling_checkpoint(
                        conn,
                        request,
                        job_key=f"healthy-{index:02d}",
                        next_attempt_at=_PAST_FLOOR + timedelta(minutes=index + 1),
                    )
                )

        with Session(engine) as db:
            for _ in range(6):
                record_poll_failure(
                    db,
                    checkpoint_id=stuck,
                    error=PollContractError("always"),
                    now=now - timedelta(minutes=30),
                )
            db.commit()

        seen: list[uuid.UUID] = []
        after = None
        with Session(engine) as db:
            while True:
                page = due_polling_jobs(db, now=now, limit=2, after=after)
                if not page:
                    break
                for job in page:
                    seen.append(job.checkpoint_id)
                    # The worker polls it. The floor moves; the walk must not.
                    record_poll_success(
                        db,
                        checkpoint_id=job.checkpoint_id,
                        now=now + timedelta(seconds=1),
                    )
                after = page[-1].page_key
            db.commit()
    finally:
        engine.dispose()

    assert stuck not in seen, "a job under backoff was polled anyway"
    # Every healthy job exactly once: nothing skipped by a shifting page
    # boundary, nothing served twice by a re-stamped row.
    assert sorted(map(str, seen)) == sorted(map(str, healthy))
    assert len(set(seen)) == len(seen)


def test_the_failure_vocabulary_is_enforced_by_the_database(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """A code the classifier could invent must be refused where it is stored.

    The Python tuple, the ORM constraint and the migration are three copies of
    one vocabulary. This is the copy that decides, and it must be the one that
    holds when the other two drift.
    """
    from dotmac_integration import POLL_FAILURE_CODES

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    insert = text(
        "INSERT INTO mod_intg.polling_attempt_failures ("
        "checkpoint_id, attempt_number, checkpoint_version, failure_code, "
        "retry_in_seconds, next_attempt_at) VALUES ("
        ":id, 1, 1, :code, 60, now() + interval '60 seconds')"
    )
    try:
        with engine.begin() as conn:
            checkpoint_id = _polling_checkpoint(conn, request, job_key="vocabulary")

        # The accepted half, so the refusal below is about the CODE and not
        # about the statement being wrong in some other way.
        for code in POLL_FAILURE_CODES:
            with engine.begin() as conn:
                conn.execute(insert, {"id": checkpoint_id, "code": code})

        with pytest.raises(IntegrityError, match="ck_polling_attempt_failures_code"):
            with engine.begin() as conn:
                conn.execute(
                    insert, {"id": checkpoint_id, "code": "crm_customer_name_rejected"}
                )

        # And an attempt number below one, which would read as a zeroth attempt.
        with pytest.raises(IntegrityError, match="ck_polling_attempt_failures_attempt"):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO mod_intg.polling_attempt_failures ("
                        "checkpoint_id, attempt_number, checkpoint_version, "
                        "failure_code, retry_in_seconds, next_attempt_at) VALUES ("
                        ":id, 0, 1, 'settlement_failed', 60, now())"
                    ),
                    {"id": checkpoint_id},
                )
    finally:
        engine.dispose()


def test_half_written_failure_state_is_refused_on_the_checkpoint(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """A code with no time, or a time with no code, still reads as evidence."""
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            checkpoint_id = _polling_checkpoint(conn, request, job_key="pairing")

        # Written out rather than looped over a fragment: each half must be
        # refused ON ITS OWN, and a loop over interpolated SQL would be the
        # statement construction this suite otherwise never does.
        code_without_time = text(
            "UPDATE mod_intg.polling_checkpoints SET "
            "last_failure_code = 'contract_violated' WHERE id = :id"
        )
        time_without_code = text(
            "UPDATE mod_intg.polling_checkpoints SET "
            "last_failure_at = now() WHERE id = :id"
        )
        for statement in (code_without_time, time_without_code):
            with pytest.raises(
                IntegrityError, match="ck_polling_checkpoints_failure_pairing"
            ):
                with engine.begin() as conn:
                    conn.execute(statement, {"id": checkpoint_id})

        # Both together is accepted — the sensitivity half, without which the
        # constraint could be refusing every update and still pass above.
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE mod_intg.polling_checkpoints SET "
                    "last_failure_code = 'contract_violated', "
                    "last_failure_at = now() WHERE id = :id"
                ),
                {"id": checkpoint_id},
            )
    finally:
        engine.dispose()


def test_polling_evidence_is_append_only_except_for_typed_retention(
    migrated_scratch: tuple[str, str],
) -> None:
    """Evidence is never rewritten; bounded retention may delete old rows.

    UPDATE remains refused. DELETE exists for the module-owned bounded sweep,
    whose cutoff is supplied by product policy. The sequence is a SECOND
    privilege object, so table INSERT alone is not enough for a real append.
    """
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    with engine.connect() as conn:

        def _table(role: str, privilege: str) -> bool:
            return bool(
                conn.execute(
                    text(
                        "SELECT has_table_privilege(CAST(:r AS text), "
                        "'mod_intg.polling_attempt_failures', CAST(:p AS text))"
                    ),
                    {"r": role, "p": privilege},
                ).scalar_one()
            )

        def _sequence(role: str) -> bool:
            return bool(
                conn.execute(
                    text(
                        "SELECT has_sequence_privilege(CAST(:r AS text), "
                        "'mod_intg.polling_attempt_failures_id_seq', 'USAGE')"
                    ),
                    {"r": role},
                ).scalar_one()
            )

        platform = {
            privilege: _table("platform_api", privilege)
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
        }
        tenant = {
            privilege: _table("app_user", privilege)
            for privilege in (
                "SELECT",
                "INSERT",
                "UPDATE",
                "DELETE",
                "TRUNCATE",
                "REFERENCES",
                "TRIGGER",
            )
        }
        platform_sequence = _sequence("platform_api")
        tenant_sequence = _sequence("app_user")
    engine.dispose()

    assert platform["SELECT"] and platform["INSERT"] and platform["DELETE"]
    assert not platform["UPDATE"], "evidence must not be rewritable"
    assert not platform["TRUNCATE"]
    assert platform_sequence, "INSERT without sequence USAGE fails on first append"
    assert not any(tenant.values()), f"app_user reaches the platform plane: {tenant}"
    assert not tenant_sequence


def test_deleting_a_checkpoint_takes_its_failure_history_with_it(
    migrated_scratch: tuple[str, str],
    request: pytest.FixtureRequest,
) -> None:
    """The history is ABOUT the job; an orphan of a deleted job is unreadable.

    Deliberately unlike `receipt_legal_holds`, where the record of who forbade a
    deletion must outlive what it protected. Nothing here is a legal instrument
    — it is diagnostic state for a checkpoint that no longer exists.
    """
    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            checkpoint_id = _polling_checkpoint(conn, request, job_key="cascade")
            conn.execute(
                text(
                    "INSERT INTO mod_intg.polling_attempt_failures ("
                    "checkpoint_id, attempt_number, checkpoint_version, "
                    "failure_code, retry_in_seconds, next_attempt_at) VALUES ("
                    ":id, 1, 1, 'connector_raised', 60, now())"
                ),
                {"id": checkpoint_id},
            )
        with engine.begin() as conn:
            before = conn.execute(
                text(
                    "SELECT count(*) FROM mod_intg.polling_attempt_failures "
                    "WHERE checkpoint_id = :id"
                ),
                {"id": checkpoint_id},
            ).scalar_one()
            conn.execute(
                text("DELETE FROM mod_intg.polling_checkpoints WHERE id = :id"),
                {"id": checkpoint_id},
            )
            after = conn.execute(
                text(
                    "SELECT count(*) FROM mod_intg.polling_attempt_failures "
                    "WHERE checkpoint_id = :id"
                ),
                {"id": checkpoint_id},
            ).scalar_one()
    finally:
        engine.dispose()

    assert (before, after) == (1, 0)


def test_the_step_secret_table_takes_no_clear_value(
    migrated_scratch: tuple[str, str],
) -> None:
    """The check and the key guard run before the foreign keys, so random ids
    reach them; a well-formed row gets as far as the foreign key."""
    from sqlalchemy.exc import IntegrityError

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    insert = text(
        "INSERT INTO mod_intg.provision_step_secrets "
        "(id, operation_id, step_id, step_key, name, sealed_value) "
        "VALUES (:a, :b, :c, 's', 'n', :sealed)"
    )

    def refused(sealed: str) -> str:
        ids = {key: uuid.uuid4() for key in "abc"}
        with pytest.raises(IntegrityError) as caught, engine.begin() as conn:
            conn.execute(insert, {**ids, "sealed": sealed})
        return str(caught.value.orig)

    assert "ck_provision_step_secrets_sealed" in refused("clear-literal")
    assert "not the active key" in refused("sealed:v1:ak-none:y")
    engine.dispose()


def test_the_connection_secret_table_takes_no_clear_value(
    migrated_scratch: tuple[str, str],
) -> None:
    from sqlalchemy.exc import IntegrityError

    admin_url, _ = migrated_scratch
    engine = create_engine(admin_url)
    insert = text(
        "INSERT INTO mod_intg.connector_secrets "
        "(id, installation_id, name, sealed_value) VALUES (:a, :b, 'n', :sealed)"
    )
    for sealed, refusal in (
        ("clear-literal", "ck_connector_secrets_sealed"),
        ("sealed:v1:ak-none:y", "not the active key"),
    ):
        with pytest.raises(IntegrityError) as caught, engine.begin() as conn:
            conn.execute(
                insert, {"a": uuid.uuid4(), "b": uuid.uuid4(), "sealed": sealed}
            )
        assert refusal in str(caught.value.orig)
    engine.dispose()


def test_a_held_call_is_never_stored_readable(
    migrated_scratch: tuple[str, str],
) -> None:
    from sqlalchemy.exc import IntegrityError

    admin_url, app_url = migrated_scratch
    engine = create_engine(admin_url)
    insert = text(
        "INSERT INTO mod_intg.held_calls (id, installation_id, "
        "capability_binding_id, sealed_value, received_at) "
        "VALUES (:a, :b, :c, 'clear-literal', now())"
    )
    with pytest.raises(IntegrityError) as caught, engine.begin() as conn:
        conn.execute(insert, {key: uuid.uuid4() for key in ("a", "b", "c")})
    assert "ck_held_calls_sealed" in str(caught.value.orig)
    engine.dispose()

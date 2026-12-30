"""The first owner of a new organisation, on real PostgreSQL.

The owner reads back the audit line it wrote and requires it unchanged, so a
detail the audit hides makes every bootstrap fail.
"""

from __future__ import annotations

import multiprocessing
import os
import uuid
from collections.abc import Iterator
from queue import Empty

import pytest
from sqlalchemy import create_engine, text

from tests.start_limit import APPLICATION_START_SECONDS
from tests.test_durable_timers_isolation import REPO_ROOT, _superuser_url, _url_for


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    superuser = _superuser_url()
    name = f"bootstrap_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    try:
        setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        setup.dispose()
        from alembic import command
        from alembic.config import Config
        from app.assembly import assembly

        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.attributes["module_plane_selections"] = assembly.module_planes
        admin = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin
        command.upgrade(config, "heads")
        yield admin
    finally:
        if previous is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        server.dispose()


def _bootstrap(url: str, result) -> None:
    """In its own process: the identity assembly is installed once for good."""
    import traceback

    try:
        from dotmac_kernel import identity_storage
        from dotmac_kernel.audit_actions import (
            AuditActionRegistry,
            install_audit_actions,
        )
        from dotmac_kernel.credential_lifecycle import CredentialSnapshot
        from dotmac_kernel.identity_provisioning import (
            BootstrapPolicyV1,
            BootstrapRoleV1,
            BootstrapTenantV1,
            IdentityProvisioningAssemblyV1,
            bootstrap_tenant,
            install_identity_provisioning,
        )
        from dotmac_kernel.models import UserCredential
        from dotmac_kernel.session_runtime import (
            DatabaseRuntime,
            bind_database_runtime,
        )

        from app.assembly import assembly

        install_audit_actions(AuditActionRegistry.from_manifests(assembly.modules))

        class Operation:
            policy = BootstrapPolicyV1(
                (("app_admin", "app_admin"),),
                (BootstrapRoleV1("owner", "Owner"),),
                "owner",
                True,
            )

            def person_values(self, *, tenant_id, party_id, occurred_at):
                return identity_storage.NewPersonValues(
                    party_id,
                    tenant_id,
                    "owner@example.test",
                    "First Owner",
                    "First",
                    "Owner",
                    True,
                    {},
                    occurred_at,
                    occurred_at,
                )

            def create_person(self, db, *, values):
                identity_storage.create_person(db, values=values)

            def create_absent(self, db, command, *, password_hash, reset_required):
                subject = command.target_subject
                db.add(
                    UserCredential(
                        id=uuid.UUID(subject.credential_ref),
                        tenant_id=uuid.UUID(command.tenant_ref),
                        party_id=uuid.UUID(subject.principal_ref),
                        password_hash=password_hash,
                    )
                )
                db.flush()
                self.snapshot = CredentialSnapshot(subject, password_hash, 1)
                return self.snapshot

            def observe_credential(self, connection, command):
                return self.snapshot

            def revalidate(self, connection):
                pass

            def validate(self, subject, secret):
                pass

        class Product:
            def open(self, connection, command):
                return Operation()

        engine = create_engine(url, hide_parameters=True, echo=False)
        runtime = DatabaseRuntime(engine=engine)
        bind_database_runtime(runtime, required=True)
        install_identity_provisioning(
            IdentityProvisioningAssemblyV1(runtime, "bootstrap_test", Product())
        )
        with runtime.platform_session() as db:
            made = bootstrap_tenant(
                db,
                BootstrapTenantV1("first", "First", "owner@example.test"),
                password="call-local-password-1",
            )
        with engine.connect() as connection:
            connection.execute(
                text("SELECT set_config('app.current_tenant', :t, false)"),
                {"t": str(made.tenant_id)},
            )
            details = connection.execute(
                text("SELECT details FROM audit_events WHERE tenant_id = :t"),
                {"t": made.tenant_id},
            ).scalar_one()
            held = connection.execute(
                text(
                    "SELECT string_agg(r.slug, ',' ORDER BY r.slug) "
                    "FROM party_role_grants g JOIN roles r ON r.id = g.role_id "
                    "WHERE g.tenant_id = :t"
                ),
                {"t": made.tenant_id},
            ).scalar_one()
        assert held == "owner,staff,super_administrator", held
        engine.dispose()
        result.put(("made", details))
    except BaseException:
        result.put(("failed", traceback.format_exc()[-3000:]))


def test_the_first_owner_of_a_new_organisation_is_created(database: str) -> None:
    context = multiprocessing.get_context("spawn")
    result = context.Queue()
    process = context.Process(target=_bootstrap, args=(database, result))
    process.start()
    try:
        outcome, said = result.get(timeout=APPLICATION_START_SECONDS)
    except Empty:
        process.kill()
        raise
    process.join(timeout=60)
    assert outcome == "made", said
    assert uuid.UUID(said["credential_id"])
    assert said["credential_version"] == 1

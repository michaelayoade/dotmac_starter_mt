"""An organisation's connections and passwords on real PostgreSQL.

Reached only as ``app_user``, the login an application runs as: the wall is row
security, not a filter in the code. Composed in a scratch database like
`test_integration_isolation.py`, for the same reason.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import replace

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from dotmac_integration import lifecycle, planes, sealed_store
from dotmac_integration.manifest import module
from dotmac_integration.models import TenantConnectorInstallation
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.app_keys import database_mark
from dotmac_kernel.migrations.catalog import audit_live_schemas
from dotmac_kernel.namespaces import NamespaceRegistry
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.test_integration_isolation import (  # noqa: F401
    INTEGRATION_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    migrated_scratch,
)

ORGANISATION_TABLES = (
    "tenant_connector_installations",
    "tenant_connector_config_revisions",
    "tenant_capability_bindings",
    "tenant_connector_secrets",
)
#: Which record is which in the other app, added by ``ig_0023``; its rows and
#: rights are tested in ``test_integration_organisation_mapping_pg.py``.
MAPPING_TABLES = ("tenant_record_links",)
CHECK_TABLES = ("tenant_value_checks",)
#: The tables of what the engine moves and remembers, added by ``ig_0024``.
ENGINE_TABLES = (
    "tenant_inbox_receipts",
    "tenant_delivery_attempts",
    "tenant_polling_checkpoints",
    "tenant_polling_attempt_failures",
    "tenant_held_calls",
    "tenant_provision_operations",
    "tenant_provision_step_attempts",
    "tenant_provision_step_secrets",
    "tenant_receipt_legal_holds",
    "tenant_delivery_legal_holds",
)
#: Added by ``ig_0027`` to ``ig_0029``, ``ig_0033`` and ``ig_0034``.
LATER_TABLES = (
    "tenant_brought_content",
    "tenant_outside_faults",
    "tenant_record_subscriptions",
    "tenant_record_sends",
    "tenant_applied_records",
    "tenant_source_marks",
)


def _key(key_id: str, active: bool = True) -> sc.AppKey:
    """A made-up app key, generated for this run."""
    private = X25519PrivateKey.generate()
    return sc.AppKey(
        key_id=key_id,
        active=active,
        settings_key=Fernet.generate_key().decode(),
        outside_public=private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        ),
        outside_private=private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        ),
    )


def _activate(admin_url: str, key_id: str) -> None:
    """What the database is told when a key becomes the active one."""
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE app_key_checks SET status = 'retired'"))
        conn.execute(
            text(
                "INSERT INTO app_key_checks (key_id, app, installation, status,"
                " settings_check, outside_public, database_mark)"
                " VALUES (:k, 'test', 'test', 'active', 'x', 'x', :mark)"
                " ON CONFLICT (key_id) DO UPDATE SET status = 'active'"
            ),
            {"k": key_id, "mark": database_mark(conn)},
        )
    engine.dispose()


@pytest.fixture(autouse=True)
def keys(migrated_scratch: tuple[str, str]) -> Iterator[sc.AppKey]:  # noqa: F811
    key = _key("ak-test")
    sc.install_app_keys([key])
    _activate(migrated_scratch[0], key.key_id)
    yield key
    sc.clear_app_keys()


@pytest.fixture(scope="module")
def organisations(migrated_scratch: tuple[str, str]) -> tuple[uuid.UUID, uuid.UUID]:  # noqa: F811
    owner = create_engine(migrated_scratch[0])
    ids = (uuid.uuid4(), uuid.uuid4())
    with owner.begin() as conn:
        for tenant_id in ids:
            conn.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
                {"i": tenant_id, "s": f"o-{tenant_id.hex[:12]}"},
            )
    owner.dispose()
    return ids


@pytest.fixture
def app(migrated_scratch: tuple[str, str]) -> Iterator[object]:  # noqa: F811
    """A function that opens one transaction as ``app_user``."""
    engine = create_engine(migrated_scratch[1])

    def begin(tenant_id: uuid.UUID | None) -> Session:
        db = Session(engine)
        assert db.scalar(text("SELECT current_user")) == "app_user"
        if tenant_id is not None:
            db.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant_id)},
            )
        return db

    yield begin
    engine.dispose()


@pytest.fixture(autouse=True)
def _audit_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    from dotmac_kernel import audit_actions, source_applications

    monkeypatch.setattr(audit_actions, "_active_registry", None)
    monkeypatch.setattr(source_applications, "_host_application", None)
    monkeypatch.setattr(source_applications, "_active_registry", None)
    audit_actions.install_audit_actions(
        audit_actions.AuditActionRegistry.from_manifests([module])
    )
    source_applications.install_host_application("integration_test")


def _connection(db: Session, tenant_id: uuid.UUID) -> uuid.UUID:
    """One row in each of the four tables, written by the module's own names."""
    installation = uuid.uuid4()
    params = {"t": tenant_id, "i": installation}
    for statement in (
        "INSERT INTO mod_intg.tenant_connector_installations (tenant_id, id,"
        " connector_key, connector_version, spi_range, manifest_digest, name)"
        " VALUES (:t, :i, 'k', '1', '>=1', 'd', :i)",
        "INSERT INTO mod_intg.tenant_connector_config_revisions (tenant_id, id,"
        " installation_id, revision, schema_version, config_json, secret_refs,"
        " config_digest) VALUES (:t, gen_random_uuid(), :i, 1, '1', '{}', '{}', 'd')",
        "INSERT INTO mod_intg.tenant_capability_bindings (tenant_id, id,"
        " installation_id, capability_id) VALUES (:t, gen_random_uuid(), :i, 'c')",
    ):
        db.execute(text(statement), params)
    return installation


def _count(db: Session, table: str) -> int:
    rows = sa.table(table, schema="mod_intg")
    return db.scalar(sa.select(sa.func.count()).select_from(rows))


def test_the_other_organisation_sees_nothing_also_without_the_setting(
    app, organisations
) -> None:
    mine, other = organisations
    _stored(app, mine, "token", "made-up-value-one")
    with app(mine) as db:
        assert _count(db, "tenant_connector_secrets") >= 1
    for tenant_id in (other, None):
        for table in ORGANISATION_TABLES:
            with app(tenant_id) as db:
                assert _count(db, table) == 0, (table, tenant_id)
    with app(mine) as db:
        assert _count(db, "tenant_connector_installations") >= 1


@pytest.mark.parametrize("acting", ["the other organisation", "nobody"])
def test_nobody_else_can_write_into_an_organisation(
    app, organisations, acting: str
) -> None:
    mine, other = organisations
    with app(other if acting != "nobody" else None) as db:
        with pytest.raises(DBAPIError, match="row-level security"):
            _connection(db, mine)


def test_a_child_row_cannot_hang_on_another_organisations_connection(
    app, organisations
) -> None:
    mine, other = organisations
    with app(mine) as db:
        installation = _connection(db, mine)
        db.commit()
    with app(other) as db, pytest.raises(DBAPIError, match="foreign key"):
        db.execute(
            text(
                "INSERT INTO mod_intg.tenant_capability_bindings (tenant_id, id,"
                " installation_id, capability_id)"
                " VALUES (:t, gen_random_uuid(), :i, 'x')"
            ),
            {"t": other, "i": installation},
        )


@pytest.mark.parametrize("table", ["connector_installations", "connector_secrets"])
def test_the_application_login_still_holds_nothing_on_the_platform_tables(
    app, organisations, table: str
) -> None:
    with app(organisations[0]) as db:
        with pytest.raises(DBAPIError, match="permission denied"):
            _count(db, table)


def test_the_catalogue_contract_holds_for_both_sides(
    migrated_scratch: tuple[str, str],  # noqa: F811
) -> None:
    assert set(module.tables) == {
        *ORGANISATION_TABLES,
        *ENGINE_TABLES,
        *MAPPING_TABLES,
        *CHECK_TABLES,
        *LATER_TABLES,
    }
    owner = create_engine(migrated_scratch[0])
    with owner.connect() as conn:
        assert not audit_live_schemas(conn, NamespaceRegistry.from_manifests([module]))
    owner.dispose()


def test_the_functions_keep_a_connection_and_its_trail_together(
    app, organisations
) -> None:
    """Saved together or not at all: one caller's transaction, as app_user."""
    mine, other = organisations

    def draft(db: Session, name: str):
        installation = lifecycle.create_draft(
            db,
            registry=_Registry(),
            connector_key="probe",
            name=name,
            tenant_id=mine,
        )
        lifecycle.quarantine(db, installation, reason="test", actor="tester")
        return installation

    def trail(db: Session) -> int:
        return db.scalar(
            text(
                "SELECT count(*) FROM audit_events WHERE action ="
                " 'integration.installation.quarantined'"
            )
        )

    with app(mine) as db:
        before = trail(db)
        draft(db, "rolled back")
        db.rollback()
    with app(mine) as db:
        assert trail(db) == before
        assert _named(db, "rolled back") == 0
        draft(db, "kept")
        db.commit()
    with app(mine) as db:
        assert trail(db) == before + 1
        assert _named(db, "kept") == 1
    with app(other) as db:
        assert _named(db, "kept") == 0


def _put(db: Session, installation_id: uuid.UUID, name: str, value: str) -> None:
    row = db.get(TenantConnectorInstallation, installation_id)
    sealed_store.put_connector_secret(db, row, name, value, actor="tester")


def _stored(app, tenant_id: uuid.UUID, name: str, value: str) -> uuid.UUID:
    """A connection of this organisation with one password, saved."""
    with app(tenant_id) as db:
        installation = _connection(db, tenant_id)
        _put(db, installation, name, value)
        db.commit()
    return installation


def _open(app, tenant_id: uuid.UUID, installation: uuid.UUID) -> dict[str, str]:
    with app(tenant_id) as db:
        return sealed_store.open_all(db, installation, tenant_id=tenant_id)


def _sealed_value(db: Session, installation: uuid.UUID) -> str:
    return db.scalar(
        text(
            "SELECT sealed_value FROM mod_intg.tenant_connector_secrets"
            " WHERE installation_id = :i"
        ),
        {"i": installation},
    )


def _plant(db: Session, tenant_id, installation, name: str, sealed: str) -> None:
    db.execute(
        text(
            "INSERT INTO mod_intg.tenant_connector_secrets (id, tenant_id,"
            " installation_id, name, sealed_value)"
            " VALUES (gen_random_uuid(), :t, :i, :n, :v)"
        ),
        {"t": tenant_id, "i": installation, "n": name, "v": sealed},
    )


def test_a_password_is_saved_used_and_replaced(app, organisations) -> None:
    mine, _ = organisations
    installation = _stored(app, mine, "token", "made-up-value-one")
    assert _open(app, mine, installation) == {"token": "made-up-value-one"}
    with app(mine) as db:
        assert "made-up-value" not in _sealed_value(db, installation)
        _put(db, installation, "token", "made-up-value-two")
        db.commit()
    assert _open(app, mine, installation) == {"token": "made-up-value-two"}
    with app(mine) as db:
        _put(db, installation, "token", "made-up-value-three")
        db.rollback()
    assert _open(app, mine, installation) == {"token": "made-up-value-two"}


def test_another_organisation_cannot_reach_or_replace_a_password(
    app, organisations
) -> None:
    mine, other = organisations
    installation = _stored(app, mine, "token", "made-up-value-one")
    assert _open(app, other, installation) == {}
    with app(other) as db:
        assert (
            sealed_store.stored_names(db, installation, tenant_id=mine) == frozenset()
        )
    with app(mine) as db:
        row = db.get(TenantConnectorInstallation, installation)
        with app(other) as elsewhere, pytest.raises(DBAPIError):
            sealed_store.put_connector_secret(
                elsewhere, row, "token", "made-up-value-two"
            )
    assert _open(app, mine, installation) == {"token": "made-up-value-one"}


def test_a_copied_password_does_not_open(app, organisations) -> None:
    mine, other = organisations
    source = _stored(app, mine, "token", "made-up-value-one")
    with app(mine) as db:
        sealed = _sealed_value(db, source)
        beside = _connection(db, mine)
        _plant(db, mine, beside, "token", sealed)
        _plant(db, mine, source, "renamed", sealed)
        db.commit()
    with app(other) as db:
        foreign = _connection(db, other)
        _plant(db, other, foreign, "token", sealed)
        db.commit()
    assert _open(app, mine, source) == {"token": "made-up-value-one"}
    assert _open(app, mine, beside) == {}
    assert _open(app, other, foreign) == {}


def test_a_new_app_key_takes_the_organisations_passwords_with_it(
    app,
    organisations,
    keys,
    migrated_scratch: tuple[str, str],  # noqa: F811
) -> None:
    mine, _ = organisations
    installation = _stored(app, mine, "token", "made-up-value-one")
    newer = _key("ak-next")
    sc.clear_app_keys()
    sc.install_app_keys([newer, replace(keys, active=False)])
    _activate(migrated_scratch[0], newer.key_id)
    admin = create_engine(migrated_scratch[0])
    with admin.begin() as conn:
        assert sealed_store._Store().rewrite(conn, newer.key_id) >= 1
    admin.dispose()
    sc.clear_app_keys()
    sc.install_app_keys([newer])
    assert _open(app, mine, installation) == {"token": "made-up-value-one"}


@pytest.mark.parametrize("table", ORGANISATION_TABLES)
def test_the_application_login_deletes_nothing(app, organisations, table: str) -> None:
    with app(organisations[0]) as db, pytest.raises(DBAPIError, match="permission"):
        db.execute(sa.delete(sa.table(table, schema="mod_intg")))


def test_a_revision_changes_only_in_what_validation_found(app, organisations) -> None:
    mine, _ = organisations
    with app(mine) as db:
        installation = _connection(db, mine)
        db.commit()
    with app(mine) as db:
        changed = db.execute(
            text(
                "UPDATE mod_intg.tenant_connector_config_revisions"
                " SET validation_status = 'invalid', validation_errors = '[]'"
                " WHERE installation_id = :i"
            ),
            {"i": installation},
        )
        assert changed.rowcount == 1
        db.commit()
    for statement in (
        "UPDATE mod_intg.tenant_connector_config_revisions SET config_json = '{}'",
        "UPDATE mod_intg.tenant_connector_config_revisions SET secret_refs = '{}'",
        "UPDATE mod_intg.tenant_connector_config_revisions SET config_digest = 'e'",
    ):
        with app(mine) as db, pytest.raises(DBAPIError, match="permission"):
            db.execute(text(statement))


def test_a_row_of_neither_side_is_refused() -> None:
    assert planes.scope_of(sealed_store.ConnectorSecret()) == planes.PLATFORM
    organisation = uuid.uuid4()
    secret = sealed_store.TenantConnectorSecret(tenant_id=organisation)
    assert planes.scope_of(secret) == organisation
    for row in (object(), None):
        with pytest.raises(TypeError):
            planes.scope_of(row)


def test_going_back_refuses_while_an_organisation_holds_rows(
    app,
    organisations,
    migrated_scratch: tuple[str, str],  # noqa: F811
) -> None:
    from alembic.config import Config

    from alembic import command

    mine, _ = organisations
    installation = _stored(app, mine, "token", "made-up-value-one")
    admin_url = migrated_scratch[0]
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations", f"{KERNEL_VERSIONS} {INTEGRATION_VERSIONS}"
    )
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    with pytest.raises(DBAPIError, match="downgrade refuses") as refused:
        command.downgrade(cfg, "ig_0021_platform_settings")
    message = str(refused.value.orig)
    assert all(table in message for table in ORGANISATION_TABLES)
    assert str(mine) not in message and str(installation) not in message
    assert _open(app, mine, installation) == {"token": "made-up-value-one"}
    with app(None) as db:  # forced row security is back
        assert _count(db, "tenant_connector_secrets") == 0

    admin = create_engine(admin_url)
    with admin.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE "
                + ", ".join(f"mod_intg.{name}" for name in ORGANISATION_TABLES)
                + " CASCADE"
            )
        )
    admin.dispose()
    command.downgrade(cfg, "ig_0021_platform_settings")
    command.upgrade(cfg, "heads")
    with app(mine) as db:
        assert _count(db, "tenant_connector_installations") == 0


def _named(db: Session, name: str) -> int:
    return db.scalar(
        text(
            "SELECT count(*) FROM mod_intg.tenant_connector_installations"
            " WHERE name = :n"
        ),
        {"n": name},
    )


class _Manifest:
    connector_key, version, digest, spi_range = "probe", "1", "d" * 64, ">=1"


class _Plugin:
    manifest = _Manifest()
    historical_manifests = ()


class _Registry:
    def plugin(self, key: str) -> _Plugin:
        return _Plugin()


def test_the_package_is_imported_without_a_database() -> None:
    """A connector imports it; nothing may configure a database then."""
    subprocess.run(
        [sys.executable, "-c", "import dotmac_integration"],
        env={"PYTHONPATH": os.pathsep.join(sys.path)},
        check=True,
        timeout=60,
    )

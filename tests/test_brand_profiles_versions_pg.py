# ruff: noqa: E501
"""Brand versions on real PostgreSQL: bp_0003 from existing rows, the database
rules, and the service run as the online role.

Needs `TEST_MIGRATION_DATABASE_URL` (a superuser, throwaway server). Each test
builds its own scratch database.
"""

from __future__ import annotations

import os
import shutil
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from tests.test_brand_profiles_dual_plane_isolation import (
    ASSEMBLY_VERSIONS,
    BRAND_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    _url_for,
)

BOTH = (ModulePlane.TENANT, ModulePlane.PLATFORM)


def _config(versions: str, planes, admin_url: str):
    from alembic.config import Config

    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations", f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {versions}"
    )
    cfg.attributes["module_plane_selections"] = (
        ModulePlaneSelection(module="brand_profiles", planes=planes),
    )
    return cfg


@contextmanager
def scratch(planes=BOTH, *, only_through_bp0002: bool = False, tmp: Path | None = None):
    """A throwaway database. With `only_through_bp0002` the brand lineage stops
    before bp_0003, so rows can be written the way the old schema held them."""
    from alembic import command

    superuser = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    assert superuser, "TEST_MIGRATION_DATABASE_URL is required"
    name = f"brandv_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as conn:
        conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        for role in ("app_user", "platform_api"):
            conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}'))
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
    admin_url = _url_for(superuser, name, user="app_admin")
    versions = str(BRAND_VERSIONS)
    if only_through_bp0002:
        assert tmp is not None
        folder = tmp / "versions"
        folder.mkdir()
        for old in ("bp_0001_brand_profiles.py", "bp_0002_tagline.py"):
            shutil.copyfile(BRAND_VERSIONS / old, folder / old)
        versions = str(folder)
    cfg = _config(versions, planes, admin_url)
    try:
        command.upgrade(cfg, "heads")
        yield {
            "cfg": cfg,
            "setup": setup,
            "admin": admin_url,
            "app_user": _url_for(superuser, name, user="app_user"),
            "versions": versions,
        }
    finally:
        setup.dispose()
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


def _tenant(conn, tag: str) -> uuid.UUID:
    tenant_id = uuid.uuid4()
    conn.execute(
        text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, :n)"),
        {"i": tenant_id, "s": f"{tag}-{tenant_id.hex[:8]}", "n": tag},
    )
    return tenant_id


def _old_row(
    conn, tenant, code, *, scope="tenant", scope_id=None, status="active", **extra
):
    values = {
        "id": uuid.uuid4(),
        "tenant": tenant,
        "scope": scope,
        "scope_id": scope_id,
        "code": code,
        "status": status,
        "name": f"{code} brand",
        "legal": f"{code} Ltd",
        "address": '{"line1": "1 Road"}',
        "locks": '["legal_name"]',
        "tagline": f"{code} tagline",
        "tz": "Africa/Lagos",
        **extra,
    }
    conn.execute(
        text(
            "INSERT INTO mod_brand.brand_profiles (id, tenant_id, scope_type, scope_id,"
            " profile_code, display_name, legal_name, legal_address, locked_fields,"
            " tagline, default_timezone, primary_hex, status, record_version)"
            " VALUES (:id, :tenant, :scope, :scope_id, :code, :name, :legal,"
            " CAST(:address AS jsonb), CAST(:locks AS jsonb), :tagline, :tz,"
            " '#123456', :status, 7)"
        ),
        values,
    )
    return values["id"]


# ── bp_0003 from existing rows ──────────────────────────────────────────────


@pytest.mark.parametrize("planes", [(ModulePlane.TENANT,), BOTH])
def test_bp0003_copies_each_existing_row_in_as_version_one(planes, tmp_path) -> None:
    from alembic import command

    with scratch(planes, only_through_bp0002=True, tmp=tmp_path) as db:
        setup = db["setup"]
        reseller = uuid.uuid4()
        with setup.begin() as conn:
            t1, t2 = _tenant(conn, "alpha"), _tenant(conn, "bravo")
            ids = {
                "a-tenant": _old_row(conn, t1, "a-tenant"),
                "a-reseller": _old_row(
                    conn, t1, "a-reseller", scope="reseller", scope_id=reseller
                ),
                "a-draft": _old_row(conn, t1, "a-draft", status="draft"),
                "b-tenant": _old_row(conn, t2, "b-tenant"),
            }
            before = {
                row["id"]: dict(row)
                for row in conn.execute(
                    text("SELECT * FROM mod_brand.brand_profiles")
                ).mappings()
            }
        shutil.copyfile(
            BRAND_VERSIONS / "bp_0003_brand_versions.py",
            Path(db["versions"]) / "bp_0003_brand_versions.py",
        )
        command.upgrade(db["cfg"], "heads")

        with setup.connect() as conn:
            heads = {
                r["id"]: dict(r)
                for r in conn.execute(
                    text("SELECT * FROM mod_brand.brand_profiles")
                ).mappings()
            }
            versions = [
                dict(r)
                for r in conn.execute(
                    text("SELECT * FROM mod_brand.brand_profile_versions")
                ).mappings()
            ]
        assert len(versions) == len(heads) == 4
        for head_id, head in heads.items():
            old = before[head_id]
            assert head["record_version"] == 1
            assert {
                k: head[k]
                for k in (
                    "tenant_id",
                    "scope_type",
                    "scope_id",
                    "profile_code",
                    "status",
                )
            } == {
                k: old[k]
                for k in (
                    "tenant_id",
                    "scope_type",
                    "scope_id",
                    "profile_code",
                    "status",
                )
            }
            assert "display_name" not in head and "locked_fields" not in head
            version = next(v for v in versions if v["profile_id"] == head_id)
            assert version["version"] == 1
            assert version["tenant_id"] == old["tenant_id"]
            assert version["status"] == old["status"]
            assert version["saved_by"] == "migration:bp_0003"
            assert version["started_at"] == old["updated_at"]
            for column in (
                "display_name",
                "legal_name",
                "legal_address",
                "locked_fields",
                "tagline",
                "primary_hex",
                "default_timezone",
            ):
                assert version[column] == old[column], column
        assert set(ids.values()) == set(heads)
        with setup.connect() as conn:
            for table in ("brand_profiles", "brand_profile_versions"):
                enabled, forced = conn.execute(
                    text(
                        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                        "WHERE oid = CAST(:t AS regclass)"
                    ),
                    {"t": f"mod_brand.{table}"},
                ).one()
                assert enabled and forced, table
            for privilege, expected in (
                ("SELECT", True),
                ("INSERT", True),
                ("UPDATE", False),
                ("DELETE", False),
            ):
                # The migration role OWNS the table, so it cannot be shown
                # lacking a privilege; the online role is the one that counts.
                roles = (
                    ("app_user",) if expected is False else ("app_user", "app_admin")
                )
                for role in roles:
                    assert (
                        conn.execute(
                            text(
                                "SELECT has_table_privilege(:r, 'mod_brand.brand_profile_versions', :p)"
                            ),
                            {"r": role, "p": privilege},
                        ).scalar()
                        is expected
                    ), (role, privilege)
            indexes = set(
                conn.execute(
                    text(
                        "SELECT indexname FROM pg_indexes WHERE schemaname = 'mod_brand'"
                    )
                ).scalars()
            )
            assert {
                "uq_brand_profiles_one_active_scoped",
                "uq_brand_profiles_one_active_tenantwide",
            } <= indexes
            if ModulePlane.PLATFORM not in planes:
                assert (
                    conn.execute(
                        text("SELECT to_regclass('mod_brand.platform_brand_profiles')")
                    ).scalar()
                    is None
                )


def test_bp0003_refuses_data_with_two_active_profiles_in_one_scope(tmp_path) -> None:
    from alembic import command

    with scratch((ModulePlane.TENANT,), only_through_bp0002=True, tmp=tmp_path) as db:
        with db["setup"].begin() as conn:
            tenant = _tenant(conn, "alpha")
            _old_row(conn, tenant, "one")
            _old_row(conn, tenant, "two")  # both active, same tenant-wide scope
        shutil.copyfile(
            BRAND_VERSIONS / "bp_0003_brand_versions.py",
            Path(db["versions"]) / "bp_0003_brand_versions.py",
        )
        with pytest.raises(RuntimeError, match="more than one active"):
            command.upgrade(db["cfg"], "heads")
        with db["setup"].connect() as conn:
            # nothing changed: still the old shape, still two rows, no history table
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM mod_brand.brand_profiles WHERE display_name IS NOT NULL"
                    )
                ).scalar()
                == 2
            )
            assert (
                conn.execute(
                    text("SELECT to_regclass('mod_brand.brand_profile_versions')")
                ).scalar()
                is None
            )


def test_bp0003_downgrade_restores_values_when_history_is_one_deep(tmp_path) -> None:
    from alembic import command

    with scratch((ModulePlane.TENANT,), only_through_bp0002=True, tmp=tmp_path) as db:
        with db["setup"].begin() as conn:
            _old_row(conn, _tenant(conn, "alpha"), "one")
        shutil.copyfile(
            BRAND_VERSIONS / "bp_0003_brand_versions.py",
            Path(db["versions"]) / "bp_0003_brand_versions.py",
        )
        command.upgrade(db["cfg"], "heads")
        command.downgrade(db["cfg"], "bp_0002_tagline")
        with db["setup"].connect() as conn:
            row = conn.execute(
                text(
                    "SELECT display_name, legal_name, status FROM mod_brand.brand_profiles"
                )
            ).one()
            assert tuple(row) == ("one brand", "one Ltd", "active")
            assert (
                conn.execute(
                    text("SELECT to_regclass('mod_brand.brand_profile_versions')")
                ).scalar()
                is None
            )


def test_bp0003_downgrade_refuses_to_throw_history_away(tmp_path) -> None:
    from alembic import command

    with scratch((ModulePlane.TENANT,)) as db:
        with db["setup"].begin() as conn:
            tenant = _tenant(conn, "alpha")
            head = uuid.uuid4()
            conn.execute(
                text(
                    "INSERT INTO mod_brand.brand_profiles (id, tenant_id, scope_type, profile_code, status, record_version)"
                    " VALUES (:i, :t, 'tenant', 'x', 'draft', 2)"
                ),
                {"i": head, "t": tenant},
            )
            for n in (1, 2):
                conn.execute(
                    text(
                        "INSERT INTO mod_brand.brand_profile_versions (id, tenant_id, profile_id, version,"
                        " started_at, saved_by, status, display_name) VALUES (:i, :t, :p, :n, now(), 'a', 'draft', 'x')"
                    ),
                    {"i": uuid.uuid4(), "t": tenant, "p": head, "n": n},
                )
        with pytest.raises(RuntimeError, match="history"):
            command.downgrade(db["cfg"], "bp_0002_tagline")


# ── the rules, as the online role ───────────────────────────────────────────


def _as(engine_url: str, tenant: uuid.UUID):
    engine = create_engine(engine_url)
    conn = engine.connect()
    trans = conn.begin()
    conn.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tenant)}
    )
    return engine, conn, trans


def _head_and_version(conn, tenant, code="default", status="draft"):
    head = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO mod_brand.brand_profiles (id, tenant_id, scope_type, profile_code, status, record_version)"
            " VALUES (:i, :t, 'tenant', :c, :s, 1)"
        ),
        {"i": head, "t": tenant, "c": code, "s": status},
    )
    conn.execute(
        text(
            "INSERT INTO mod_brand.brand_profile_versions (id, tenant_id, profile_id, version,"
            " started_at, saved_by, status, display_name) VALUES (:i, :t, :p, 1, now(), 'a', :s, 'x')"
        ),
        {"i": uuid.uuid4(), "t": tenant, "p": head, "s": status},
    )
    return head


def test_the_online_role_can_add_and_read_versions_but_never_change_or_remove() -> None:
    with scratch() as db:
        with db["setup"].begin() as conn:
            alpha = _tenant(conn, "alpha")
        engine, conn, trans = _as(db["app_user"], alpha)
        try:
            head = _head_and_version(conn, alpha)
            assert (
                conn.execute(
                    text("SELECT count(*) FROM mod_brand.brand_profile_versions")
                ).scalar()
                == 1
            )
            for statement in (
                "UPDATE mod_brand.brand_profile_versions SET saved_by = 'x'",
                "DELETE FROM mod_brand.brand_profile_versions",
                "TRUNCATE mod_brand.brand_profile_versions",
            ):
                with pytest.raises(ProgrammingError, match="permission denied"):
                    with conn.begin_nested():
                        conn.execute(text(statement))
            assert head
        finally:
            trans.rollback()
            conn.close()
            engine.dispose()


def test_one_tenant_cannot_read_or_write_anothers_versions() -> None:
    with scratch() as db:
        with db["setup"].begin() as conn:
            alpha, bravo = _tenant(conn, "alpha"), _tenant(conn, "bravo")
            _head_and_version(conn, alpha, "a")
            _head_and_version(conn, bravo, "b")
        engine, conn, trans = _as(db["app_user"], alpha)
        try:
            seen = (
                conn.execute(
                    text("SELECT tenant_id FROM mod_brand.brand_profile_versions")
                )
                .scalars()
                .all()
            )
            assert set(seen) == {alpha}
            with pytest.raises(DBAPIError):
                with conn.begin_nested():
                    _head_and_version(conn, bravo, "sneaky")
        finally:
            trans.rollback()
            conn.close()
            engine.dispose()


def test_a_version_cannot_point_at_another_tenants_profile() -> None:
    with scratch() as db:
        with db["setup"].begin() as conn:
            alpha, bravo = _tenant(conn, "alpha"), _tenant(conn, "bravo")
            theirs = _head_and_version(conn, bravo, "b")
        with pytest.raises(DBAPIError):
            with db["setup"].begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO mod_brand.brand_profile_versions (id, tenant_id, profile_id, version,"
                        " started_at, saved_by, status, display_name) VALUES (:i, :t, :p, 2, now(), 'a', 'draft', 'x')"
                    ),
                    {"i": uuid.uuid4(), "t": alpha, "p": theirs},
                )


def test_postgresql_allows_one_active_profile_per_scope_and_both_scope_kinds() -> None:
    with scratch() as db:
        with db["setup"].begin() as conn:
            tenant = _tenant(conn, "alpha")
            reseller = uuid.uuid4()

            def head(code, status, scope_id):
                conn.execute(
                    text(
                        "INSERT INTO mod_brand.brand_profiles (id, tenant_id, scope_type, scope_id,"
                        " profile_code, status, record_version) VALUES (:i, :t, :s, :sid, :c, :st, 1)"
                    ),
                    {
                        "i": uuid.uuid4(),
                        "t": tenant,
                        "s": "reseller" if scope_id else "tenant",
                        "sid": scope_id,
                        "c": code,
                        "st": status,
                    },
                )

            head("t1", "active", None)
            head("t2", "draft", None)
            head("t3", "retired", None)  # drafts and retired do not count
            head("r1", "active", reseller)
            head("r2", "retired", reseller)
        for scope_id, code in ((None, "t-dup"), (reseller, "r-dup")):
            with pytest.raises(DBAPIError, match="uq_brand_profiles_one_active"):
                with db["setup"].begin() as conn:
                    conn.execute(
                        text(
                            "INSERT INTO mod_brand.brand_profiles (id, tenant_id, scope_type, scope_id,"
                            " profile_code, status, record_version) VALUES (:i, :t, :s, :sid, :c, 'active', 1)"
                        ),
                        {
                            "i": uuid.uuid4(),
                            "t": tenant,
                            "s": "reseller" if scope_id else "tenant",
                            "sid": scope_id,
                            "c": code,
                        },
                    )


def test_the_service_runs_as_the_online_role_with_history_and_as_of(
    kept_catalogues: None,
) -> None:
    from dotmac_brand_profiles import (
        LockedFieldError,
        ProfileFields,
        StaleVersionError,
        UpsertTenantProfileCommand,
        activate_tenant_profile,
        list_versions,
        module,
        resolve_for_tenant,
        upsert_tenant_profile,
    )
    from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
    from sqlalchemy.orm import Session

    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    with scratch() as db:
        with db["setup"].begin() as conn:
            tenant = _tenant(conn, "alpha")
        engine = create_engine(db["app_user"])
        session = Session(engine)
        session.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(tenant)},
        )

        def save(
            code, scope, scope_id=None, *, expected=None, above=(), lock=(), **fields
        ):
            return upsert_tenant_profile(
                session,
                UpsertTenantProfileCommand(
                    command_id=uuid.uuid4().hex,
                    tenant_id=tenant,
                    scope_type=scope,
                    scope_id=scope_id,
                    profile_code=code,
                    fields=ProfileFields(display_name="Acme", **fields),
                    saved_by="alice",
                    expected_version=expected,
                    above=above,
                    lock=lock,
                ),
            )

        try:
            pid = save("t", "tenant", support_phone="1", lock=["support_phone"])
            activate_tenant_profile(
                session,
                command_id=uuid.uuid4().hex,
                tenant_id=tenant,
                profile_id=pid,
                saved_by="alice",
                expected_version=1,
            )
            session.commit()
            mark = datetime.now(UTC)
            time.sleep(0.05)
            save("t", "tenant", expected=2, support_phone="2", lock=["support_phone"])
            session.commit()
            assert [
                v.version
                for v in list_versions(session, tenant_id=tenant, profile_id=pid)
            ] == [3, 2, 1]
            assert (
                resolve_for_tenant(
                    session, tenant_id=tenant, chain=[("tenant", None)]
                ).get("support_phone")
                == "2"
            )
            then = resolve_for_tenant(
                session, tenant_id=tenant, chain=[("tenant", None)], as_of=mark
            )
            assert then.get("support_phone") == "1"
            with pytest.raises(StaleVersionError):
                save("t", "tenant", expected=1, support_phone="3")
            session.rollback()
            reseller = uuid.uuid4()
            with pytest.raises(LockedFieldError):
                save(
                    "r",
                    "reseller",
                    reseller,
                    above=[("tenant", None)],
                    support_phone="x",
                )
            session.rollback()
        finally:
            session.close()
            engine.dispose()

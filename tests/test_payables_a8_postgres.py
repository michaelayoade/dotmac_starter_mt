"""PostgreSQL canaries for supplier profiles (pa_0008).

Every database rule is proved by direct SQL as ``app_user`` (or as the migration
role where the point is the foreign key), never through the service, so a rule
removed from the migration fails here even if the service still enforces it.
"""

from __future__ import annotations

import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from tests.test_accounting_payables_isolation import _seed_tenants
from tests.test_accounting_payables_isolation import migrated_finance as _fixture

migrated_finance = _fixture

_TABLE = "mod_payables.supplier_profiles"
_IMMUTABLE = ("id", "tenant_id", "party_id", "created_at")
_REQUIRED = {
    "supplier_kind": "vendor",
    "payment_terms_days": 30,
    "currency_code": "NGN",
}


def _seed_party(
    admin_url: str, tenant: uuid.UUID, name: str = "Example Co"
) -> uuid.UUID:
    party = uuid.uuid4()
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.parties "
                "(id, tenant_id, party_type, display_name, is_active) "
                "VALUES (:id, :tenant, 'organization', :name, true)"
            ),
            {"id": party, "tenant": tenant, "name": name},
        )
    engine.dispose()
    return party


def _insert_sql(columns: list[str]) -> str:
    names = ", ".join(columns)
    values = ", ".join(f":{name}" for name in columns)
    return f"INSERT INTO {_TABLE} ({names}) VALUES ({values})"  # noqa: S608


def _insert(
    conn,
    tenant: uuid.UUID,
    party: uuid.UUID,
    code: str = "SUP-001",
    **overrides: object,
) -> uuid.UUID:
    row_id = uuid.uuid4()
    params: dict[str, object] = {
        "id": row_id,
        "tenant_id": tenant,
        "party_id": party,
        "code": code,
        **_REQUIRED,
        **overrides,
    }
    conn.execute(text(_insert_sql(sorted(params))), params)
    return row_id


def _as_app(app_url: str, tenant: uuid.UUID):
    engine = create_engine(app_url)
    conn = engine.connect()
    conn.execute(
        text("SELECT set_config('app.current_tenant', :t, false)"), {"t": str(tenant)}
    )
    # Commit so the session-level setting survives a later rollback and so the
    # caller can open its own explicit transaction.
    conn.commit()
    return engine, conn


def _admin_insert(admin_url: str, tenant: uuid.UUID, party: uuid.UUID, **kw):
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        row_id = _insert(conn, tenant, party, **kw)
    engine.dispose()
    return row_id


def test_table_has_forced_rls_a_tenant_policy_and_no_foreign_columns(
    migrated_finance: tuple[str, str],
) -> None:
    admin_url, _ = migrated_finance
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        enabled, forced = conn.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE oid = 'mod_payables.supplier_profiles'::regclass"
            )
        ).one()
        assert (enabled, forced) == (True, True)
        policies = conn.scalars(
            text(
                "SELECT policyname FROM pg_policies WHERE schemaname='mod_payables' "
                "AND tablename='supplier_profiles'"
            )
        ).all()
        assert policies == ["supplier_profiles_tenant_isolation"]
        columns = set(
            conn.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns WHERE "
                    "table_schema='mod_payables' AND table_name='supplier_profiles'"
                )
            )
        )
    engine.dispose()
    assert columns
    for word in ("email", "phone", "bank", "iban", "account_number"):
        assert not [c for c in columns if word in c], word
    assert not {"name", "display_name", "legal_name", "trading_name"} & columns


def test_app_user_privileges_are_exact_and_public_holds_nothing(
    migrated_finance: tuple[str, str],
) -> None:
    admin_url, _ = migrated_finance
    engine = create_engine(admin_url)
    with engine.connect() as conn:

        def table_priv(privilege: str) -> bool:
            return bool(
                conn.scalar(
                    text("SELECT has_table_privilege('app_user', :t, :p)"),
                    {"t": _TABLE, "p": privilege},
                )
            )

        assert table_priv("SELECT") and table_priv("INSERT")
        assert not table_priv("DELETE")
        assert not table_priv("TRUNCATE")
        assert not table_priv("UPDATE")  # only per column, below

        def column_update(column: str) -> bool:
            return bool(
                conn.scalar(
                    text("SELECT has_column_privilege('app_user', :t, :c, 'UPDATE')"),
                    {"t": _TABLE, "c": column},
                )
            )

        for column in _IMMUTABLE:
            assert not column_update(column), column
        for column in ("code", "tax_number", "is_active", "updated_at", "contact_name"):
            assert column_update(column), column
        public_table = conn.scalar(
            text(
                "SELECT count(*) FROM pg_class c, LATERAL aclexplode(c.relacl) a "
                "WHERE c.oid = 'mod_payables.supplier_profiles'::regclass "
                "AND a.grantee = 0"
            )
        )
        public_columns = conn.scalar(
            text(
                "SELECT count(*) FROM pg_attribute t, LATERAL aclexplode(t.attacl) a "
                "WHERE t.attrelid = 'mod_payables.supplier_profiles'::regclass "
                "AND a.grantee = 0"
            )
        )
    engine.dispose()
    assert (public_table, public_columns) == (0, 0)


def test_app_user_cannot_delete_or_change_party_tenant_or_id(
    migrated_finance: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_finance
    tenant_a, _ = _seed_tenants(admin_url)
    party = _seed_party(admin_url, tenant_a)
    other_party = _seed_party(admin_url, tenant_a, "Second Co")
    row_id = _admin_insert(admin_url, tenant_a, party)

    def attempt(sql: str, **params: object) -> None:
        engine, conn = _as_app(app_url, tenant_a)
        try:
            with pytest.raises(DBAPIError, match="permission denied"):
                conn.execute(text(sql), {"id": row_id, **params})
        finally:
            conn.close()
            engine.dispose()

    attempt(f"UPDATE {_TABLE} SET party_id = :p WHERE id = :id", p=other_party)  # noqa: S608
    attempt(f"UPDATE {_TABLE} SET tenant_id = :p WHERE id = :id", p=uuid.uuid4())  # noqa: S608
    attempt(f"UPDATE {_TABLE} SET id = :p WHERE id = :id", p=uuid.uuid4())  # noqa: S608
    attempt(f"UPDATE {_TABLE} SET created_at = now() WHERE id = :id")  # noqa: S608
    attempt(f"DELETE FROM {_TABLE} WHERE id = :id")  # noqa: S608
    attempt(f"TRUNCATE {_TABLE}")

    # A permitted column still updates, so the refusals above are about the column.
    engine, conn = _as_app(app_url, tenant_a)
    with conn.begin():
        result = conn.execute(
            text(f"UPDATE {_TABLE} SET is_active = false WHERE id = :id"),  # noqa: S608
            {"id": row_id},
        )
        assert result.rowcount == 1
    conn.close()
    engine.dispose()


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"supplier_kind": "reseller"}, "ck_supplier_profiles_kind"),
        ({"payment_terms_days": -1}, "ck_supplier_profiles_terms"),
        ({"currency_code": "n g"}, "ck_supplier_profiles_currency"),
        ({"currency_code": "ngn"}, "ck_supplier_profiles_currency"),
        ({"currency_code": "NG"}, "ck_supplier_profiles_currency"),
        ({"code": " SUP-001"}, "ck_supplier_profiles_code"),
        ({"code": ""}, "ck_supplier_profiles_code"),
        ({"code": "SUP-001\t"}, "ck_supplier_profiles_code"),
        ({"code": "\tSUP-001"}, "ck_supplier_profiles_code"),
        ({"code": "\t"}, "ck_supplier_profiles_code"),
        ({"code": "SUP-001\u00a0"}, "ck_supplier_profiles_code"),
        ({"code": "SUP-001\u3000"}, "ck_supplier_profiles_code"),
        ({"currency_code": "N N"}, "ck_supplier_profiles_currency"),
        ({"currency_code": "NG\t"}, "ck_supplier_profiles_currency"),
        ({"currency_code": "N\u00d1N"}, "ck_supplier_profiles_currency"),
        (
            {"supplier_kind": "related_party", "is_related_party": False},
            "ck_supplier_profiles_related_kind",
        ),
        (
            {"related_party_relationship": "director", "is_related_party": False},
            "ck_supplier_profiles_related_text",
        ),
    ],
)
def test_each_check_refuses_its_bad_row_when_written_directly(
    migrated_finance: tuple[str, str], overrides: dict[str, object], constraint: str
) -> None:
    admin_url, app_url = migrated_finance
    tenant_a, _ = _seed_tenants(admin_url)
    party = _seed_party(admin_url, tenant_a)
    engine, conn = _as_app(app_url, tenant_a)
    try:
        with pytest.raises(IntegrityError, match=constraint):
            with conn.begin():
                _insert(conn, tenant_a, party, **overrides)
    finally:
        conn.close()
        engine.dispose()


def test_unique_code_and_one_profile_per_party_and_shared_tax_numbers(
    migrated_finance: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_finance
    tenant_a, _ = _seed_tenants(admin_url)
    party_one = _seed_party(admin_url, tenant_a, "One Co")
    party_two = _seed_party(admin_url, tenant_a, "Two Co")
    party_three = _seed_party(admin_url, tenant_a, "Three Co")
    party_four = _seed_party(admin_url, tenant_a, "Four Co")
    engine, conn = _as_app(app_url, tenant_a)
    try:
        with conn.begin():
            _insert(conn, tenant_a, party_one, "SUP-1", tax_number="TIN-0000-1234")
            # Two suppliers may share a tax number: duplicates are reported only.
            _insert(conn, tenant_a, party_two, "SUP-2", tax_number="TIN-0000-1234")
            # Withholding on with no code is allowed by the database on purpose.
            _insert(conn, tenant_a, party_three, "SUP-3", withholding_applicable=True)
        with pytest.raises(IntegrityError, match="uq_supplier_profiles_tenant_code"):
            with conn.begin():
                _insert(conn, tenant_a, party_four, "SUP-1")
        with pytest.raises(IntegrityError, match="uq_supplier_profiles_tenant_party"):
            with conn.begin():
                _insert(conn, tenant_a, party_one, "SUP-9")
    finally:
        conn.close()
        engine.dispose()


def test_another_tenants_rows_are_invisible_and_cannot_be_written(
    migrated_finance: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_finance
    tenant_a, tenant_b = _seed_tenants(admin_url)
    party_a = _seed_party(admin_url, tenant_a)
    party_b = _seed_party(admin_url, tenant_b)
    row_a = _admin_insert(admin_url, tenant_a, party_a, code="SUP-A")
    engine, conn = _as_app(app_url, tenant_b)
    try:
        assert conn.scalar(text(f"SELECT count(*) FROM {_TABLE}")) == 0  # noqa: S608
        conn.commit()
        with conn.begin():
            updated = conn.execute(
                text(f"UPDATE {_TABLE} SET is_active = false WHERE id = :id"),  # noqa: S608
                {"id": row_a},
            )
            assert updated.rowcount == 0
        # The policy's WITH CHECK refuses a row for another tenant. The Party is a
        # fresh one with no profile, so no unique constraint can be what refuses it.
        fresh_party_a = _seed_party(admin_url, tenant_a, "Fresh Co")
        with pytest.raises(DBAPIError, match="row-level security"):
            with conn.begin():
                _insert(conn, tenant_a, fresh_party_a, "SUP-FORGED")
        with conn.begin():
            _insert(conn, tenant_b, party_b, "SUP-B")
    finally:
        conn.close()
        engine.dispose()


def test_a_party_of_another_tenant_is_refused_by_the_foreign_key_itself(
    migrated_finance: tuple[str, str],
) -> None:
    # Run as the migration role (RLS does not apply to it), so the refusal can only
    # come from the composite key, not from the policy hiding the party.
    admin_url, _ = migrated_finance
    tenant_a, tenant_b = _seed_tenants(admin_url)
    party_b = _seed_party(admin_url, tenant_b)
    engine = create_engine(admin_url)
    try:
        with pytest.raises(IntegrityError, match="fk_supplier_profiles_tenant_party"):
            with engine.begin() as conn:
                _insert(conn, tenant_a, party_b)
        # A party can not be deleted while a profile points at it.
        party_a = _seed_party(admin_url, tenant_a)
        with engine.begin() as conn:
            _insert(conn, tenant_a, party_a, "SUP-OK")
        with pytest.raises(IntegrityError, match="fk_supplier_profiles_tenant_party"):
            with engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM public.parties WHERE id = :id"), {"id": party_a}
                )
    finally:
        engine.dispose()


def test_pa_0008_downgrade_is_allowed_empty_refused_once_populated_and_reupgrades(
    migrated_finance: tuple[str, str],
) -> None:
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    admin_url, _ = migrated_finance
    tenant_a, _ = _seed_tenants(admin_url)
    party = _seed_party(admin_url, tenant_a)
    migration = import_module(
        "dotmac_payables.migrations.versions.pa_0008_supplier_profiles"
    )
    assert migration.down_revision == "pa_0007_separation_policy"
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        transaction = conn.begin()
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()  # empty: allowed
            assert conn.scalar(text(f"SELECT to_regclass('{_TABLE}')")) is None
            migration.upgrade()  # from the a7 shape forwards
        assert conn.scalar(text(f"SELECT to_regclass('{_TABLE}')")) is not None
        assert conn.scalar(
            text(
                "SELECT relforcerowsecurity FROM pg_class "
                "WHERE oid = 'mod_payables.supplier_profiles'::regclass"
            )
        )
        transaction.rollback()
    _admin_insert(admin_url, tenant_a, party)
    with engine.connect() as conn:
        transaction = conn.begin()
        with Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(RuntimeError, match="forward correction"):
                migration.downgrade()
        transaction.rollback()
    engine.dispose()


def test_service_on_postgres_maps_errors_and_never_searches_by_tax_number(
    migrated_finance: tuple[str, str],
) -> None:
    from dotmac_payables import models, service
    from dotmac_payables.contracts import (
        Conflict,
        NotFound,
        SupplierKind,
        SupplierProfileInput,
    )

    admin_url, app_url = migrated_finance
    tenant_a, tenant_b = _seed_tenants(admin_url)
    party_a = _seed_party(admin_url, tenant_a, "Example Fibre Ltd")
    party_a2 = _seed_party(admin_url, tenant_a, "Second Example Ltd")
    party_b = _seed_party(admin_url, tenant_b, "Other Tenant Co")
    tax, contact = "TIN-0000-1234", "Pat Example"
    scope = TenantScope(tenant_a)
    profile = SupplierProfileInput(
        code="SUP-001",
        supplier_kind=SupplierKind.VENDOR,
        payment_terms_days=30,
        currency_code="NGN",
        tax_number=tax,
        contact_name=contact,
    )
    engine = create_engine(app_url)
    with Session(engine) as db:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant_a)},
        )
        record = service.create_supplier_profile(
            db, scope=scope, party_id=party_a, profile=profile
        )
        assert record.display_name == "Example Fibre Ltd"
        with pytest.raises(NotFound):
            service.create_supplier_profile(
                db, scope=scope, party_id=party_b, profile=profile
            )
        # Searching by the full tax number, or its tail, finds nothing.
        for guess in (tax, tax[-4:]):
            assert (
                service.list_supplier_profiles(db, scope=scope, search=guess).items
                == ()
            )
        assert (
            service.list_supplier_profiles(db, scope=scope, search="fibre").total == 1
        )
        # A race past the pre-check reaches the database; the refusal carries no
        # row value and no chained database error.
        clash = models.SupplierProfile(
            id=uuid.uuid4(),
            tenant_id=tenant_a,
            party_id=party_a2,
            code="SUP-001",
            supplier_kind="vendor",
            payment_terms_days=1,
            currency_code="NGN",
            tax_number=tax,
            contact_name=contact,
        )
        with pytest.raises(Conflict) as raised:
            service._write_profile(db, lambda: db.add(clash))
        assert raised.value.code == "supplier_code_taken"
        assert raised.value.__cause__ is None
        for secret in (tax, contact, "Key ("):
            assert secret not in str(raised.value)
        db.rollback()
    engine.dispose()


def test_the_full_acl_is_exactly_the_intended_grants(
    migrated_finance: tuple[str, str],
) -> None:
    from importlib import import_module

    migration = import_module(
        "dotmac_payables.migrations.versions.pa_0008_supplier_profiles"
    )
    admin_url, _ = migrated_finance
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        table = {
            (grantee, privilege)
            for grantee, privilege in conn.execute(
                text(
                    "SELECT CASE a.grantee WHEN 0 THEN 'PUBLIC' "
                    "ELSE pg_get_userbyid(a.grantee) END, a.privilege_type "
                    "FROM pg_class c, LATERAL aclexplode(c.relacl) a "
                    "WHERE c.oid = 'mod_payables.supplier_profiles'::regclass "
                    "AND a.grantee <> c.relowner"
                )
            )
        }
        columns = {
            (column, grantee, privilege)
            for column, grantee, privilege in conn.execute(
                text(
                    "SELECT t.attname, CASE a.grantee WHEN 0 THEN 'PUBLIC' "
                    "ELSE pg_get_userbyid(a.grantee) END, a.privilege_type "
                    "FROM pg_attribute t, LATERAL aclexplode(t.attacl) a "
                    "WHERE t.attrelid = 'mod_payables.supplier_profiles'::regclass "
                    "AND a.grantee <> (SELECT relowner FROM pg_class "
                    "WHERE oid = t.attrelid)"
                )
            )
        }
    engine.dispose()
    # No other role, no REFERENCES, TRIGGER, DELETE or TRUNCATE, nothing to PUBLIC.
    assert table == {("app_user", "SELECT"), ("app_user", "INSERT")}
    assert columns == {
        (column, "app_user", "UPDATE") for column in migration._UPDATABLE
    }


def test_downgrade_fails_closed_for_a_role_that_cannot_bypass_row_security(
    migrated_finance: tuple[str, str],
) -> None:
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from tests.test_accounting_payables_isolation import _superuser_url, _url_for

    admin_url, _ = migrated_finance
    tenant_a, _ = _seed_tenants(admin_url)
    party = _seed_party(admin_url, tenant_a)
    _admin_insert(admin_url, tenant_a, party)
    migration = import_module(
        "dotmac_payables.migrations.versions.pa_0008_supplier_profiles"
    )
    role = f"a8_probe_{uuid.uuid4().hex[:10]}"
    super_url = _url_for(_superuser_url(), admin_url.rpartition("/")[2])
    # AUTOCOMMIT only for the cluster-level role setup; the downgrade attempt runs
    # in a real transaction so `SET LOCAL ROLE` applies and nothing can persist.
    setup = create_engine(super_url, isolation_level="AUTOCOMMIT")
    probe = create_engine(super_url)
    try:
        with setup.connect() as conn:
            conn.execute(text(f"CREATE ROLE {role} NOLOGIN NOBYPASSRLS INHERIT"))
            conn.execute(text(f"GRANT app_admin TO {role}"))
        with probe.connect() as conn:
            transaction = conn.begin()
            conn.execute(text(f"SET LOCAL ROLE {role}"))
            # With no tenant set, FORCE RLS shows this role zero rows. Without
            # `row_security = off` the guard would read "empty" and drop the table
            # and its data; with it, PostgreSQL errors instead.
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(DBAPIError, match="row-level security"):
                    migration.downgrade()
            transaction.rollback()
        with probe.connect() as conn:
            assert conn.scalar(
                text("SELECT to_regclass('mod_payables.supplier_profiles')")
            )
            assert conn.scalar(text(f"SELECT count(*) FROM {_TABLE}")) == 1  # noqa: S608
    finally:
        with setup.connect() as conn:
            conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        setup.dispose()
        probe.dispose()


def test_service_update_path_runs_on_postgres(
    migrated_finance: tuple[str, str],
) -> None:
    from dotmac_payables import service
    from dotmac_payables.contracts import (
        NotFound,
        SupplierKind,
        SupplierProfileInput,
    )

    admin_url, app_url = migrated_finance
    tenant_a, tenant_b = _seed_tenants(admin_url)
    party = _seed_party(admin_url, tenant_a, "Example Fibre Ltd")
    scope = TenantScope(tenant_a)
    tax = "TIN-0000-1234"
    profile = SupplierProfileInput(
        code="SUP-001",
        supplier_kind=SupplierKind.VENDOR,
        payment_terms_days=30,
        currency_code="NGN",
        tax_number=tax,
        contact_name="Pat Example",
    )
    engine = create_engine(app_url)

    def session(tenant: uuid.UUID) -> Session:
        db = Session(engine)
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant)},
        )
        return db

    with session(tenant_a) as db:
        record = service.create_supplier_profile(
            db, scope=scope, party_id=party, profile=profile
        )
        db.commit()
    with session(tenant_a) as db:
        # Revise keeps the stored number when the input has none, on column grants.
        change = service.revise_supplier_profile(
            db,
            scope=scope,
            profile_id=record.id,
            profile=SupplierProfileInput(
                code="SUP-001",
                supplier_kind=SupplierKind.VENDOR,
                payment_terms_days=45,
                currency_code="NGN",
                contact_name="Pat Example",
            ),
        )
        assert change.changed_fields == ("payment_terms_days",)
        assert service.set_supplier_active(
            db, scope=scope, profile_id=record.id, active=False
        ).changed_fields == ("is_active",)
        db.commit()
    with session(tenant_a) as db:
        got = service.get_supplier_profile(db, scope=scope, profile_id=record.id)
        assert (got.payment_terms_days, got.is_active) == (45, False)
        assert got.tax_number_suffix == tax[-4:]
        assert tax not in repr(got)
        assert (
            service.read_supplier_tax_number(db, scope=scope, profile_id=record.id)
            == tax
        )
        cleared = service.revise_supplier_profile(
            db,
            scope=scope,
            profile_id=record.id,
            profile=SupplierProfileInput(
                code="SUP-001",
                supplier_kind=SupplierKind.VENDOR,
                payment_terms_days=45,
                currency_code="NGN",
                contact_name="Pat Example",
            ),
            clear_tax_number=True,
        )
        assert cleared.changed_fields == ("tax_number",)
        assert (
            service.read_supplier_tax_number(db, scope=scope, profile_id=record.id)
            is None
        )
        db.commit()
    with session(tenant_b) as db:
        with pytest.raises(NotFound):
            service.get_supplier_profile(
                db, scope=TenantScope(tenant_b), profile_id=record.id
            )
        with pytest.raises(NotFound):
            service.read_supplier_tax_number(
                db, scope=TenantScope(tenant_b), profile_id=record.id
            )
    engine.dispose()


def test_a_second_revise_waits_for_the_first_and_then_works_on_the_fresh_row(
    migrated_finance: tuple[str, str],
) -> None:
    import threading

    from dotmac_payables import service
    from dotmac_payables.contracts import SupplierKind, SupplierProfileInput

    admin_url, app_url = migrated_finance
    tenant_a, _ = _seed_tenants(admin_url)
    party = _seed_party(admin_url, tenant_a)
    row_id = _admin_insert(admin_url, tenant_a, party)  # SUP-001, vendor, 30, NGN
    scope = TenantScope(tenant_a)

    def profile(terms: int) -> SupplierProfileInput:
        return SupplierProfileInput(
            code="SUP-001",
            supplier_kind=SupplierKind.VENDOR,
            payment_terms_days=terms,
            currency_code="NGN",
        )

    engine = create_engine(app_url)

    def session() -> Session:
        db = Session(engine)
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant_a)},
        )
        return db

    first = session()
    result: dict[str, object] = {}
    try:
        first_change = service.revise_supplier_profile(
            first, scope=scope, profile_id=row_id, profile=profile(45)
        )
        assert first_change.changed_fields == ("payment_terms_days",)

        def second() -> None:
            with session() as db:
                # Asks for 45, the value the first session is about to commit. A
                # stale read (30) would report a change; the locked, refreshed row
                # reports none.
                result["change"] = service.revise_supplier_profile(
                    db, scope=scope, profile_id=row_id, profile=profile(45)
                )
                db.commit()

        worker = threading.Thread(target=second)
        worker.start()
        worker.join(timeout=2)
        assert worker.is_alive(), "the second revise must wait for the row lock"
        first.commit()
        worker.join(timeout=20)
        assert not worker.is_alive()
    finally:
        first.close()
        engine.dispose()
    assert result["change"].changed_fields == ()  # type: ignore[attr-defined]

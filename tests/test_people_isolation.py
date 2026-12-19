"""Real-PostgreSQL isolation and temporal-integrity canaries for dotmac-people."""

from __future__ import annotations

import os
import re
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_people.contracts import (
    Conflict,
    EmploymentTypeQuery,
    ReconcileAction,
    ReconcileEmploymentType,
)
from dotmac_people.service import list_employment_types, reconcile_employment_type
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from alembic.config import Config

REPO_ROOT = Path(__file__).resolve().parent.parent
KERNEL_VERSIONS = (
    REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)
ASSEMBLY_VERSIONS = REPO_ROOT / "alembic/versions"
PEOPLE_VERSIONS = (
    REPO_ROOT / "packages/dotmac-people/src/dotmac_people/migrations/versions"
)
TABLES = (
    "employees",
    "departments",
    "designations",
    "employment_types",
    "positions",
    "position_assignments",
    "grades",
    "locations",
)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — the RLS canary needs PostgreSQL")
    return url


def _url_for(base_url: str, dbname: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        host = userhost.rpartition("@")[2]
        scheme_userhost = f"{scheme}://{user}@{host}"
    return f"{scheme_userhost}/{dbname}"


def _alembic_config(people_versions: Path, admin_url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations",
        f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {people_versions}",
    )
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    return cfg


@contextmanager
def _migrated_database(people_versions: Path) -> Iterator[tuple[str, str]]:
    superuser = _superuser_url()
    name = f"people_rls_{uuid.uuid4().hex[:12]}"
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
        from alembic import command

        command.upgrade(_alembic_config(people_versions, admin_url), "heads")
        yield admin_url, _url_for(superuser, name, user="app_user")
    finally:
        with server.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


@pytest.fixture
def migrated_people() -> Iterator[tuple[str, str]]:
    with _migrated_database(PEOPLE_VERSIONS) as urls:
        yield urls


@pytest.fixture
def migrated_people_a2(tmp_path: Path) -> Iterator[tuple[str, str]]:
    """A database at the published a2 schema: only pe_0001 is on disk."""
    a2_versions = tmp_path / "people_a2_versions"
    a2_versions.mkdir()
    shutil.copy(PEOPLE_VERSIONS / "__init__.py", a2_versions / "__init__.py")
    shutil.copy(
        PEOPLE_VERSIONS / "pe_0001_people_directory.py",
        a2_versions / "pe_0001_people_directory.py",
    )
    with _migrated_database(a2_versions) as urls:
        yield urls


def _seed_plane(admin_url: str, *, grading: bool = True) -> tuple[uuid.UUID, uuid.UUID]:
    """Seed two tenants; ``grading=False`` fits the a2 schema (no grades/locations)."""
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            for tenant, slug in ((tenant_a, "alpha"), (tenant_b, "bravo")):
                party = uuid.uuid4()
                department = uuid.uuid4()
                designation = uuid.uuid4()
                employment_type = uuid.uuid4()
                employee = uuid.uuid4()
                position = uuid.uuid4()
                assignment = uuid.uuid4()
                grade = uuid.uuid4()
                location = uuid.uuid4()
                conn.execute(
                    text(
                        "INSERT INTO public.tenants (id, slug, name) "
                        "VALUES (:id, :slug, :name)"
                    ),
                    {"id": tenant, "slug": slug, "name": slug.title()},
                )
                conn.execute(
                    text(
                        "INSERT INTO public.parties "
                        "(id, tenant_id, party_type, display_name) "
                        "VALUES (:id, :tenant, 'person', :name)"
                    ),
                    {"id": party, "tenant": tenant, "name": f"{slug} employee"},
                )
                conn.execute(
                    text(
                        "INSERT INTO public.party_persons "
                        "(party_id, first_name, last_name) "
                        "VALUES (:id, :name, 'Employee')"
                    ),
                    {"id": party, "name": slug.title()},
                )
                for table, row_id, code, label in (
                    ("departments", department, f"{slug}-dept", "department"),
                    ("designations", designation, f"{slug}-des", "designation"),
                    (
                        "employment_types",
                        employment_type,
                        f"{slug}-type",
                        "employment type",
                    ),
                ):
                    conn.execute(
                        text(
                            f"INSERT INTO mod_people.{table} "  # noqa: S608
                            "(id, tenant_id, code, name) "
                            "VALUES (:id, :tenant, :code, :name)"
                        ),
                        {
                            "id": row_id,
                            "tenant": tenant,
                            "code": code,
                            "name": f"{slug} {label}",
                        },
                    )
                if grading:
                    for table, row_id, code, label in (
                        ("grades", grade, f"{slug}-grade", "grade"),
                        ("locations", location, f"{slug}-loc", "location"),
                    ):
                        conn.execute(
                            text(
                                f"INSERT INTO mod_people.{table} "  # noqa: S608
                                "(id, tenant_id, code, name) "
                                "VALUES (:id, :tenant, :code, :name)"
                            ),
                            {
                                "id": row_id,
                                "tenant": tenant,
                                "code": code,
                                "name": f"{slug} {label}",
                            },
                        )
                extra_columns = ", grade_id, location_id" if grading else ""
                extra_values = ", :grade, :location" if grading else ""
                params = {
                    "id": employee,
                    "tenant": tenant,
                    "party": party,
                    "code": f"{slug}-emp",
                    "department": department,
                    "designation": designation,
                    "employment_type": employment_type,
                }
                if grading:
                    params.update({"grade": grade, "location": location})
                conn.execute(
                    text(
                        "INSERT INTO mod_people.employees "  # noqa: S608
                        "(id, tenant_id, party_id, employee_code, department_id, "
                        f"designation_id, employment_type_id{extra_columns}, "
                        "date_of_joining, status) "
                        "VALUES (:id, :tenant, :party, :code, :department, "
                        f":designation, :employment_type{extra_values}, "
                        "DATE '2026-01-01', 'ACTIVE')"
                    ),
                    params,
                )
                conn.execute(
                    text(
                        "INSERT INTO mod_people.positions "
                        "(id, tenant_id, code, name, department_id, designation_id) "
                        "VALUES (:id, :tenant, :code, :name, :department, :designation)"
                    ),
                    {
                        "id": position,
                        "tenant": tenant,
                        "code": f"{slug}-pos",
                        "name": f"{slug} position",
                        "department": department,
                        "designation": designation,
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO mod_people.position_assignments "
                        "(id, tenant_id, employee_id, position_id, "
                        "assignment_type, start_date) VALUES "
                        "(:id, :tenant, :employee, :position, 'PRIMARY', "
                        "DATE '2026-01-01')"
                    ),
                    {
                        "id": assignment,
                        "tenant": tenant,
                        "employee": employee,
                        "position": position,
                    },
                )
    finally:
        engine.dispose()
    return tenant_a, tenant_b


def test_every_table_is_forced_and_has_exactly_the_tenant_policy(
    migrated_people: tuple[str, str],
) -> None:
    admin_url, _ = migrated_people
    engine = create_engine(admin_url)
    try:
        with engine.connect() as conn:
            for table in TABLES:
                enabled, forced = conn.execute(
                    text(
                        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                        "WHERE oid = CAST(:table AS regclass)"
                    ),
                    {"table": f"mod_people.{table}"},
                ).one()
                assert enabled and forced, table
                policies = list(
                    conn.execute(
                        text(
                            "SELECT policyname FROM pg_policies "
                            "WHERE schemaname = 'mod_people' AND tablename = :table"
                        ),
                        {"table": table},
                    ).scalars()
                )
                assert policies == [f"{table}_tenant_isolation"]
                assert not conn.execute(
                    text(
                        "SELECT has_table_privilege("
                        "'platform_api', CAST(:table AS text), 'SELECT')"
                    ),
                    {"table": f"mod_people.{table}"},
                ).scalar_one()
    finally:
        engine.dispose()


def test_real_app_user_connection_sees_only_its_tenant_on_all_eight_tables(
    migrated_people: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_people
    tenant_a, tenant_b = _seed_plane(admin_url)
    engine = create_engine(app_url)
    try:
        for tenant in (tenant_a, tenant_b):
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT set_config('app.current_tenant', :tenant, true)"),
                    {"tenant": str(tenant)},
                )
                for table in TABLES:
                    tenants = set(
                        conn.execute(
                            text(f"SELECT tenant_id FROM mod_people.{table}")  # noqa: S608
                        ).scalars()
                    )
                    assert tenants == {tenant}, table
    finally:
        engine.dispose()


def test_app_user_cannot_insert_for_another_tenant(
    migrated_people: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_people
    tenant_a, tenant_b = _seed_plane(admin_url)
    engine = create_engine(app_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.current_tenant', :tenant, true)"),
                {"tenant": str(tenant_b)},
            )
            with pytest.raises(DBAPIError, match="row-level security"):
                conn.execute(
                    text(
                        "INSERT INTO mod_people.departments "
                        "(id, tenant_id, code, name) "
                        "VALUES (:id, :tenant, 'INTRUDE', 'Intrude')"
                    ),
                    {"id": uuid.uuid4(), "tenant": tenant_a},
                )
    finally:
        engine.dispose()


def test_employment_type_reconcile_conflict_preserves_rls_scope_and_transaction(
    migrated_people: tuple[str, str],
) -> None:
    """A hidden cross-tenant UUID collision rolls back only its savepoint."""
    admin_url, app_url = migrated_people
    tenant_a, tenant_b = _seed_plane(admin_url)
    admin = create_engine(admin_url)
    try:
        with admin.connect() as conn:
            tenant_b_type = conn.execute(
                text(
                    "SELECT id FROM mod_people.employment_types "
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": tenant_b},
            ).scalar_one()
    finally:
        admin.dispose()

    engine = create_engine(app_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text("SELECT set_config('app.current_tenant', :tenant, true)"),
                {"tenant": str(tenant_a)},
            )
            with Session(bind=connection) as db:
                with pytest.raises(Conflict):
                    reconcile_employment_type(
                        db,
                        scope=TenantScope(tenant_a),
                        command=ReconcileEmploymentType(
                            source_id=tenant_b_type,
                            source_fingerprint="a" * 64,
                            source_created_at=datetime(2020, 1, 1, tzinfo=UTC),
                            source_updated_at=None,
                            code="COLLISION",
                            name="Collision",
                            description=None,
                            is_active=True,
                        ),
                    )

                created = reconcile_employment_type(
                    db,
                    scope=TenantScope(tenant_a),
                    command=ReconcileEmploymentType(
                        source_id=uuid.uuid4(),
                        source_fingerprint="b" * 64,
                        source_created_at=datetime(2020, 1, 1, tzinfo=UTC),
                        source_updated_at=datetime(2020, 2, 1, tzinfo=UTC),
                        code="CASUAL",
                        name="Casual",
                        description=None,
                        is_active=True,
                    ),
                )
                assert created.action == ReconcileAction.CREATED
                page = list_employment_types(
                    db,
                    scope=TenantScope(tenant_a),
                    query=EmploymentTypeQuery(limit=20),
                )
                assert {item.code for item in page.items} == {"alpha-type", "CASUAL"}
                assert connection.scalar(
                    text("SELECT current_setting('app.current_tenant', true)")
                ) == str(tenant_a)
    finally:
        engine.dispose()


def test_database_trigger_rejects_finite_primary_overlap_but_allows_acting(
    migrated_people: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_people
    tenant_a, _ = _seed_plane(admin_url)
    admin = create_engine(admin_url)
    second_employee = uuid.uuid4()
    with admin.begin() as conn:
        employee = conn.execute(
            text("SELECT id FROM mod_people.employees WHERE tenant_id = :tenant"),
            {"tenant": tenant_a},
        ).scalar_one()
        existing_position = conn.execute(
            text("SELECT id FROM mod_people.positions WHERE tenant_id = :tenant"),
            {"tenant": tenant_a},
        ).scalar_one()
        second_party = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO public.parties "
                "(id, tenant_id, party_type, display_name) "
                "VALUES (:id, :tenant, 'person', 'Second Employee')"
            ),
            {"id": second_party, "tenant": tenant_a},
        )
        conn.execute(
            text(
                "INSERT INTO public.party_persons "
                "(party_id, first_name, last_name) "
                "VALUES (:id, 'Second', 'Employee')"
            ),
            {"id": second_party},
        )
        conn.execute(
            text(
                "INSERT INTO mod_people.employees "
                "(id, tenant_id, party_id, employee_code, date_of_joining, status) "
                "VALUES (:id, :tenant, :party, 'SECOND', "
                "DATE '2026-01-01', 'ACTIVE')"
            ),
            {"id": second_employee, "tenant": tenant_a, "party": second_party},
        )
    admin.dispose()

    engine = create_engine(app_url)
    try:
        with pytest.raises(DBAPIError, match="overlaps for employee"):
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT set_config('app.current_tenant', :tenant, true)"),
                    {"tenant": str(tenant_a)},
                )
                conn.execute(
                    text(
                        "UPDATE mod_people.position_assignments SET end_date = "
                        "DATE '2026-01-31' WHERE tenant_id = :tenant"
                    ),
                    {"tenant": tenant_a},
                )
                second_position = uuid.uuid4()
                conn.execute(
                    text(
                        "INSERT INTO mod_people.positions (id, tenant_id, code, name) "
                        "VALUES (:id, :tenant, 'SECOND', 'Second')"
                    ),
                    {"id": second_position, "tenant": tenant_a},
                )
                conn.execute(
                    text(
                        "INSERT INTO mod_people.position_assignments "
                        "(id, tenant_id, employee_id, position_id, assignment_type, "
                        "start_date, end_date) VALUES "
                        "(:id, :tenant, :employee, :position, 'PRIMARY', "
                        "DATE '2026-01-15', DATE '2026-02-15')"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "tenant": tenant_a,
                        "employee": employee,
                        "position": second_position,
                    },
                )
        with pytest.raises(DBAPIError, match="overlaps for position"):
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT set_config('app.current_tenant', :tenant, true)"),
                    {"tenant": str(tenant_a)},
                )
                conn.execute(
                    text(
                        "INSERT INTO mod_people.position_assignments "
                        "(id, tenant_id, employee_id, position_id, assignment_type, "
                        "start_date, end_date) VALUES "
                        "(:id, :tenant, :employee, :position, 'PRIMARY', "
                        "DATE '2026-01-15', DATE '2026-02-15')"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "tenant": tenant_a,
                        "employee": second_employee,
                        "position": existing_position,
                    },
                )
        with engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.current_tenant', :tenant, true)"),
                {"tenant": str(tenant_a)},
            )
            conn.execute(
                text(
                    "INSERT INTO mod_people.position_assignments "
                    "(id, tenant_id, employee_id, position_id, assignment_type, "
                    "start_date, end_date) VALUES "
                    "(:id, :tenant, :employee, :position, 'ACTING', "
                    "DATE '2026-01-15', DATE '2026-02-15')"
                ),
                {
                    "id": uuid.uuid4(),
                    "tenant": tenant_a,
                    "employee": employee,
                    "position": existing_position,
                },
            )
    finally:
        engine.dispose()


def test_module_schema_passes_the_kernel_live_catalog_contract(
    migrated_people: tuple[str, str],
) -> None:
    from dotmac_kernel.migrations.catalog import audit_live_schemas
    from dotmac_kernel.namespaces import NamespaceRegistry
    from dotmac_people.manifest import module

    admin_url, _ = migrated_people
    engine = create_engine(admin_url)
    try:
        with engine.connect() as conn:
            registry = NamespaceRegistry.from_manifests([module])
            assert audit_live_schemas(conn, registry) == ()
    finally:
        engine.dispose()


_PARTY_CATALOG_BREAKS = (
    (
        "parties-missing",
        "DROP TABLE public.parties CASCADE",
        "public.parties does not exist",
    ),
    (
        "persons-missing",
        "DROP TABLE public.party_persons CASCADE",
        "public.party_persons does not exist",
    ),
    (
        "person-column-missing",
        "ALTER TABLE public.party_persons DROP COLUMN last_name",
        "missing required columns",
    ),
    (
        "person-column-wrong-type",
        "ALTER TABLE public.party_persons ALTER COLUMN first_name "
        "TYPE integer USING 1",
        "expected String",
    ),
    (
        "parties-primary-key-missing",
        "ALTER TABLE public.parties DROP CONSTRAINT parties_pkey CASCADE",
        "public.parties primary key",
    ),
    (
        "persons-primary-key-missing",
        "ALTER TABLE public.party_persons DROP CONSTRAINT party_persons_pkey CASCADE",
        "public.party_persons primary key",
    ),
    (
        "parties-not-forced",
        "ALTER TABLE public.parties NO FORCE ROW LEVEL SECURITY",
        "ENABLEd and FORCEd",
    ),
    (
        "persons-rls-disabled",
        "ALTER TABLE public.party_persons DISABLE ROW LEVEL SECURITY",
        "ENABLEd and FORCEd",
    ),
    (
        "persons-policy-missing",
        "DROP POLICY party_persons_tenant_isolation ON public.party_persons",
        "no policy tied",
    ),
    (
        "parties-policy-missing",
        "DROP POLICY parties_tenant_isolation ON public.parties",
        "no policy tied",
    ),
    (
        "persons-unreadable",
        "REVOKE SELECT ON public.party_persons FROM app_user",
        "cannot SELECT",
    ),
    (
        "parties-unreadable",
        "REVOKE SELECT ON public.parties FROM app_user",
        "cannot SELECT",
    ),
    (
        "party-composite-identity-missing",
        "ALTER TABLE public.parties DROP CONSTRAINT " "uq_parties_tenant_id_id CASCADE",
        "lacks unique",
    ),
    (
        "person-party-fk-missing",
        "ALTER TABLE public.party_persons DROP CONSTRAINT "
        "party_persons_party_id_fkey",
        "must reference",
    ),
    (
        "party-type-check-missing",
        "ALTER TABLE public.parties DROP CONSTRAINT ck_parties_party_type",
        "does not constrain",
    ),
    (
        "display-name-widened",
        "ALTER TABLE public.parties ALTER COLUMN display_name TYPE varchar(201)",
        "length=201",
    ),
    (
        "active-default-missing",
        "ALTER TABLE public.parties ALTER COLUMN is_active DROP DEFAULT",
        "no server default",
    ),
    (
        "person-name-nullable",
        "ALTER TABLE public.party_persons ALTER COLUMN first_name DROP NOT NULL",
        "nullable=True",
    ),
)


def test_party_catalogue_verifier_refuses_each_observable_break_and_is_sensitive(
    migrated_people: tuple[str, str],
) -> None:
    """Every rule fires; a table-name-only proof misses every shape break."""
    from dotmac_kernel.migrations.verify import (
        PrerequisiteNotSatisfiedError,
        verify_party_person_catalog,
    )
    from dotmac_kernel.prerequisites import (
        install_prerequisite_bindings,
        installed_bindings,
    )

    from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

    admin_url, _ = migrated_people
    previous = tuple(installed_bindings())
    install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
    engine = create_engine(admin_url)
    fired: set[str] = set()
    weak_misses: set[str] = set()
    try:
        with engine.connect() as conn:
            verify_party_person_catalog(conn)
        for case_id, statement, expected in _PARTY_CATALOG_BREAKS:
            with engine.connect() as conn:
                transaction = conn.begin()
                try:
                    conn.execute(text(statement))
                    catalog = inspect(conn)
                    if catalog.has_table(
                        "parties", schema="public"
                    ) and catalog.has_table("party_persons", schema="public"):
                        weak_misses.add(case_id)
                    with pytest.raises(PrerequisiteNotSatisfiedError, match=expected):
                        verify_party_person_catalog(conn)
                    fired.add(case_id)
                finally:
                    transaction.rollback()
    finally:
        engine.dispose()
        install_prerequisite_bindings(previous)

    expected_ids = {case[0] for case in _PARTY_CATALOG_BREAKS}
    assert fired == expected_ids
    assert weak_misses == expected_ids - {"parties-missing", "persons-missing"}


# --- grades and locations (pe_0002) ------------------------------------------

_LOCATION_INSERT = (
    "INSERT INTO mod_people.locations "
    "(id, tenant_id, code, name, kind, latitude, longitude, country_code, "
    "boundary_kind, boundary_radius_m, boundary_points, boundary_enabled) "
    "VALUES (:id, :tenant, :code, :name, :kind, :lat, :lon, :country, "
    "CAST(:bkind AS varchar), :radius, CAST(:points AS json), :enabled)"
)
_THREE_POINTS = "[[6.5,3.3],[6.6,3.3],[6.6,3.4]]"


def _location_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "code": f"L-{uuid.uuid4().hex[:8]}",
        "name": "Test location",
        "kind": None,
        "lat": None,
        "lon": None,
        "country": None,
        "bkind": None,
        "radius": None,
        "points": None,
        "enabled": False,
    }
    row.update(overrides)
    return row


def _app_user_connection(app_url: str, tenant: uuid.UUID):
    engine = create_engine(app_url)
    conn = engine.connect()
    transaction = conn.begin()
    conn.execute(
        text("SELECT set_config('app.current_tenant', :tenant, true)"),
        {"tenant": str(tenant)},
    )
    return engine, conn, transaction


def _insert_location_as_app_user(
    app_url: str, tenant: uuid.UUID, row: dict[str, object]
) -> None:
    engine, conn, transaction = _app_user_connection(app_url, tenant)
    try:
        conn.execute(
            text(_LOCATION_INSERT), {"id": uuid.uuid4(), "tenant": tenant, **row}
        )
        transaction.commit()
    except BaseException:
        transaction.rollback()
        raise
    finally:
        conn.close()
        engine.dispose()


# (case id, row overrides, constraint that must refuse it).  Each row breaks
# exactly one rule, so removing that rule makes its case stop raising.
_LOCATION_REFUSALS = (
    (
        "circle-without-position",
        {"kind": "BRANCH", "bkind": "circle", "radius": 100},
        "ck_locations_boundary_shape",
    ),
    (
        "circle-with-null-radius",
        {"bkind": "circle", "lat": 6.5, "lon": 3.3},
        "ck_locations_boundary_shape",
    ),
    (
        "circle-with-points",
        {
            "bkind": "circle",
            "lat": 6.5,
            "lon": 3.3,
            "radius": 50,
            "points": _THREE_POINTS,
        },
        "ck_locations_boundary_shape",
    ),
    (
        "polygon-with-radius",
        {"bkind": "polygon", "radius": 5, "points": _THREE_POINTS},
        "ck_locations_boundary_shape",
    ),
    (
        "polygon-without-points",
        {"bkind": "polygon"},
        "ck_locations_boundary_shape",
    ),
    (
        "polygon-with-two-points",
        {"bkind": "polygon", "points": "[[6.5,3.3],[6.6,3.3]]"},
        "ck_locations_polygon_points",
    ),
    (
        "polygon-with-json-null",
        {"bkind": "polygon", "points": "null"},
        "ck_locations_polygon_points",
    ),
    (
        "polygon-points-not-an-array",
        {"bkind": "polygon", "points": '{"a": 1}'},
        "ck_locations_polygon_points",
    ),
    (
        "radius-without-a-shape",
        {"radius": 10},
        "ck_locations_boundary_shape",
    ),
    (
        "enabled-with-no-kind",
        {"enabled": True},
        "ck_locations_boundary_enabled",
    ),
    ("unknown-kind", {"kind": "VILLA"}, "ck_locations_kind"),
    (
        "unknown-boundary-kind",
        {"bkind": "square"},
        "ck_locations_boundary_(kind|shape)",
    ),
    ("latitude-without-longitude", {"lat": 5.0}, "ck_locations_position"),
    ("latitude-out-of-range", {"lat": 91.0, "lon": 0.0}, "ck_locations_position"),
    ("longitude-out-of-range", {"lat": 0.0, "lon": 181.0}, "ck_locations_position"),
    ("lowercase-country", {"country": "ng"}, "ck_locations_country_code"),
    ("digit-in-country", {"country": "N1"}, "ck_locations_country_code"),
    ("untrimmed-code", {"code": " PAD"}, "ck_locations_code_trimmed"),
    ("empty-code", {"code": ""}, "ck_locations_code_trimmed"),
    ("empty-name", {"name": ""}, "ck_locations_name_trimmed"),
    ("untrimmed-name", {"name": " PAD"}, "ck_locations_name_trimmed"),
)


def test_every_location_check_refuses_its_bad_row_as_app_user(
    migrated_people: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_people
    tenant_a, _ = _seed_plane(admin_url)
    for case_id, overrides, constraint in _LOCATION_REFUSALS:
        try:
            _insert_location_as_app_user(app_url, tenant_a, _location_row(**overrides))
        except DBAPIError as exc:
            assert re.search(constraint, str(exc)), (case_id, str(exc)[:300])
        else:
            pytest.fail(f"{case_id}: the database accepted a row it must refuse")


def test_valid_location_rows_are_accepted_so_the_refusals_are_not_vacuous(
    migrated_people: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_people
    tenant_a, _ = _seed_plane(admin_url)
    for overrides in (
        {},
        {"kind": "REMOTE"},
        {"country": "NG", "lat": 6.5, "lon": 3.3},
        {"bkind": "circle", "lat": 6.5, "lon": 3.3, "radius": 100, "enabled": True},
        {"bkind": "polygon", "points": _THREE_POINTS, "enabled": True},
    ):
        _insert_location_as_app_user(app_url, tenant_a, _location_row(**overrides))


def test_grade_checks_refuse_untrimmed_and_empty_text_as_app_user(
    migrated_people: tuple[str, str],
) -> None:
    admin_url, app_url = migrated_people
    tenant_a, _ = _seed_plane(admin_url)
    for code, name, constraint in (
        (" PAD", "Name", "ck_grades_code_trimmed"),
        ("", "Name", "ck_grades_code_trimmed"),
        ("OK1", " Name", "ck_grades_name_trimmed"),
        ("OK2", "", "ck_grades_name_trimmed"),
    ):
        engine, conn, transaction = _app_user_connection(app_url, tenant_a)
        try:
            with pytest.raises(DBAPIError, match=constraint):
                conn.execute(
                    text(
                        "INSERT INTO mod_people.grades (id, tenant_id, code, name) "
                        "VALUES (:id, :tenant, :code, :name)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "tenant": tenant_a,
                        "code": code,
                        "name": name,
                    },
                )
        finally:
            transaction.rollback()
            conn.close()
            engine.dispose()


def _employee_and_foreign_ids(admin_url: str) -> tuple[uuid.UUID, ...]:
    engine = create_engine(admin_url)
    try:
        with engine.connect() as conn:
            tenants = list(
                conn.execute(
                    text(
                        "SELECT DISTINCT tenant_id FROM mod_people.employees "
                        "ORDER BY tenant_id"
                    )
                ).scalars()
            )
            tenant_a, tenant_b = tenants
            employee_a = conn.execute(
                text("SELECT id FROM mod_people.employees WHERE tenant_id = :t"),
                {"t": tenant_a},
            ).scalar_one()
            grade_b = conn.execute(
                text("SELECT id FROM mod_people.grades WHERE tenant_id = :t"),
                {"t": tenant_b},
            ).scalar_one()
            location_b = conn.execute(
                text("SELECT id FROM mod_people.locations WHERE tenant_id = :t"),
                {"t": tenant_b},
            ).scalar_one()
        return tenant_a, employee_a, grade_b, location_b
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("column", "constraint"),
    (
        ("grade_id", "fk_employees_tenant_grade"),
        ("location_id", "fk_employees_tenant_location"),
    ),
)
def test_an_employee_cannot_point_to_another_tenants_grade_or_location(
    migrated_people: tuple[str, str], column: str, constraint: str
) -> None:
    """Proven twice: as app_user, and as the BYPASSRLS migration role.

    The second run shows the composite foreign key refuses the row by itself,
    not only row-level security.
    """
    admin_url, app_url = migrated_people
    _seed_plane(admin_url)
    tenant_a, employee_a, grade_b, location_b = _employee_and_foreign_ids(admin_url)
    foreign = grade_b if column == "grade_id" else location_b
    statement = text(
        f"UPDATE mod_people.employees SET {column} = :foreign "  # noqa: S608
        "WHERE id = :employee"
    )
    params = {"foreign": foreign, "employee": employee_a}

    engine, conn, transaction = _app_user_connection(app_url, tenant_a)
    try:
        with pytest.raises(DBAPIError, match=constraint):
            conn.execute(statement, params)
    finally:
        transaction.rollback()
        conn.close()
        engine.dispose()

    admin = create_engine(admin_url)
    try:
        with admin.connect() as conn, pytest.raises(DBAPIError, match=constraint):
            conn.execute(statement, params)
    finally:
        admin.dispose()


@pytest.mark.parametrize("table", ("grades", "locations"))
def test_app_user_can_update_but_not_delete_grades_and_locations(
    migrated_people: tuple[str, str], table: str
) -> None:
    admin_url, app_url = migrated_people
    tenant_a, _ = _seed_plane(admin_url)
    engine, conn, transaction = _app_user_connection(app_url, tenant_a)
    try:
        updated = conn.execute(
            text(
                f"UPDATE mod_people.{table} SET is_active = false "  # noqa: S608
                "WHERE tenant_id = :tenant"
            ),
            {"tenant": tenant_a},
        )
        assert updated.rowcount == 1
    finally:
        transaction.rollback()
        conn.close()
        engine.dispose()

    engine, conn, transaction = _app_user_connection(app_url, tenant_a)
    try:
        with pytest.raises(DBAPIError, match="permission denied"):
            conn.execute(
                text(f"DELETE FROM mod_people.{table}")  # noqa: S608
            )
    finally:
        transaction.rollback()
        conn.close()
        engine.dispose()


def test_no_public_or_platform_privilege_on_the_new_tables(
    migrated_people: tuple[str, str],
) -> None:
    admin_url, _ = migrated_people
    engine = create_engine(admin_url)
    try:
        with engine.connect() as conn:
            for table in ("grades", "locations"):
                acl = conn.execute(
                    text(
                        "SELECT relacl::text FROM pg_class "
                        "WHERE oid = CAST(:table AS regclass)"
                    ),
                    {"table": f"mod_people.{table}"},
                ).scalar_one()
                # A grant to PUBLIC renders with an empty grantee: "=r/owner".
                assert "{=" not in acl and ",=" not in acl, table
                assert "platform_api" not in acl, table
                privileges = {
                    privilege
                    for privilege in (
                        "SELECT",
                        "INSERT",
                        "UPDATE",
                        "DELETE",
                        "TRUNCATE",
                        "REFERENCES",
                        "TRIGGER",
                    )
                    if conn.execute(
                        text("SELECT has_table_privilege('app_user', :t, :p)"),
                        {"t": f"mod_people.{table}", "p": privilege},
                    ).scalar_one()
                }
                assert privileges == {"SELECT", "INSERT", "UPDATE"}, table
    finally:
        engine.dispose()


def test_upgrade_from_published_a2_keeps_every_employee_and_leaves_new_columns_empty(
    migrated_people_a2: tuple[str, str],
) -> None:
    from alembic import command

    admin_url, _ = migrated_people_a2
    _seed_plane(admin_url, grading=False)
    snapshot_sql = text(
        "SELECT id, tenant_id, party_id, employee_code, department_id, "
        "designation_id, employment_type_id, date_of_joining, status "
        "FROM mod_people.employees ORDER BY id"
    )
    engine = create_engine(admin_url)
    try:
        with engine.connect() as conn:
            before = [tuple(row) for row in conn.execute(snapshot_sql)]
            assert len(before) == 2
            assert not inspect(conn).has_table("grades", schema="mod_people")

        command.upgrade(_alembic_config(PEOPLE_VERSIONS, admin_url), "heads")

        with engine.connect() as conn:
            assert [tuple(row) for row in conn.execute(snapshot_sql)] == before
            filled = conn.execute(
                text(
                    "SELECT count(*) FROM mod_people.employees "
                    "WHERE grade_id IS NOT NULL OR location_id IS NOT NULL"
                )
            ).scalar_one()
            assert filled == 0
            for table in ("grades", "locations"):
                assert (
                    conn.execute(
                        text(f"SELECT count(*) FROM mod_people.{table}")  # noqa: S608
                    ).scalar_one()
                    == 0
                )
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("setup_sql", "probe"),
    (
        # Only grade rows remain: the first probe decides.
        (
            (
                "UPDATE mod_people.employees SET grade_id = NULL, location_id = NULL",
                "DELETE FROM mod_people.locations",
            ),
            "grades",
        ),
        # Only location rows remain: the second probe decides.
        (
            (
                "UPDATE mod_people.employees SET grade_id = NULL, location_id = NULL",
                "DELETE FROM mod_people.grades",
            ),
            "locations",
        ),
    ),
)
def test_downgrade_refuses_naming_the_table_that_still_holds_rows(
    migrated_people: tuple[str, str], setup_sql: tuple[str, ...], probe: str
) -> None:
    """Each table probe is reached on its own.

    The third probe (an employee using a column) cannot be reached by itself:
    the foreign key means a used grade or location row exists, so a table probe
    always fires first.  It is a second safeguard and has no case here.
    """
    from alembic import command

    admin_url, _ = migrated_people
    _seed_plane(admin_url)
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            for statement in setup_sql:
                conn.execute(text(statement))
        with pytest.raises(
            RuntimeError, match=f"cannot downgrade pe_0002: {probe} holds"
        ):
            command.downgrade(
                _alembic_config(PEOPLE_VERSIONS, admin_url),
                "pe_0001_people_directory",
            )
        with engine.connect() as conn:
            assert inspect(conn).has_table("grades", schema="mod_people")
    finally:
        engine.dispose()


def test_downgrade_succeeds_when_nothing_uses_the_new_structures(
    migrated_people: tuple[str, str],
) -> None:
    from alembic import command

    admin_url, _ = migrated_people
    command.downgrade(
        _alembic_config(PEOPLE_VERSIONS, admin_url), "pe_0001_people_directory"
    )
    engine = create_engine(admin_url)
    try:
        with engine.connect() as conn:
            catalog = inspect(conn)
            assert not catalog.has_table("grades", schema="mod_people")
            assert not catalog.has_table("locations", schema="mod_people")
            columns = {
                c["name"] for c in catalog.get_columns("employees", "mod_people")
            }
            assert not {"grade_id", "location_id"} & columns
    finally:
        engine.dispose()


def test_no_installed_people_column_is_named_for_pay(
    migrated_people: tuple[str, str],
) -> None:
    """Reads the installed tables, not the model."""
    admin_url, _ = migrated_people
    engine = create_engine(admin_url)
    try:
        with engine.connect() as conn:
            columns = list(
                conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'mod_people'"
                    )
                ).scalars()
            )
    finally:
        engine.dispose()
    assert {"rank", "grade_id", "location_id", "boundary_points"} <= set(columns)
    words = ("salary", "min_", "max_", "band", "compensation")
    assert not [c for c in columns if any(w in c.lower() for w in words)]


# --- row locks in the grade and location services ---------------------------


def _lock_fixture(admin_url: str) -> dict[str, uuid.UUID]:
    """Tenant A ids, plus a second active grade and location to move to."""
    _seed_plane(admin_url)
    engine = create_engine(admin_url)
    try:
        with engine.begin() as conn:
            tenant = conn.execute(
                text(
                    "SELECT tenant_id FROM mod_people.employees "
                    "WHERE employee_code = 'alpha-emp'"
                )
            ).scalar_one()
            ids: dict[str, uuid.UUID] = {"tenant": tenant}
            ids["employee"] = conn.execute(
                text("SELECT id FROM mod_people.employees WHERE tenant_id = :t"),
                {"t": tenant},
            ).scalar_one()
            for table in ("grades", "locations"):
                ids[table] = conn.execute(
                    text(f"SELECT id FROM mod_people.{table} WHERE tenant_id = :t"),  # noqa: S608
                    {"t": tenant},
                ).scalar_one()
                other = uuid.uuid4()
                conn.execute(
                    text(
                        f"INSERT INTO mod_people.{table} "  # noqa: S608
                        "(id, tenant_id, code, name) VALUES (:id, :t, :code, :name)"
                    ),
                    {"id": other, "t": tenant, "code": f"{table}-2", "name": "Second"},
                )
                ids[f"{table}_other"] = other
        return ids
    finally:
        engine.dispose()


def _open_service_session(app_url: str, tenant: uuid.UUID, *, timeout: bool):
    engine = create_engine(app_url)
    conn = engine.connect()
    transaction = conn.begin()
    conn.execute(
        text("SELECT set_config('app.current_tenant', :tenant, true)"),
        {"tenant": str(tenant)},
    )
    if timeout:
        conn.execute(text("SET LOCAL lock_timeout = '500ms'"))
    return engine, conn, transaction, Session(bind=conn)


def _close(engine, conn, transaction, db) -> None:
    db.close()
    transaction.rollback()
    conn.close()
    engine.dispose()


@pytest.mark.parametrize(
    ("table", "assign"),
    (("grades", "set_employee_grade"), ("locations", "set_employee_location")),
)
def test_assigning_an_entry_blocks_its_deactivation_until_commit(
    migrated_people: tuple[str, str], table: str, assign: str
) -> None:
    """FOR SHARE on the chosen entry: removing the lock makes this test fail.

    The foreign key alone (FOR KEY SHARE) does not block an update of
    ``is_active``, so a timeout here proves the service's own lock.
    """
    from dotmac_people import service

    admin_url, app_url = migrated_people
    ids = _lock_fixture(admin_url)
    scope = TenantScope(ids["tenant"])
    first = _open_service_session(app_url, ids["tenant"], timeout=False)
    second = _open_service_session(app_url, ids["tenant"], timeout=True)
    try:
        key = "grade_id" if table == "grades" else "location_id"
        getattr(service, assign)(
            first[3],
            scope=scope,
            employee_id=ids["employee"],
            **{key: ids[f"{table}_other"]},
        )
        with pytest.raises(DBAPIError, match="lock timeout"):
            second[1].execute(
                text(
                    f"UPDATE mod_people.{table} SET is_active = false "  # noqa: S608
                    "WHERE id = :id"
                ),
                {"id": ids[f"{table}_other"]},
            )
    finally:
        _close(*second)
        _close(*first)


@pytest.mark.parametrize(
    ("holder", "waiter"),
    (
        ("revise_grade", "set_grade_active"),
        ("set_grade_active", "revise_grade"),
        ("revise_location", "set_location_active"),
        ("set_location_active", "revise_location"),
    ),
)
def test_grade_and_location_writes_lock_the_row_they_read(
    migrated_people: tuple[str, str], holder: str, waiter: str
) -> None:
    """A second edit waits for the first, so the two cannot mix."""
    from dotmac_people import contracts, service

    admin_url, app_url = migrated_people
    ids = _lock_fixture(admin_url)
    scope = TenantScope(ids["tenant"])

    def call(name: str, db: Session) -> None:
        if name == "revise_grade":
            service.revise_grade(
                db,
                scope=scope,
                command=contracts.ReviseGrade(
                    grade_id=ids["grades"],
                    code="ALPHA-GRADE",
                    name="Renamed",
                    description=None,
                    rank=1,
                ),
            )
        elif name == "set_grade_active":
            service.set_grade_active(
                db, scope=scope, grade_id=ids["grades"], active=False
            )
        elif name == "revise_location":
            service.revise_location(
                db,
                scope=scope,
                command=contracts.ReviseLocation(
                    location_id=ids["locations"],
                    code="ALPHA-LOC",
                    name="Renamed",
                    kind=None,
                    address_line_1=None,
                    address_line_2=None,
                    city=None,
                    region=None,
                    postal_code=None,
                    country_code=None,
                    latitude=None,
                    longitude=None,
                    boundary=None,
                    boundary_enabled=False,
                ),
            )
        else:
            service.set_location_active(
                db, scope=scope, location_id=ids["locations"], active=False
            )

    first = _open_service_session(app_url, ids["tenant"], timeout=False)
    second = _open_service_session(app_url, ids["tenant"], timeout=True)
    try:
        call(holder, first[3])
        with pytest.raises(DBAPIError, match="lock timeout"):
            call(waiter, second[3])
    finally:
        _close(*second)
        _close(*first)

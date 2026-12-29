"""PostgreSQL RLS and cross-tenant relationship canaries for dotmac-assets."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_assets.manifest import module
from dotmac_kernel.migrations.catalog import audit_live_schemas
from dotmac_kernel.namespaces import NamespaceRegistry
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.past_the_orm import write_past_the_orm

REPO_ROOT = Path(__file__).resolve().parent.parent
KERNEL_VERSIONS = (
    REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)
ASSEMBLY_VERSIONS = REPO_ROOT / "alembic/versions"
ASSETS_VERSIONS = (
    REPO_ROOT / "packages/dotmac-assets/src/dotmac_assets/migrations/versions"
)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — the assets canary needs Postgres")
    return url


def _url_for(base_url: str, database: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        host = userhost.rpartition("@")[2]
        scheme_userhost = f"{scheme}://{user}@{host}"
    return f"{scheme_userhost}/{database}"


@pytest.fixture
def assets_database() -> Iterator[tuple[str, str]]:
    superuser = _superuser_url()
    name = f"assets_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))

    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()

    admin_url = _url_for(superuser, name, user="app_admin")
    previous_url = os.environ.get("MIGRATION_DATABASE_URL")
    try:
        from alembic import command
        from alembic.config import Config

        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {ASSETS_VERSIONS}",
        )
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(config, "heads")
        yield admin_url, _url_for(superuser, name, user="app_user")
    finally:
        if previous_url is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous_url
        with server.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


def _seed_assets(admin_url: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    asset_a = uuid.uuid4()
    engine = create_engine(admin_url)
    with engine.begin() as connection:
        for tenant_id, slug in ((tenant_a, "alpha"), (tenant_b, "bravo")):
            connection.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) "
                    "VALUES (:id, :slug, :name)"
                ),
                {"id": tenant_id, "slug": slug, "name": slug.title()},
            )
        write_past_the_orm(
            connection,
            text(
                "INSERT INTO mod_assets.assets "
                "(id, tenant_id, code, name, kind, state, condition) VALUES "
                "(:a_id, :a_tenant, 'AST-1', 'Alpha asset', 'equipment', "
                "'registered', 'good'), "
                "(:b_id, :b_tenant, 'AST-1', 'Bravo asset', 'equipment', "
                "'registered', 'good')"
            ),
            {
                "a_id": asset_a,
                "a_tenant": tenant_a,
                "b_id": uuid.uuid4(),
                "b_tenant": tenant_b,
            },
        )
    engine.dispose()
    return tenant_a, tenant_b, asset_a


def test_a_tenant_sees_only_its_assets(assets_database: tuple[str, str]) -> None:
    admin_url, app_user_url = assets_database
    tenant_a, tenant_b, _ = _seed_assets(admin_url)
    engine = create_engine(app_user_url)
    try:
        with engine.connect() as connection:
            connection.execute(
                text("SELECT set_config('app.current_tenant', :tenant, false)"),
                {"tenant": str(tenant_a)},
            )
            assert connection.execute(
                text("SELECT tenant_id FROM mod_assets.assets")
            ).scalars().all() == [tenant_a]
            connection.execute(
                text("SELECT set_config('app.current_tenant', :tenant, false)"),
                {"tenant": str(tenant_b)},
            )
            assert connection.execute(
                text("SELECT tenant_id FROM mod_assets.assets")
            ).scalars().all() == [tenant_b]
    finally:
        engine.dispose()


def test_a_cross_tenant_assignment_is_impossible(
    assets_database: tuple[str, str],
) -> None:
    admin_url, _ = assets_database
    _, tenant_b, asset_a = _seed_assets(admin_url)
    engine = create_engine(admin_url)
    try:
        with engine.begin() as connection, pytest.raises(DBAPIError):
            write_past_the_orm(
                connection,
                text(
                    "INSERT INTO mod_assets.asset_assignments "
                    "(id, tenant_id, asset_id, custodian_id, starts_on, status) "
                    "VALUES (:id, :tenant, :asset, :custodian, CURRENT_DATE, 'active')"
                ),
                {
                    "id": uuid.uuid4(),
                    "tenant": tenant_b,
                    "asset": asset_a,
                    "custodian": uuid.uuid4(),
                },
            )
    finally:
        engine.dispose()


def test_lifecycle_evidence_refuses_rewrite_even_for_the_migration_role(
    assets_database: tuple[str, str],
) -> None:
    admin_url, _ = assets_database
    tenant_a, _, asset_a = _seed_assets(admin_url)
    event_id = uuid.uuid4()
    engine = create_engine(admin_url)
    try:
        with engine.begin() as connection:
            write_past_the_orm(
                connection,
                text(
                    "INSERT INTO mod_assets.asset_lifecycle_events "
                    "(id, tenant_id, asset_id, event_type, occurred_at) "
                    "VALUES (:id, :tenant, :asset, 'asset_created', now())"
                ),
                {"id": event_id, "tenant": tenant_a, "asset": asset_a},
            )
        with engine.begin() as connection, pytest.raises(DBAPIError):
            write_past_the_orm(
                connection,
                text(
                    "UPDATE mod_assets.asset_lifecycle_events "
                    "SET notes = 'rewritten' WHERE id = :id"
                ),
                {"id": event_id},
            )
    finally:
        engine.dispose()


def test_the_rls_canary_is_sensitive_to_a_disabled_guard(
    assets_database: tuple[str, str],
) -> None:
    admin_url, app_user_url = assets_database
    tenant_a, _, _ = _seed_assets(admin_url)
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    online = create_engine(app_user_url)
    try:
        with admin.connect() as connection:
            connection.execute(
                text("ALTER TABLE mod_assets.assets DISABLE ROW LEVEL SECURITY")
            )
        with online.connect() as connection:
            connection.execute(
                text("SELECT set_config('app.current_tenant', :tenant, false)"),
                {"tenant": str(tenant_a)},
            )
            visible = (
                connection.execute(
                    text("SELECT tenant_id FROM mod_assets.assets ORDER BY tenant_id")
                )
                .scalars()
                .all()
            )
        assert len(visible) == 2 and tenant_a in visible
    finally:
        with admin.connect() as connection:
            connection.execute(
                text("ALTER TABLE mod_assets.assets ENABLE ROW LEVEL SECURITY")
            )
            connection.execute(
                text("ALTER TABLE mod_assets.assets FORCE ROW LEVEL SECURITY")
            )
        online.dispose()
        admin.dispose()


def _a_book(
    admin_url: str,
    tenant: uuid.UUID,
    asset: uuid.UUID,
    kind: uuid.UUID | None = None,
) -> uuid.UUID:
    book = uuid.uuid4()
    _run(
        admin_url,
        "INSERT INTO mod_assets.asset_books (id, tenant_id, asset_id, "
        "book_kind_id, status, currency_code, method, months, months_taken, "
        "cost, booked_cost, residual_value, written_off) VALUES (:id, "
        ":tenant, :asset, :kind, 'active', 'XTS', 'straight_line', 12, 0, "
        "100, 100, 0, 0)",
        id=book,
        tenant=tenant,
        asset=asset,
        kind=kind,
    )
    return book


def _run(admin_url: str, statement: str, **values: object) -> None:
    """One statement in its own transaction."""
    engine = create_engine(admin_url)
    try:
        with engine.begin() as connection:
            write_past_the_orm(connection, text(statement), values)
    finally:
        engine.dispose()


def _a_kind(admin_url: str, tenant: uuid.UUID) -> uuid.UUID:
    kind = uuid.uuid4()
    _run(
        admin_url,
        "INSERT INTO mod_assets.asset_book_kinds (id, tenant_id, code, name) "
        "VALUES (:id, :tenant, 'second', 'Second')",
        id=kind,
        tenant=tenant,
    )
    return kind


def _a_disposal(admin_url: str, tenant: uuid.UUID, asset: uuid.UUID) -> uuid.UUID:
    disposal = uuid.uuid4()
    _run(
        admin_url,
        "INSERT INTO mod_assets.asset_disposals (id, tenant_id, asset_id, "
        "method, status, requested_on, requested_by_id, disposal_reason) "
        "VALUES (:id, :tenant, :asset, 'scrap', 'booked', '2030-01-31', :id, "
        "'broken')",
        id=disposal,
        tenant=tenant,
        asset=asset,
    )
    return disposal


def test_a_cross_tenant_book_is_impossible(assets_database: tuple[str, str]) -> None:
    """Proof 1 before finance goes: a cross-tenant child. The same insert for
    the asset's own company succeeds, so the key is what refuses."""
    admin_url, _ = assets_database
    tenant_a, tenant_b, asset_a = _seed_assets(admin_url)

    _a_book(admin_url, tenant_a, asset_a)

    with pytest.raises(DBAPIError, match="fk_asset_books_asset"):
        _a_book(admin_url, tenant_b, asset_a)


def test_one_ledger_book_and_one_of_each_kind_per_asset(
    assets_database: tuple[str, str],
) -> None:
    """Finance: one book per asset and book code."""
    admin_url, _ = assets_database
    tenant_a, _, asset_a = _seed_assets(admin_url)
    kind = _a_kind(admin_url, tenant_a)
    _a_book(admin_url, tenant_a, asset_a)
    _a_book(admin_url, tenant_a, asset_a, kind)

    with pytest.raises(DBAPIError, match='"uq_asset_books_asset"'):
        _a_book(admin_url, tenant_a, asset_a)
    with pytest.raises(DBAPIError, match='"uq_asset_books_asset_kind"'):
        _a_book(admin_url, tenant_a, asset_a, kind)


def test_a_book_is_not_deleted_or_given_to_another_asset(
    assets_database: tuple[str, str],
) -> None:
    admin_url, _ = assets_database
    tenant_a, _, asset_a = _seed_assets(admin_url)
    book = _a_book(admin_url, tenant_a, asset_a)

    with pytest.raises(DBAPIError, match="a book of an asset is not deleted"):
        _run(admin_url, "DELETE FROM mod_assets.asset_books WHERE id = :id", id=book)
    with pytest.raises(DBAPIError, match="what a book is of does not change"):
        _run(
            admin_url,
            "UPDATE mod_assets.asset_books SET asset_id = :other WHERE id = :id",
            other=uuid.uuid4(),
            id=book,
        )


def test_a_booked_assessment_refuses_rewrite(
    assets_database: tuple[str, str],
) -> None:
    admin_url, _ = assets_database
    tenant_a, _, asset_a = _seed_assets(admin_url)
    row = uuid.uuid4()
    _run(
        admin_url,
        "INSERT INTO mod_assets.asset_valuations (id, tenant_id, asset_id, "
        "way, day, assessed, currency_code, basis, status, created_by_id) "
        "VALUES (:id, :tenant, :asset, 'impairment', '2030-01-31', 90, 'XTS', "
        "'damaged', 'booked', :id)",
        id=row,
        tenant=tenant_a,
        asset=asset_a,
    )

    with pytest.raises(DBAPIError, match="booked value history is not changed"):
        _run(
            admin_url,
            "UPDATE mod_assets.asset_valuations SET assessed = 80 WHERE id = :id",
            id=row,
        )


def test_the_line_of_a_booked_run_refuses_rewrite(
    assets_database: tuple[str, str],
) -> None:
    admin_url, _ = assets_database
    tenant_a, _, asset_a = _seed_assets(admin_url)
    book = _a_book(admin_url, tenant_a, asset_a)
    run, line = uuid.uuid4(), uuid.uuid4()
    _run(
        admin_url,
        "INSERT INTO mod_assets.write_off_runs (id, tenant_id, month, "
        "currency_code, total, status, created_by_id) VALUES (:id, :tenant, "
        "'2030-01-01', 'XTS', 10, 'draft', :id)",
        id=run,
        tenant=tenant_a,
    )
    # a line is added while the run is a draft
    _run(
        admin_url,
        "INSERT INTO mod_assets.write_off_lines (id, tenant_id, run_id, "
        "book_id, amount, months, months_taken_before) VALUES (:id, :tenant, "
        ":run, :book, 10, 1, 0)",
        id=line,
        tenant=tenant_a,
        run=run,
        book=book,
    )
    _run(
        admin_url,
        "UPDATE mod_assets.write_off_runs SET status = 'booked' WHERE id = :id",
        id=run,
    )

    with pytest.raises(DBAPIError, match="lines of a booked run are not changed"):
        _run(
            admin_url,
            "UPDATE mod_assets.write_off_lines SET amount = 9 WHERE id = :id",
            id=line,
        )


def test_a_booked_disposal_refuses_rewrite(
    assets_database: tuple[str, str],
) -> None:
    admin_url, _ = assets_database
    tenant_a, _, asset_a = _seed_assets(admin_url)
    disposal = _a_disposal(admin_url, tenant_a, asset_a)

    with pytest.raises(DBAPIError, match="booked value history is not changed"):
        _run(
            admin_url,
            "UPDATE mod_assets.asset_disposals SET proceeds = 5 WHERE id = :id",
            id=disposal,
        )


def test_what_a_disposal_found_in_a_further_book_refuses_rewrite(
    assets_database: tuple[str, str],
) -> None:
    admin_url, _ = assets_database
    tenant_a, _, asset_a = _seed_assets(admin_url)
    kind = _a_kind(admin_url, tenant_a)
    disposal = _a_disposal(admin_url, tenant_a, asset_a)
    row = uuid.uuid4()
    _run(
        admin_url,
        "INSERT INTO mod_assets.asset_disposal_books (id, tenant_id, "
        "disposal_id, book_kind_id, cost, written_off, value, gain_or_loss) "
        "VALUES (:id, :tenant, :disposal, :kind, 100, 0, 100, -100)",
        id=row,
        tenant=tenant_a,
        disposal=disposal,
        kind=kind,
    )

    with pytest.raises(DBAPIError, match="what a disposal found is not changed"):
        _run(
            admin_url,
            "UPDATE mod_assets.asset_disposal_books SET value = 90 WHERE id = :id",
            id=row,
        )


def test_a_later_price_refuses_rewrite(assets_database: tuple[str, str]) -> None:
    admin_url, _ = assets_database
    tenant_a, _, asset_a = _seed_assets(admin_url)
    book = _a_book(admin_url, tenant_a, asset_a)
    row = uuid.uuid4()
    _run(
        admin_url,
        "INSERT INTO mod_assets.asset_cost_changes (id, tenant_id, asset_id, "
        "book_id, seq, day, difference, to_cost, residual_percent, reference, "
        "reason) VALUES (:id, :tenant, :asset, :book, 1, '2030-01-31', 5, "
        "true, 0, 'bill 1', 'dearer')",
        id=row,
        tenant=tenant_a,
        asset=asset_a,
        book=book,
    )

    with pytest.raises(DBAPIError, match="a later price is added, never changed"):
        _run(
            admin_url,
            "UPDATE mod_assets.asset_cost_changes SET difference = 4 WHERE id = :id",
            id=row,
        )


def test_the_live_schema_keeps_the_module_contract(
    assets_database: tuple[str, str],
) -> None:
    """Finance: the live catalogue was read, not the steps' words."""
    admin_url, _ = assets_database
    registry = NamespaceRegistry.from_manifests([module])
    engine = create_engine(admin_url)
    try:
        with engine.connect() as connection:
            assert audit_live_schemas(connection, registry) == ()
    finally:
        engine.dispose()


def test_a_booked_run_refuses_rewrite(assets_database: tuple[str, str]) -> None:
    """Proof 1 before finance goes: money evidence is not rewritten."""
    admin_url, _ = assets_database
    tenant_a, _, _ = _seed_assets(admin_url)
    run = uuid.uuid4()
    engine = create_engine(admin_url)
    try:
        with engine.begin() as connection:
            write_past_the_orm(
                connection,
                text(
                    "INSERT INTO mod_assets.write_off_runs (id, tenant_id, month, "
                    "currency_code, total, status, created_by_id) VALUES (:id, "
                    ":tenant, '2030-01-01', 'XTS', 10, 'booked', :id)"
                ),
                {"id": run, "tenant": tenant_a},
            )
        with engine.begin() as connection, pytest.raises(DBAPIError):
            write_past_the_orm(
                connection,
                text("UPDATE mod_assets.write_off_runs SET total = 11 WHERE id = :id"),
                {"id": run},
            )
    finally:
        engine.dispose()

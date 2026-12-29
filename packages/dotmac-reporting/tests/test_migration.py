from sqlalchemy.exc import DBAPIError

def test_migrations_run(database):
    admin, app = database
    from sqlalchemy import create_engine, text

    engine = create_engine(admin)
    with engine.connect() as c:
        n = c.execute(
            text(
                "select count(*) from information_schema.tables "
                "where table_schema='mod_reporting'"
            )
        ).scalar()
        assert n == 10


def test_the_removal_is_refused_while_a_filed_report_is_kept():
    import pytest
    from reporting_support import add_tenant, alembic_config, scratch_database
    from sqlalchemy import create_engine, text

    from alembic import command
    from conftest import server_lock

    with scratch_database("r1_gone", lock=server_lock) as (_, admin_url, _):
        config = alembic_config(admin_url)
        admin = create_engine(admin_url)
        with server_lock():
            command.upgrade(config, "rp_0015_kept_copies")
        tenant = add_tenant(admin, "gone")
        with admin.begin() as c:
            c.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant)},
            )
            c.execute(
                text(
                    "INSERT INTO mod_reporting.classify_categories "
                    "(id, tenant_id, profile_id, code, label) "
                    "SELECT gen_random_uuid(), :t, id, 'a', 'A' "
                    "FROM mod_reporting.report_profiles LIMIT 0"
                ),
                {"t": tenant},
            )
            c.execute(
                text(
                    "INSERT INTO mod_reporting.reports "
                    "(id, tenant_id, code, title, source_kind, period, timezone, "
                    "file_name, first_period_start) VALUES "
                    "(gen_random_uuid(), :t, 'a', 'A', 'x', 'month', 'UTC', "
                    "'a.csv', date '2026-01-01')"
                ),
                {"t": tenant},
            )
        with server_lock():
            with pytest.raises(DBAPIError, match="still kept"):
                command.upgrade(config, "heads")
        admin.dispose()


def test_the_layout_tables_downgrade_only_while_empty():
    import pytest
    from reporting_support import add_tenant, alembic_config, scratch_database
    from sqlalchemy import create_engine, text

    from alembic import command
    from conftest import server_lock

    with scratch_database("r1_down_layouts", lock=server_lock) as (_, admin_url, _):
        config = alembic_config(admin_url)
        admin = create_engine(admin_url)
        with server_lock():
            command.upgrade(config, "rp_0015_kept_copies")
            command.downgrade(config, "rp_0008_export_note")
            command.upgrade(config, "rp_0015_kept_copies")
        tenant = add_tenant(admin, "layouts")
        with admin.begin() as c:
            c.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant)},
            )
            c.execute(
                text(
                    "INSERT INTO mod_reporting.file_layouts "
                    "(id, tenant_id, code, name, data, draft) "
                    "VALUES (gen_random_uuid(), :t, 'a', 'A', 'x', '{}')"
                ),
                {"t": tenant},
            )
        with server_lock():
            with pytest.raises(RuntimeError, match="holds rows"):
                command.downgrade(config, "rp_0008_export_note")
        admin.dispose()

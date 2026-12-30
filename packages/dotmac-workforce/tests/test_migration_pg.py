"""wf_0002 upgrades a database that holds wf_0001 rows, only adding, and puts
forced row security on every new table."""

from __future__ import annotations

import uuid

from conftest import (
    DB_NAME,
    _migration_lock,
    add_tenant,
    alembic_config,
    drop_database,
    make_database,
    superuser_url,
)
from sqlalchemy import create_engine, text

from alembic import command

NEW = (
    "assignment_settings",
    "assignment_rules",
    "assignment_rule_people",
    "assignment_rule_turns",
    "assignment_decisions",
)


def test_every_new_table_has_forced_row_security(admin_engine) -> None:  # type: ignore[no-untyped-def]
    with admin_engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'mod_workforce' AND c.relkind = 'r'"
            )
        ).all()
        policies = {
            r[0]
            for r in c.execute(
                text(
                    "SELECT tablename FROM pg_policies WHERE schemaname='mod_workforce'"
                )
            )
        }
    state = {r[0]: (r[1], r[2]) for r in rows}
    for table in NEW:
        assert state[table] == (True, True), table
        assert table in policies
    assert all(v == (True, True) for v in state.values())


def test_append_only_and_delete_rights(admin_engine) -> None:  # type: ignore[no-untyped-def]
    with admin_engine.connect() as c:
        rights = {
            (r[0], r[1])
            for r in c.execute(
                text(
                    "SELECT table_name, privilege_type FROM information_schema."
                    "role_table_grants WHERE table_schema='mod_workforce' "
                    "AND grantee='app_user' AND table_name LIKE 'assignment_%'"
                )
            )
        }
    assert ("assignment_decisions", "INSERT") in rights
    assert ("assignment_decisions", "UPDATE") not in rights
    assert ("assignment_decisions", "DELETE") not in rights
    assert ("assignment_rule_people", "DELETE") in rights
    for table in ("assignment_rules", "assignment_settings", "assignment_rule_turns"):
        assert (table, "DELETE") not in rights


def test_it_only_adds_and_old_rows_keep_working() -> None:
    superuser = superuser_url()
    name = f"{DB_NAME}_mig"
    admin_url, _ = make_database(name, superuser)
    try:
        config = alembic_config(admin_url)
        with _migration_lock():
            command.upgrade(config, "wf_0001_workforce")
        admin = create_engine(admin_url)
        tenant = add_tenant(admin)
        team, member = uuid.uuid4(), uuid.uuid4()
        with admin.begin() as c:
            c.execute(
                text(
                    "INSERT INTO mod_workforce.workforce_teams "
                    "(id, tenant_id, code, name, active) "
                    "VALUES (:i, :t, 'a', 'A', true)"
                ),
                {"i": team, "t": tenant},
            )
            c.execute(
                text(
                    "INSERT INTO mod_workforce.team_memberships (id, tenant_id, "
                    "team_id, worker_reference, active, joined_at) "
                    "VALUES (:i, :t, :tm, 'w', true, now())"
                ),
                {"i": member, "t": tenant, "tm": team},
            )
        with _migration_lock():
            command.upgrade(config, "heads")
        with admin.connect() as c:
            row = c.execute(
                text(
                    "SELECT m.available, m.weight, m.role, m.left_at, "
                    "t.auto_assign, t.version "
                    "FROM mod_workforce.team_memberships m "
                    "JOIN mod_workforce.workforce_teams t "
                    "ON t.id = m.team_id"
                )
            ).one()
        assert tuple(row) == (True, 1, None, None, True, 1)
        with _migration_lock():
            command.downgrade(config, "wf_0001_workforce")
            command.upgrade(config, "heads")
        admin.dispose()
    finally:
        drop_database(name, superuser)


def test_a_lock_whose_owner_is_dead_is_taken_over(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import conftest

    lock = tmp_path / "j.lock"
    lock.mkdir()
    (lock / "pid").write_text("2147483646")  # no such process
    monkeypatch.setattr(conftest, "LOCK_DIR", lock)
    with conftest._migration_lock():
        assert (lock / "pid").read_text() == str(__import__("os").getpid())
    assert not lock.exists()

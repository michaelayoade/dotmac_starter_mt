"""PostgreSQL canaries for project and task comments (pj_0002).

Each database rule is proved by direct SQL as ``app_user`` (or as the migration
role where the point is a key or a trigger the request role cannot reach), never
through the service alone, so a rule removed from the migration fails here even
if the service still enforces it.  Service behaviour that depends on row locks is
proved through the service with two sessions.
"""

from __future__ import annotations

import uuid
from importlib import import_module

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.test_projects_isolation import projects_database as _fixture

projects_database = _fixture

_TABLE = "mod_projects.project_comments"
_TABLES = ("projects", "project_tasks", "project_comments")
# Every NOT NULL column without a default that the fixtures below must supply.
_SUPPLIED = {
    "tenants": {"id", "slug", "name"},
    "projects": {"id", "tenant_id", "code", "name", "status", "priority"},
    "project_tasks": {"id", "tenant_id", "project_id", "title", "status", "priority"},
    "project_comments": {"id", "tenant_id", "project_id", "is_internal", "body"},
}


def _seed(admin_url: str) -> dict[str, uuid.UUID]:
    """Two tenants; each has a project and a task; tenant A has a comment on both."""
    ids = {
        name: uuid.uuid4()
        for name in (
            "ta",
            "tb",
            "pa",
            "pa2",
            "pb",
            "task_a",
            "task_a2",
            "task_b",
            "c_proj",
            "c_task",
            "c_b",
        )
    }
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        for key, slug in (("ta", "alpha"), ("tb", "bravo")):
            conn.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) "
                    "VALUES (:id, :slug, :name)"
                ),
                {"id": ids[key], "slug": slug, "name": slug.title()},
            )
        for key, tenant, code in (
            ("pa", "ta", "PRJ-1"),
            ("pa2", "ta", "PRJ-2"),
            ("pb", "tb", "PRJ-1"),
        ):
            conn.execute(
                text(
                    "INSERT INTO mod_projects.projects "
                    "(id, tenant_id, code, name, status, priority) "
                    "VALUES (:id, :t, :code, 'Example', 'active', 'normal')"
                ),
                {"id": ids[key], "t": ids[tenant], "code": code},
            )
        for key, tenant, project in (
            ("task_a", "ta", "pa"),
            ("task_a2", "ta", "pa2"),
            ("task_b", "tb", "pb"),
        ):
            conn.execute(
                text(
                    "INSERT INTO mod_projects.project_tasks "
                    "(id, tenant_id, project_id, title, status, priority) "
                    "VALUES (:id, :t, :p, 'Task', 'todo', 'normal')"
                ),
                {"id": ids[key], "t": ids[tenant], "p": ids[project]},
            )
        for key, tenant, project, task in (
            ("c_proj", "ta", "pa", None),
            ("c_task", "ta", "pa", "task_a"),
            ("c_b", "tb", "pb", None),
        ):
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} "  # noqa: S608
                    "(id, tenant_id, project_id, task_id, body, is_internal) "
                    "VALUES (:id, :t, :p, :task, 'hello', false)"
                ),
                {
                    "id": ids[key],
                    "t": ids[tenant],
                    "p": ids[project],
                    "task": ids[task] if task else None,
                },
            )
    engine.dispose()
    return ids


def _as_app(app_url: str, tenant: uuid.UUID | None):
    engine = create_engine(app_url)
    conn = engine.connect()
    if tenant is not None:
        conn.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(tenant)},
        )
    conn.commit()
    return engine, conn


def test_the_fixture_supplies_every_not_null_column_without_a_default(
    projects_database: tuple[str, str],
) -> None:
    admin_url, _ = projects_database
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        for table, supplied in _SUPPLIED.items():
            schema = "public" if table == "tenants" else "mod_projects"
            required = set(
                conn.scalars(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = :t "
                        "AND is_nullable = 'NO' AND column_default IS NULL"
                    ),
                    {"s": schema, "t": table},
                )
            )
            assert required <= supplied, (table, sorted(required - supplied))
    engine.dispose()


def test_forced_rls_a_tenant_policy_and_exact_column_set(
    projects_database: tuple[str, str],
) -> None:
    admin_url, _ = projects_database
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        assert conn.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE oid = 'mod_projects.project_comments'::regclass"
            )
        ).one() == (True, True)
        assert conn.scalars(
            text(
                "SELECT policyname FROM pg_policies WHERE schemaname = 'mod_projects' "
                "AND tablename = 'project_comments'"
            )
        ).all() == ["project_comments_tenant_isolation"]
        columns = set(
            conn.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns WHERE "
                    "table_schema = 'mod_projects' AND table_name = 'project_comments'"
                )
            )
        )
    engine.dispose()
    assert columns == {
        "id",
        "tenant_id",
        "project_id",
        "task_id",
        "body",
        "is_internal",
        "author_id",
        "created_at",
        "updated_at",
        "withdrawn_at",
        "withdrawn_by_id",
    }


def test_another_tenant_cannot_read_add_to_or_withdraw_and_no_tenant_sees_nothing(
    projects_database: tuple[str, str],
) -> None:
    admin_url, app_url = projects_database
    ids = _seed(admin_url)
    engine, conn = _as_app(app_url, ids["tb"])
    try:
        seen = conn.scalars(text(f"SELECT id FROM {_TABLE}")).all()  # noqa: S608
        assert seen == [ids["c_b"]]
        # Add to tenant A's project as tenant B: the policy's WITH CHECK refuses.
        with pytest.raises(DBAPIError, match="row-level security"):
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (id, tenant_id, project_id, is_internal, "  # noqa: S608
                    "body) VALUES (:id, :t, :p, false, 'x')"
                ),
                {"id": uuid.uuid4(), "t": ids["ta"], "p": ids["pa"]},
            )
        conn.rollback()
        # Withdraw tenant A's comment: the row is invisible, so nothing changes.
        result = conn.execute(
            text(
                f"UPDATE {_TABLE} SET withdrawn_at = now(), "  # noqa: S608
                "withdrawn_by_id = :a WHERE id = :id"
            ),
            {"a": uuid.uuid4(), "id": ids["c_proj"]},
        )
        assert result.rowcount == 0
        conn.rollback()
    finally:
        conn.close()
        engine.dispose()
    engine, conn = _as_app(app_url, None)
    try:
        assert conn.scalars(text(f"SELECT id FROM {_TABLE}")).all() == []  # noqa: S608
    finally:
        conn.close()
        engine.dispose()


def test_a_task_of_another_project_and_a_cross_tenant_task_are_refused_by_the_database(
    projects_database: tuple[str, str],
) -> None:
    admin_url, _ = projects_database
    ids = _seed(admin_url)
    engine = create_engine(admin_url)
    insert = text(
        f"INSERT INTO {_TABLE} (id, tenant_id, project_id, task_id, is_internal, "  # noqa: S608
        "body) VALUES (:id, :t, :p, :task, false, 'x')"
    )
    try:
        for tenant, project, task in (
            ("ta", "pa", "task_a2"),  # task of project 2 under project 1
            ("ta", "pa", "task_b"),  # task of another tenant
            ("tb", "pa", "task_a"),  # project of another tenant
        ):
            with engine.begin() as conn, pytest.raises(DBAPIError, match="foreign key"):
                conn.execute(
                    insert,
                    {
                        "id": uuid.uuid4(),
                        "t": ids[tenant],
                        "p": ids[project],
                        "task": ids[task],
                    },
                )
        # The flag has no default: leaving it out is refused.
        with engine.begin() as conn, pytest.raises(DBAPIError, match="is_internal"):
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (id, tenant_id, project_id, body) "  # noqa: S608
                    "VALUES (:id, :t, :p, 'x')"
                ),
                {"id": uuid.uuid4(), "t": ids["ta"], "p": ids["pa"]},
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "assignment",
    [
        "author_id = gen_random_uuid()",
        "created_at = now() - interval '1 day'",
        "project_id = project_id",
        "task_id = NULL",
        "is_internal = NOT is_internal",
        "tenant_id = tenant_id",
        "id = gen_random_uuid()",
    ],
)
def test_app_user_cannot_change_the_subject_author_date_or_flag(
    projects_database: tuple[str, str], assignment: str
) -> None:
    admin_url, app_url = projects_database
    ids = _seed(admin_url)
    engine, conn = _as_app(app_url, ids["ta"])
    try:
        with pytest.raises(DBAPIError, match="permission denied"):
            conn.execute(
                text(f"UPDATE {_TABLE} SET {assignment} WHERE id = :id"),  # noqa: S608
                {"id": ids["c_proj"]},
            )
    finally:
        conn.close()
        engine.dispose()


def test_the_trigger_refuses_the_same_changes_to_a_role_that_has_the_rights(
    projects_database: tuple[str, str],
) -> None:
    admin_url, _ = projects_database
    ids = _seed(admin_url)
    engine = create_engine(admin_url)
    try:
        for assignment in (
            "author_id = gen_random_uuid()",
            "created_at = now() - interval '1 day'",
            "is_internal = NOT is_internal",
            "task_id = NULL",
        ):
            with (
                engine.begin() as conn,
                pytest.raises(DBAPIError, match="subject, author and date are fixed"),
            ):
                conn.execute(
                    text(f"UPDATE {_TABLE} SET {assignment} WHERE id = :id"),  # noqa: S608
                    {"id": ids["c_task"]},
                )
    finally:
        engine.dispose()


def test_text_cannot_be_changed_deleted_unwithdrawn_or_erased_while_active(
    projects_database: tuple[str, str],
) -> None:
    admin_url, app_url = projects_database
    ids = _seed(admin_url)
    engine, conn = _as_app(app_url, ids["ta"])
    try:
        for statement, message in (
            ("SET body = 'edited'", "can only be withdrawn"),
            ("SET body = NULL", "can only be withdrawn"),  # erase while active
            ("SET updated_at = now()", "can only be withdrawn"),
        ):
            with pytest.raises(DBAPIError, match=message):
                conn.execute(
                    text(f"UPDATE {_TABLE} {statement} WHERE id = :id"),
                    {"id": ids["c_proj"]},
                )
            conn.rollback()
        # Withdraw once, with the text changed in the same statement: refused.
        with pytest.raises(DBAPIError, match="cannot be edited"):
            conn.execute(
                text(
                    f"UPDATE {_TABLE} SET withdrawn_at = now(), "  # noqa: S608
                    "withdrawn_by_id = gen_random_uuid(), body = 'edited' "
                    "WHERE id = :id"
                ),
                {"id": ids["c_proj"]},
            )
        conn.rollback()
        # No removal for the request role.
        with pytest.raises(DBAPIError, match="permission denied"):
            conn.execute(
                text(f"DELETE FROM {_TABLE} WHERE id = :id"),  # noqa: S608
                {"id": ids["c_proj"]},
            )
        conn.rollback()
        assert (
            conn.execute(
                text(
                    f"UPDATE {_TABLE} SET withdrawn_at = now(), "  # noqa: S608
                    "withdrawn_by_id = gen_random_uuid() WHERE id = :id"
                ),
                {"id": ids["c_proj"]},
            ).rowcount
            == 1
        )
        conn.commit()
        for statement in (
            "SET withdrawn_at = NULL, withdrawn_by_id = NULL",
            "SET withdrawn_by_id = gen_random_uuid()",
            "SET body = 'edited'",
        ):
            with pytest.raises(DBAPIError, match="final|cannot be edited"):
                conn.execute(
                    text(f"UPDATE {_TABLE} {statement} WHERE id = :id"),
                    {"id": ids["c_proj"]},
                )
            conn.rollback()
        # Erasing a withdrawn comment works, once the text is already gone it stays.
        assert (
            conn.execute(
                text(f"UPDATE {_TABLE} SET body = NULL WHERE id = :id"),  # noqa: S608
                {"id": ids["c_proj"]},
            ).rowcount
            == 1
        )
        conn.commit()
        assert (
            conn.scalar(
                text(f"SELECT body FROM {_TABLE} WHERE id = :id"),  # noqa: S608
                {"id": ids["c_proj"]},
            )
            is None
        )
    finally:
        conn.close()
        engine.dispose()


def test_a_blank_body_and_half_a_withdrawal_are_refused_by_the_checks(
    projects_database: tuple[str, str],
) -> None:
    admin_url, _ = projects_database
    ids = _seed(admin_url)
    engine = create_engine(admin_url)
    insert = (
        f"INSERT INTO {_TABLE} (id, tenant_id, project_id, is_internal, body"  # noqa: S608
        "{extra_columns}) VALUES (:id, :t, :p, false, :body{extra_values})"
    )
    try:
        for body in ("", "   ", "\t\n", "\u00a0", "\u3000 "):
            with (
                engine.begin() as conn,
                pytest.raises(DBAPIError, match="ck_project_comments_body"),
            ):
                conn.execute(
                    text(insert.format(extra_columns="", extra_values="")),
                    {"id": uuid.uuid4(), "t": ids["ta"], "p": ids["pa"], "body": body},
                )
        with (
            engine.begin() as conn,
            pytest.raises(DBAPIError, match="ck_project_comments_body"),
        ):
            conn.execute(
                text(insert.format(extra_columns="", extra_values="")),
                {"id": uuid.uuid4(), "t": ids["ta"], "p": ids["pa"], "body": None},
            )
        with (
            engine.begin() as conn,
            pytest.raises(DBAPIError, match="ck_project_comments_withdrawn"),
        ):
            conn.execute(
                text(
                    insert.format(
                        extra_columns=", withdrawn_at", extra_values=", now()"
                    )
                ),
                {"id": uuid.uuid4(), "t": ids["ta"], "p": ids["pa"], "body": "x"},
            )
        # A withdrawn comment may hold no text.
        with engine.begin() as conn:
            conn.execute(
                text(
                    insert.format(
                        extra_columns=", withdrawn_at, withdrawn_by_id",
                        extra_values=", now(), gen_random_uuid()",
                    )
                ),
                {"id": uuid.uuid4(), "t": ids["ta"], "p": ids["pa"], "body": None},
            )
    finally:
        engine.dispose()


def test_removing_a_project_or_a_task_still_removes_its_comments(
    projects_database: tuple[str, str],
) -> None:
    admin_url, app_url = projects_database
    ids = _seed(admin_url)
    engine, conn = _as_app(app_url, ids["ta"])
    try:
        conn.execute(
            text("DELETE FROM mod_projects.project_tasks WHERE id = :id"),
            {"id": ids["task_a"]},
        )
        conn.commit()
        remaining = conn.scalars(text(f"SELECT id FROM {_TABLE}")).all()  # noqa: S608
        assert remaining == [ids["c_proj"]]
        conn.execute(
            text("DELETE FROM mod_projects.projects WHERE id = :id"), {"id": ids["pa"]}
        )
        conn.commit()
        assert conn.scalars(text(f"SELECT id FROM {_TABLE}")).all() == []  # noqa: S608
    finally:
        conn.close()
        engine.dispose()


def test_the_full_acl_is_exactly_the_intended_grants(
    projects_database: tuple[str, str],
) -> None:
    migration = import_module(
        "dotmac_projects.migrations.versions.pj_0002_project_comments"
    )
    admin_url, _ = projects_database
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        table = {
            tuple(row)
            for row in conn.execute(
                text(
                    "SELECT CASE a.grantee WHEN 0 THEN 'PUBLIC' "
                    "ELSE pg_get_userbyid(a.grantee) END, a.privilege_type "
                    "FROM pg_class c, LATERAL aclexplode(c.relacl) a "
                    "WHERE c.oid = 'mod_projects.project_comments'::regclass "
                    "AND a.grantee <> c.relowner"
                )
            )
        }
        columns = {
            tuple(row)
            for row in conn.execute(
                text(
                    "SELECT t.attname, CASE a.grantee WHEN 0 THEN 'PUBLIC' "
                    "ELSE pg_get_userbyid(a.grantee) END, a.privilege_type "
                    "FROM pg_attribute t, LATERAL aclexplode(t.attacl) a "
                    "WHERE t.attrelid = 'mod_projects.project_comments'::regclass "
                    "AND a.grantee <> (SELECT relowner FROM pg_class "
                    "WHERE oid = t.attrelid)"
                )
            )
        }
        function = conn.scalar(
            text(
                "SELECT proacl::text FROM pg_proc WHERE oid = "
                "'mod_projects.project_comments_guard()'::regprocedure"
            )
        )
        flags = conn.execute(
            text(
                "SELECT prosecdef, proconfig FROM pg_proc WHERE oid = "
                "'mod_projects.project_comments_guard()'::regprocedure"
            )
        ).one()
    engine.dispose()
    # No other role, no REFERENCES, TRIGGER, DELETE or TRUNCATE, nothing to PUBLIC.
    assert table == {("app_user", "SELECT"), ("app_user", "INSERT")}
    assert columns == {
        (column, "app_user", "UPDATE") for column in migration._UPDATABLE
    }
    # The guard function: not definer rights, pinned search_path, no PUBLIC execute.
    assert flags[0] is False
    assert flags[1] == ["search_path=pg_catalog, pg_temp"]
    assert function is not None
    assert not any(part.startswith("=") for part in function.strip("{}").split(","))


def test_upgrade_from_pj_0001_with_data_and_downgrade_refuses_while_rows_exist(
    projects_database: tuple[str, str],
) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    admin_url, _ = projects_database
    migration = import_module(
        "dotmac_projects.migrations.versions.pj_0002_project_comments"
    )
    assert migration.down_revision == "pj_0001_projects"
    ids = _seed(admin_url)  # projects and tasks exist beside the comments table
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        # Empty: allowed.  Remove the comments in a transaction that is rolled back,
        # so the fixture rows survive for the second half.
        transaction = conn.begin()
        conn.execute(text(f"TRUNCATE {_TABLE}"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
            assert conn.scalar(text(f"SELECT to_regclass('{_TABLE}')")) is None
            assert (
                conn.scalar(
                    text("SELECT to_regproc('mod_projects.project_comments_guard')")
                )
                is None
            )
            # Upgrade again over projects and tasks that already hold rows.
            migration.upgrade()
        assert conn.scalar(text(f"SELECT to_regclass('{_TABLE}')")) is not None
        assert conn.scalar(
            text(
                "SELECT relforcerowsecurity FROM pg_class "
                "WHERE oid = 'mod_projects.project_comments'::regclass"
            )
        )
        assert conn.scalar(text("SELECT count(*) FROM mod_projects.projects")) == 3
        transaction.rollback()
    with engine.connect() as conn:
        transaction = conn.begin()
        with Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(RuntimeError, match="project comments exist"):
                migration.downgrade()
        transaction.rollback()
        assert conn.scalar(text(f"SELECT count(*) FROM {_TABLE}")) == 3  # noqa: S608
    engine.dispose()
    assert ids


def test_downgrade_fails_closed_for_a_role_that_cannot_bypass_row_security(
    projects_database: tuple[str, str],
) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from tests.test_projects_isolation import _superuser_url, _url_for

    admin_url, _ = projects_database
    _seed(admin_url)
    migration = import_module(
        "dotmac_projects.migrations.versions.pj_0002_project_comments"
    )
    role = f"pj2_probe_{uuid.uuid4().hex[:10]}"
    super_url = _url_for(_superuser_url(), admin_url.rpartition("/")[2])
    setup = create_engine(super_url, isolation_level="AUTOCOMMIT")
    probe = create_engine(super_url)
    try:
        with setup.connect() as conn:
            conn.execute(text(f"CREATE ROLE {role} NOLOGIN NOBYPASSRLS INHERIT"))
            conn.execute(text(f"GRANT app_admin TO {role}"))
        with probe.connect() as conn:
            transaction = conn.begin()
            conn.execute(text(f"SET LOCAL ROLE {role}"))
            # With no tenant set FORCE RLS shows this role zero rows.  Without
            # row_security = off the guard would read "empty" and drop the table
            # and its data; with it PostgreSQL errors instead.
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(DBAPIError, match="row-level security"):
                    migration.downgrade()
            transaction.rollback()
        with probe.connect() as conn:
            assert conn.scalar(text(f"SELECT to_regclass('{_TABLE}')"))
            assert conn.scalar(text(f"SELECT count(*) FROM {_TABLE}")) == 3  # noqa: S608
    finally:
        with setup.connect() as conn:
            conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        setup.dispose()
        probe.dispose()


class _AllowAll:
    def holds(self, *, tenant_id: uuid.UUID, actor_ref: str, code: str) -> bool:
        return code == "projects.comment.erase"


def _open_session(app_url: str, tenant: uuid.UUID, *, timeout: bool):
    engine = create_engine(app_url)
    conn = engine.connect()
    transaction = conn.begin()
    conn.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tenant)}
    )
    if timeout:
        conn.execute(text("SET LOCAL lock_timeout = '500ms'"))
    return engine, conn, transaction, Session(bind=conn)


def _close(engine, conn, transaction, db) -> None:
    db.close()
    transaction.rollback()
    conn.close()
    engine.dispose()


def test_the_service_runs_on_postgres_and_include_internal_false_hides_internal(
    projects_database: tuple[str, str],
) -> None:
    from datetime import UTC, datetime

    from dotmac_projects import (
        CommentCreate,
        add_comment,
        list_comments,
        withdraw_comment,
    )

    admin_url, app_url = projects_database
    ids = _seed(admin_url)
    session = _open_session(app_url, ids["ta"], timeout=False)
    db = session[3]
    try:
        internal = add_comment(
            db,
            tenant_id=ids["ta"],
            command=CommentCreate(
                project_id=ids["pa"],
                body="staff only",
                is_internal=True,
                author_id=uuid.uuid4(),
                task_id=ids["task_a"],
            ),
        )
        public = list_comments(
            db,
            tenant_id=ids["ta"],
            project_id=ids["pa"],
            task_id=ids["task_a"],
            include_internal=False,
        )
        assert [item.id for item in public.items] == [ids["c_task"]]
        everyone = list_comments(
            db,
            tenant_id=ids["ta"],
            project_id=ids["pa"],
            task_id=ids["task_a"],
            include_internal=True,
        )
        assert [item.id for item in everyone.items][-1] == internal.id
        done = withdraw_comment(
            db,
            tenant_id=ids["ta"],
            comment_id=internal.id,
            actor_id=uuid.uuid4(),
            occurred_at=datetime.now(UTC),
            erase=True,
            permissions=_AllowAll(),
        )
        assert done.body is None and done.withdrawn_at is not None
        stored = db.execute(
            text(f"SELECT body FROM {_TABLE} WHERE id = :id"),  # noqa: S608
            {"id": internal.id},
        ).scalar_one()
        assert stored is None
    finally:
        _close(*session)


def test_two_withdrawals_at_once_one_wins_and_the_waiting_statement_is_the_for_update(
    projects_database: tuple[str, str],
) -> None:
    from datetime import UTC, datetime

    from dotmac_projects import CommentAlreadyWithdrawn, withdraw_comment

    admin_url, app_url = projects_database
    ids = _seed(admin_url)
    winner, loser = uuid.uuid4(), uuid.uuid4()
    first = _open_session(app_url, ids["ta"], timeout=False)
    second = _open_session(app_url, ids["ta"], timeout=True)
    try:
        withdraw_comment(
            first[3],
            tenant_id=ids["ta"],
            comment_id=ids["c_proj"],
            actor_id=winner,
            occurred_at=datetime.now(UTC),
        )
        with pytest.raises(DBAPIError, match="lock timeout") as blocked:
            withdraw_comment(
                second[3],
                tenant_id=ids["ta"],
                comment_id=ids["c_proj"],
                actor_id=loser,
                occurred_at=datetime.now(UTC),
            )
        # Without the service's lock the waiting statement would be the UPDATE,
        # which times out the same way; only the FOR UPDATE read proves the lock.
        statement = str(blocked.value.statement)
        assert "FOR UPDATE" in statement and statement.lstrip().startswith("SELECT")
    finally:
        _close(*second)
        first[3].commit()
        first[2].commit()
        first[1].close()
        first[0].dispose()
    # After the winner commits, the loser reads the fresh row and is refused.
    retry = _open_session(app_url, ids["ta"], timeout=False)
    try:
        with pytest.raises(CommentAlreadyWithdrawn):
            withdraw_comment(
                retry[3],
                tenant_id=ids["ta"],
                comment_id=ids["c_proj"],
                actor_id=loser,
                occurred_at=datetime.now(UTC),
            )
        actor = retry[1].scalar(
            text(f"SELECT withdrawn_by_id FROM {_TABLE} WHERE id = :id"),  # noqa: S608
            {"id": ids["c_proj"]},
        )
        assert actor == winner
    finally:
        _close(*retry)


def test_a_stale_loaded_comment_is_refreshed_before_the_second_withdrawal(
    projects_database: tuple[str, str],
) -> None:
    """``populate_existing``: a comment already loaded must not hide a withdrawal."""
    from datetime import UTC, datetime

    from dotmac_projects import CommentAlreadyWithdrawn, models, withdraw_comment

    admin_url, app_url = projects_database
    ids = _seed(admin_url)
    session = _open_session(app_url, ids["ta"], timeout=False)
    db = session[3]
    try:
        loaded = db.get(models.ProjectComment, ids["c_proj"])
        assert loaded is not None and loaded.withdrawn_at is None
        admin = create_engine(admin_url)
        with admin.begin() as conn:
            conn.execute(
                text(
                    f"UPDATE {_TABLE} SET withdrawn_at = now(), "  # noqa: S608
                    "withdrawn_by_id = gen_random_uuid() WHERE id = :id"
                ),
                {"id": ids["c_proj"]},
            )
        admin.dispose()
        with pytest.raises(CommentAlreadyWithdrawn):
            withdraw_comment(
                db,
                tenant_id=ids["ta"],
                comment_id=ids["c_proj"],
                actor_id=uuid.uuid4(),
                occurred_at=datetime.now(UTC),
            )
    finally:
        _close(*session)


def test_adding_a_comment_blocks_the_deactivation_of_its_project_until_commit(
    projects_database: tuple[str, str],
) -> None:
    """FOR SHARE on the project: the foreign key alone (KEY SHARE) does not block."""
    from dotmac_projects import CommentCreate, add_comment

    admin_url, app_url = projects_database
    ids = _seed(admin_url)
    first = _open_session(app_url, ids["ta"], timeout=False)
    second = _open_session(app_url, ids["ta"], timeout=True)
    try:
        add_comment(
            first[3],
            tenant_id=ids["ta"],
            command=CommentCreate(
                project_id=ids["pa"],
                body="x",
                is_internal=False,
                author_id=None,
                task_id=ids["task_a"],
            ),
        )
        for table, key in (("projects", "pa"), ("project_tasks", "task_a")):
            with pytest.raises(DBAPIError, match="lock timeout"):
                second[1].execute(
                    text(
                        f"UPDATE mod_projects.{table} SET is_active = false "  # noqa: S608
                        "WHERE id = :id"
                    ),
                    {"id": ids[key]},
                )
            _close(*second)
            second = _open_session(app_url, ids["ta"], timeout=True)
    finally:
        _close(*second)
        _close(*first)

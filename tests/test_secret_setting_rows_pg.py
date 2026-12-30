# ruff: noqa: S608 -- fixed table names, made-up rows
"""Kernel `0048`: who may only read settings sees no secret one.

Every change is made inside a transaction that is rolled back.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from tests.test_tenant_audit_log_prerequisite import _catalog

SETTINGS = "public.domain_settings"
POLICY = "domain_settings_hide_secrets"
NEW = "tenant_settings_secret_rows.v1"
RULE = (
    "NOT is_secret OR pg_catalog.has_table_privilege(current_user, tableoid, 'UPDATE')"
)
DROP = f"DROP POLICY {POLICY} ON {SETTINGS}"


def _add(rule: str, *, kind: str = "RESTRICTIVE", command: str = "SELECT") -> str:
    return (
        f"CREATE POLICY {POLICY} ON {SETTINGS} AS {kind} FOR {command} "
        f"USING ({rule})"
    )


def _require(conn: Connection, name: str) -> None:
    from dotmac_kernel.migrations.verify import require_prerequisites

    require_prerequisites(conn, (name,))


def _refused(conn: Connection, name: str, reason: str) -> None:
    from dotmac_kernel.migrations.verify import PrerequisiteNotSatisfiedError

    with pytest.raises(PrerequisiteNotSatisfiedError, match=reason):
        _require(conn, name)


@pytest.mark.parametrize("name", ["tenant_settings.v1", NEW])
def test_the_migrated_database_is_accepted(name: str) -> None:
    with _catalog() as conn:
        _require(conn, name)


def test_without_the_rule_the_storage_stands_and_the_new_effect_does_not() -> None:
    """A module migration may run before `0048`."""
    with _catalog([DROP]) as conn:
        _require(conn, "tenant_settings.v1")
        _refused(conn, NEW, "lacks the restrictive row policy")


#: Seven forms that are not the rule, and three more of the same kind.
OTHER_FORMS = {
    "an app's own rule beside the kernel's": [
        f"CREATE POLICY app_own ON {SETTINGS} AS RESTRICTIVE FOR SELECT "
        "USING (NOT is_secret)"
    ],
    "an app's own rule instead": [
        DROP,
        f"CREATE POLICY app_own ON {SETTINGS} AS RESTRICTIVE FOR SELECT "
        "USING (NOT is_secret)",
    ],
    "permissive": [DROP, _add(RULE, kind="PERMISSIVE")],
    "asks for SELECT": [DROP, _add(RULE.replace("'UPDATE'", "'SELECT'"))],
    "or true": [DROP, _add(f"{RULE} OR true")],
    "for every command": [DROP, _add(RULE, command="ALL")],
    "for one role": [DROP, _add(RULE).replace(" USING", " TO app_user USING")],
    "another mark": [DROP, _add(RULE.replace("NOT is_secret", "is_active"))],
    "look-alike function": [
        DROP,
        "CREATE FUNCTION public.has_table_privilege(name, oid, text) "
        "RETURNS boolean LANGUAGE sql AS 'SELECT true'",
        _add(RULE.replace("pg_catalog.", "public.")),
    ],
    "a published rule missing": [
        f"DROP POLICY domain_settings_platform_all ON {SETTINGS}"
    ],
}


@pytest.mark.parametrize("name", ["tenant_settings.v1", NEW])
@pytest.mark.parametrize("form", sorted(OTHER_FORMS))
def test_any_other_form_is_refused(form: str, name: str) -> None:
    with _catalog(OTHER_FORMS[form]) as conn:
        _refused(conn, name, "row policies|no other function")


def test_the_feature_flags_still_take_the_published_rules_only() -> None:
    with _catalog() as conn:
        _require(conn, "tenant_feature_flags.v1")


# ── who sees what ───────────────────────────────────────────────────────────


def _rows(conn: Connection) -> uuid.UUID:
    """A plain and a secret row, at the platform and for one tenant."""
    tenant = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO public.tenants (id, slug, name) "
            "VALUES (:id, :slug, 'Secret rows')"
        ),
        {"id": tenant, "slug": f"secret-rows-{tenant}"},
    )
    conn.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tenant)}
    )
    for owner, kind in ((None, "platform"), (tenant, "tenant")):
        for key, secret in (("probe_plain", False), ("probe_secret", True)):
            conn.execute(
                text(
                    f"INSERT INTO {SETTINGS} (id, tenant_id, scope_kind, domain, key, "
                    "value_text, is_secret) VALUES (gen_random_uuid(), :tenant, "
                    ":kind, 'auth', :key, 'made up', :secret)"
                ),
                {"tenant": owner, "kind": kind, "key": key, "secret": secret},
            )
    return tenant


def _seen(conn: Connection, where: str = "true") -> list[tuple[str, str]]:
    return sorted(
        (str(kind), str(key))
        for kind, key in conn.execute(
            text(
                f"SELECT scope_kind, key FROM {SETTINGS} "
                f"WHERE key LIKE 'probe\\_%' AND {where}"
            )
        )
    )


def _denied(conn: Connection, statement: str) -> None:
    point = conn.begin_nested()
    with pytest.raises(DBAPIError, match="permission denied|row-level security"):
        conn.execute(text(statement))
    point.rollback()


def _reader(conn: Connection, *extra: str, options: str = "") -> str:
    name = f"probe_{uuid.uuid4().hex[:12]}"
    conn.execute(text(f"CREATE ROLE {name} {options}"))
    conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {name}"))
    conn.execute(
        text(f"GRANT EXECUTE ON FUNCTION public.app_current_tenant_id() TO {name}")
    )
    for right in ("SELECT", *extra):
        conn.execute(text(f"GRANT {right} ON {SETTINGS} TO {name}"))
    return name


PLAIN = [("platform", "probe_plain"), ("tenant", "probe_plain")]
TENANT_ROWS = [("tenant", "probe_plain"), ("tenant", "probe_secret")]
ALL = [("platform", "probe_plain"), ("platform", "probe_secret"), *TENANT_ROWS]


@pytest.mark.parametrize(
    "options, extra",
    [
        ("", ()),
        ("NOINHERIT", ()),
        ("", ("INSERT",)),
        # Changing one column is not the right to change settings.
        ("", ("UPDATE (value_text)",)),
    ],
    ids=["read", "inherits-nothing", "read-and-add", "one-column"],
)
def test_a_login_without_update_sees_no_secret_row(
    options: str, extra: tuple[str, ...]
) -> None:
    with _catalog() as conn:
        _rows(conn)
        role = _reader(conn, *extra, options=options)
        conn.execute(text(f"SET LOCAL SESSION AUTHORIZATION {role}"))
        assert _seen(conn) == PLAIN
        assert _seen(conn, "key = 'probe_secret'") == []
        _denied(conn, "SET ROLE app_user")
        _denied(conn, f"DELETE FROM {SETTINGS}")


def test_who_may_change_settings_reads_adds_and_changes_secret_ones() -> None:
    with _catalog() as conn:
        _rows(conn)
        for role, owner, kind in (
            ("app_user", "public.app_current_tenant_id()", "tenant"),
            ("platform_api", "NULL", "platform"),
        ):
            point = conn.begin_nested()
            conn.execute(text(f"SET LOCAL ROLE {role}"))
            assert _seen(conn) == ALL
            added = conn.execute(
                text(
                    f"INSERT INTO {SETTINGS} (id, tenant_id, scope_kind, domain, "
                    f"key, value_text, is_secret) VALUES (gen_random_uuid(), {owner}, "
                    f"'{kind}', 'auth', 'probe_added', 'made up', true) "
                    "RETURNING key"
                )
            ).scalar_one()
            assert added == "probe_added"
            changed = conn.execute(
                text(
                    f"UPDATE {SETTINGS} SET value_text = 'other' "
                    "WHERE key = 'probe_added' AND is_secret"
                )
            )
            assert changed.rowcount == 1
            point.rollback()


def test_rows_written_before_the_rule_are_hidden_by_it() -> None:
    """A filled database, upgraded."""
    import importlib.util
    from pathlib import Path

    from dotmac_kernel.migrations import versions_dir

    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    path = Path(versions_dir()) / "20261225_0048_secret_setting_rows.py"
    spec = importlib.util.spec_from_file_location("secret_setting_rows", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    with _catalog([DROP]) as conn:
        _rows(conn)
        role = _reader(conn)
        point = conn.begin_nested()
        conn.execute(text(f"SET LOCAL ROLE {role}"))
        assert _seen(conn, "key = 'probe_secret'") != []
        point.rollback()

        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
        _require(conn, NEW)
        point = conn.begin_nested()
        conn.execute(text(f"SET LOCAL ROLE {role}"))
        assert _seen(conn) == PLAIN
        point.rollback()

        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
        _require(conn, "tenant_settings.v1")
        _refused(conn, NEW, "lacks the restrictive row policy")

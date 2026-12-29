"""The `tenant_settings.v1` check against real catalogue drift.

Each change is made inside a transaction that is rolled back.
"""

from __future__ import annotations

import pytest

from tests.test_tenant_audit_log_prerequisite import _catalog

SETTINGS = "public.domain_settings"
HISTORY = "public.domain_setting_history"
NIL = "'00000000-0000-0000-0000-000000000000'"
TENANT = "tenant_id = public.app_current_tenant_id()"


def _require(conn) -> None:
    from dotmac_kernel.migrations.verify import require_prerequisites

    require_prerequisites(conn, ("tenant_settings.v1",))


def test_the_migrated_kernel_tables_are_accepted() -> None:
    with _catalog() as conn:
        _require(conn)


def test_the_scope_index_may_list_its_columns_in_another_order() -> None:
    reordered = (
        "DROP INDEX public.uq_domain_settings_scope",
        f"CREATE UNIQUE INDEX uq_reordered ON {SETTINGS} (domain, key, "
        f"COALESCE(tenant_id, {NIL}), scope_kind, COALESCE(scope_id, {NIL}))",
    )
    with _catalog(reordered) as conn:
        _require(conn)


@pytest.mark.parametrize("told", ["text", "boolean NOT NULL DEFAULT false"])
def test_a_later_column_of_the_owner_is_no_drift(told: str) -> None:
    with _catalog((f"ALTER TABLE {HISTORY} ADD COLUMN note {told}",)) as conn:
        _require(conn)


DRIFT = {
    "no-settings": (f"DROP TABLE {SETTINGS} CASCADE", "does not exist"),
    "no-history": (f"DROP TABLE {HISTORY}", "does not exist"),
    "missing-column": (
        f"ALTER TABLE {SETTINGS} DROP COLUMN is_active",
        "columns differ",
    ),
    # who writes by the promise doesn't know this column: every write would fail
    "extra-column-nobody-fills": (
        f"ALTER TABLE {HISTORY} ADD COLUMN note text NOT NULL DEFAULT ''; "
        f"ALTER TABLE {HISTORY} ALTER COLUMN note DROP DEFAULT",
        "columns differ",
    ),
    "short-domain": (
        f"ALTER TABLE {SETTINGS} ALTER COLUMN domain TYPE varchar(20)",
        "length=20",
    ),
    "wrong-scope-default": (
        f"ALTER TABLE {SETTINGS} ALTER COLUMN scope_kind SET DEFAULT 'tenant'",
        "server default",
    ),
    "invented-default": (
        f"ALTER TABLE {HISTORY} ALTER COLUMN change_reason SET DEFAULT 'x'",
        "server default",
    ),
    "no-scope-check": (
        f"ALTER TABLE {SETTINGS} " "DROP CONSTRAINT ck_domain_settings_scope_alignment",
        "check constraints differ",
    ),
    "closed-domain": (
        f"ALTER TABLE {SETTINGS} ADD CONSTRAINT closed "
        "CHECK (domain IN ('auth')) NOT VALID",
        "check constraints differ",
    ),
    "no-unique": ("DROP INDEX public.uq_domain_settings_scope", "unique indexes"),
    "unique-without-scope": (
        "DROP INDEX public.uq_domain_settings_scope; "
        f"CREATE UNIQUE INDEX uq_domain_settings_scope ON {SETTINGS} "
        f"(COALESCE(tenant_id, {NIL}), domain, key)",
        "unique indexes",
    ),
    "second-unique": (
        f"CREATE UNIQUE INDEX proof_unique ON {SETTINGS} (domain, key)",
        "unique indexes",
    ),
    "tenant-link-kept-rows": (
        f"ALTER TABLE {SETTINGS} DROP CONSTRAINT domain_settings_tenant_id_fkey",
        "foreign keys differ",
    ),
    "history-dies-with-setting": (
        f"ALTER TABLE {HISTORY} "
        "DROP CONSTRAINT domain_setting_history_setting_id_fkey, "
        f"ADD FOREIGN KEY (setting_id) REFERENCES {SETTINGS}(id) "
        "ON DELETE CASCADE",
        "foreign keys differ",
    ),
    # Setting history must outlive the person, so the key to parties may be
    # absent (0039 drops it). Any other key from that column is still drift.
    "actor-link-takes-history": (
        f"ALTER TABLE {HISTORY} ADD CONSTRAINT proof_actor "
        "FOREIGN KEY (changed_by_party_id) REFERENCES public.parties(id) "
        "ON DELETE CASCADE",
        "foreign keys differ",
    ),
    "no-rls": (
        f"ALTER TABLE {HISTORY} DISABLE ROW LEVEL SECURITY",
        "ENABLEd and FORCEd",
    ),
    "no-force": (
        f"ALTER TABLE {SETTINGS} NO FORCE ROW LEVEL SECURITY",
        "ENABLEd and FORCEd",
    ),
    "or-true": (
        f"ALTER POLICY domain_settings_write_del ON {SETTINGS} "
        f"USING ({TENANT} OR true)",
        "row policies",
    ),
    "extra-policy": (
        f"CREATE POLICY proof_bypass ON {HISTORY} USING (true)",
        "row policies",
    ),
    "no-platform-policy": (
        f"DROP POLICY domain_settings_platform_all ON {SETTINGS}",
        "row policies",
    ),
    "history-update": (
        f"GRANT UPDATE ON {HISTORY} TO app_user",
        "must not hold UPDATE",
    ),
    "history-delete-public": (
        f"GRANT DELETE ON {HISTORY} TO PUBLIC",
        "must not hold DELETE",
    ),
    "history-column-update": (
        f"GRANT UPDATE (value_after) ON {HISTORY} TO platform_api",
        "column-level UPDATE",
    ),
    "settings-truncate": (
        f"GRANT TRUNCATE ON {SETTINGS} TO app_user",
        "must not hold TRUNCATE",
    ),
    "history-cannot-append": (
        f"REVOKE INSERT ON {HISTORY} FROM app_user",
        "needs table-level INSERT",
    ),
    "settings-cannot-update": (
        f"REVOKE UPDATE ON {SETTINGS} FROM platform_api",
        "needs table-level UPDATE",
    ),
    "helper-replaced": (
        "CREATE OR REPLACE FUNCTION public.app_current_tenant_id() RETURNS uuid "
        "LANGUAGE plpgsql STABLE AS $$ BEGIN RETURN NULL; END $$",
        "accepted Kernel body",
    ),
}


def _split(statements: str) -> list[str]:
    """Two statements are joined by "; "; a function body is one statement."""
    return [statements] if "$$" in statements else statements.split("; ")


@pytest.mark.parametrize("case", sorted(DRIFT))
def test_drift_is_refused_with_the_reason(case: str) -> None:
    from dotmac_kernel.migrations.verify import PrerequisiteNotSatisfiedError

    statements, expected = DRIFT[case]
    with _catalog(_split(statements)) as conn:
        with pytest.raises(PrerequisiteNotSatisfiedError, match=expected) as refused:
            _require(conn)
    assert "tenant_settings.v1" in str(refused.value)


def test_the_published_shape_with_the_actor_link_is_accepted() -> None:
    link = (
        f"ALTER TABLE {HISTORY} ADD CONSTRAINT "
        "domain_setting_history_changed_by_party_id_fkey FOREIGN KEY "
        "(changed_by_party_id) REFERENCES public.parties(id) ON DELETE SET NULL"
    )
    with _catalog([link]) as conn:
        _require(conn)

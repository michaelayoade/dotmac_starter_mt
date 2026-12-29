"""The planted cases for ``module_lineage``."""

from __future__ import annotations

from tests.architecture.module_lineage import unprotected

SECURED = (
    'op.execute("ALTER TABLE mod_x.a ENABLE ROW LEVEL SECURITY;")\n'
    'op.execute("ALTER TABLE mod_x.a FORCE ROW LEVEL SECURITY;")\n'
    'op.execute("CREATE POLICY a_i ON mod_x.a "\n    "USING (true)")\n'
    'op.execute("GRANT SELECT ON mod_x.a TO app_user;")\n'
)


def test_a_secured_table_passes() -> None:
    assert unprotected([SECURED], "mod_x", "a") == []


def test_a_table_without_force_or_at_all_is_named() -> None:
    weak = SECURED.replace("FORCE", "NO FORCE")
    assert unprotected([weak], "mod_x", "a") == [
        "ALTER TABLE mod_x.a FORCE ROW LEVEL SECURITY"
    ]
    assert len(unprotected([SECURED], "mod_x", "b")) == 4

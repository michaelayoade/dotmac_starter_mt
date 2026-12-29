"""Structural canaries for the customer-account owner."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from dotmac_customers import models, service
from dotmac_customers.manifest import module
from dotmac_kernel.namespaces import CUSTOMERS_MIGRATION_OWNER, MIGRATION_OWNER_LEDGER

ROOT = Path(inspect.getfile(service)).parent
MIGRATION = ROOT / "migrations/versions/cu_0001_customer_accounts.py"


def test_manifest_owns_only_customer_account_state() -> None:
    assert CUSTOMERS_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert (module.code, module.short_code, module.migration_prefix) == (
        "customers",
        "customers",
        "cu",
    )
    assert module.db_schema == "mod_customers"
    assert tuple(module.tables) == (
        "customer_accounts",
        "customer_profiles",
        "customer_party_references",
        "customer_contacts",
        "customer_contact_marks",
        "customer_addresses",
    )
    assert tuple(module.platform_tables) == ()
    assert set(module.requires) == {
        "tenant_scope_catalog.v1",
        "module_database_roles.v1",
        # The commands write the tenant audit trail and create the person.
        "tenant_audit_log.v1",
        "identity_admin.v1",
        # The screens read the tenant's date settings.
        "tenant_settings.v1",
        "party_person_catalog.v1",
        "places.v1",
    }


def test_every_table_is_directly_tenant_scoped() -> None:
    for table_name in module.tables:
        table = models.metadata_table(table_name)
        assert table.schema == "mod_customers"
        assert table.c.tenant_id.nullable is False
        uniques = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in uniques, table_name


def test_customer_tables_do_not_reopen_identity_reachability_or_commercial_terms() -> (
    None
):
    forbidden = {
        "email",
        "phone",
        "password_hash",
        "address",
        "latitude",
        "longitude",
        "plan_id",
        "price",
        "currency",
        "billing_cycle",
        "subscription_status",
        "service_status",
    }
    columns = {
        column.name
        for table_name in module.tables
        for column in models.metadata_table(table_name).columns
    }
    assert not (columns & forbidden)


def test_internal_relations_are_composite_tenant_foreign_keys() -> None:
    for table_name in ("customer_profiles", "customer_party_references"):
        table = models.metadata_table(table_name)
        internal = [
            constraint
            for constraint in table.foreign_key_constraints
            if any(
                element.target_fullname.startswith("mod_customers.")
                for element in constraint.elements
            )
        ]
        assert len(internal) == 1
        assert tuple(column.name for column in internal[0].columns) == (
            "tenant_id",
            "account_id",
        )


def test_services_are_flush_only_and_package_is_product_independent() -> None:
    offenders: list[str] = []
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {"commit", "rollback"}
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                if name == "app" or name.startswith("app."):
                    offenders.append(f"{path.name}: {name}")
                # Only the web layer (and the manifest that mounts it) may
                # know a web framework; every service stays framework-free.
                if name.startswith(("fastapi", "starlette", "jinja2")) and (
                    path.name != "web.py"
                ):
                    offenders.append(f"{path.name}: {name}")
                # dotmac-ui is the shared owner of screen value shapes; the
                # kernel is the only other package this module may import.
                if name.startswith("dotmac_") and not name.startswith(
                    ("dotmac_customers", "dotmac_kernel", "dotmac_ui")
                ):
                    offenders.append(f"{path.name}: {name}")
    assert not offenders


def test_root_migration_creates_one_forced_rls_plane() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    assigned = {
        target.id: node.value
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert ast.literal_eval(assigned["revision"]) == "cu_0001_customer_accounts"
    assert ast.literal_eval(assigned["down_revision"]) is None
    assert ast.literal_eval(assigned["branch_labels"]) == ("customers",)
    # The root revision is released history and verifies only what existed then;
    # `cu_0002` and `cu_0003` verify the audit and identity effects.
    assert ast.literal_eval(assigned["REQUIRES"]) == (
        "tenant_scope_catalog.v1",
        "module_database_roles.v1",
    )
    assert set(module.requires) >= set(ast.literal_eval(assigned["REQUIRES"]))
    for table in module.tables:
        qualified = f"mod_customers.{table}"
        assert f"{qualified} ENABLE ROW LEVEL SECURITY" in source
        assert f"{qualified} FORCE ROW LEVEL SECURITY" in source
        assert f"CREATE POLICY {table}_tenant_isolation" in source
        assert f"ON {qualified} TO app_user" in source
    assert "TO platform_api" not in source


def test_conflict_savepoint_comes_from_the_engine_free_transactions_module() -> None:
    """A strict-bound runtime refuses ``dotmac_kernel.db``; pin the import path."""
    tree = ast.parse(Path(inspect.getfile(service)).read_text())
    sources = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and any(alias.name == "conflict_savepoint" for alias in node.names)
    }
    assert sources == {"dotmac_kernel.transactions"}


def test_the_staff_surface_conforms_to_the_surface_contract() -> None:
    import dotmac_ui
    from dotmac_kernel.testing.surface_conformance import assert_surface_conformance

    assert_surface_conformance(module, template_dirs=(dotmac_ui.template_dir(),))


def test_permissions_and_audit_actions_are_declared_and_used() -> None:
    from dotmac_customers import commands

    codes = {spec.code: tuple(spec.default_roles) for spec in module.permissions}
    assert codes == {
        "customers.read": ("agent", "supervisor", "admin"),
        "customers.manage": ("supervisor", "admin"),
        "customers.export": ("supervisor", "admin"),
        "customers.identity": ("identity_officer",),
        "customers.import": ("customers.import",),
    }
    assert set(module.audit_actions) == set(commands.AUDIT_ACTIONS)
    source = (ROOT / "commands.py").read_text(encoding="utf-8")
    for action in commands.AUDIT_ACTIONS:
        if action.startswith("customers.account."):
            assert source.count(f"AUDIT_{action.rsplit('.', 1)[1].upper()},") >= 1
            continue
        # contact and address lines are written by their own commands
        area = "contacts" if ".contact." in action else "addresses"
        own = (ROOT / f"{area}.py").read_text(encoding="utf-8")
        name = next(
            line.split(" =")[0]
            for line in own.splitlines()
            if line.endswith(f'"{action}"')
        )
        assert own.count(name) >= 2, action


def test_every_web_route_names_a_declared_permission_and_none_is_public() -> None:
    from dotmac_customers.web import router
    from dotmac_kernel.deps import PERMISSION_CODE_ATTR

    declared = {spec.code for spec in module.permissions}
    routes = [r for r in router.routes if hasattr(r, "dependant")]
    assert {r.name for r in routes} == {
        "list",
        "detail",
        "edit",
    }

    def codes(dependant) -> set[str]:
        found = {
            getattr(d.call, PERMISSION_CODE_ATTR)
            for d in [dependant, *dependant.dependencies]
            if hasattr(d.call, PERMISSION_CODE_ATTR)
        }
        for child in dependant.dependencies:
            found |= codes(child)
        return found

    for route in routes:
        held = codes(route.dependant)
        assert held and held <= declared, route.name
    manage = {"edit"}
    for route in routes:
        expected = "customers.manage" if route.name in manage else "customers.read"
        assert codes(route.dependant) == {expected}, route.name


def test_a_customer_is_made_only_by_the_declared_action_under_manage() -> None:
    """Carried over from the /customers/new page: no module route takes a post
    (the workspace's action routes carry the CSRF check), and making a customer
    asks the right to manage, which an agent and a person with none lack."""
    from dotmac_customers.lists import CREATE, MANAGE
    from dotmac_customers.web import router

    methods = {m for route in router.routes for m in getattr(route, "methods", ())}
    assert methods == {"GET"}
    assert CREATE.permission == MANAGE and CREATE.on == "list"
    roles = {p.code: p.default_roles for p in module.permissions}[MANAGE]
    assert "agent" not in roles


def test_the_api_and_a_file_make_a_customer_by_the_one_form() -> None:
    from dotmac_customers.lists import CREATE, MANAGE
    from dotmac_customers.resource import ACCOUNT

    made = ACCOUNT.kind.declared.spec.action("create")
    assert made.permission == MANAGE
    asked = {f.name.removeprefix("customer_") for f in made.fields}
    assert asked == {f.name for f in CREATE.fields}
    assert ACCOUNT.data in module.datasets and ACCOUNT.api in module.api_routers

"""Drive the self-composed reference app in its own process.

``migrate`` and ``check`` read MIGRATION_DATABASE_URL. ``serve PORT`` reads the
application's own DATABASE_URL and PLATFORM_DATABASE_URL.
"""

from __future__ import annotations

import json
import os
import sys

from tests.reference_app.composition import ROOT, full_assembly, version_locations


def _config():
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("version_locations", " ".join(map(str, version_locations())))
    cfg.attributes["module_plane_selections"] = full_assembly().module_planes
    return cfg


def migrate() -> None:
    from alembic import command

    command.upgrade(_config(), "heads")


def check() -> None:
    """Print one JSON report of the migrated database against the full set."""
    from dotmac_kernel.migrations.catalog import audit_live_schemas, audited_schemas
    from dotmac_kernel.migrations.gate import run_gate
    from dotmac_kernel.migrations.verify import require_runtime_prerequisites
    from dotmac_kernel.modules import ModuleRegistry
    from dotmac_kernel.namespaces import NamespaceRegistry
    from dotmac_kernel.planes import install_module_plane_selections
    from dotmac_kernel.prerequisites import install_prerequisite_bindings
    from sqlalchemy import create_engine, text

    from alembic.script import ScriptDirectory
    from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
    from tests.test_rls_catalog import audit_live_catalog

    spec = full_assembly()
    install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
    install_module_plane_selections(spec.module_planes)
    script = ScriptDirectory.from_config(_config())
    script_heads = sorted(script.get_heads())
    every_revision = {r.revision for r in script.walk_revisions()}
    gate = run_gate(
        spec.modules,
        version_locations(),
        bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
        module_planes=spec.module_planes,
    )
    modules = ModuleRegistry(spec.modules).enabled_order(set())
    registry = NamespaceRegistry.from_manifests(
        spec.modules, module_planes=spec.module_planes
    )
    engine = create_engine(os.environ["MIGRATION_DATABASE_URL"])
    with engine.connect() as conn:
        applied = sorted(
            conn.execute(text("SELECT version_num FROM alembic_version")).scalars()
        )
        require_runtime_prerequisites(conn, modules)
        schemas = audited_schemas(registry)
        reached = {r.revision for r in script.iterate_revisions(applied, "base")}
        report = {
            "stateful_modules": sum(m.is_stateful for m in modules),
            "unreached_revisions": sorted(every_revision - reached),
            "gate_violations": list(gate.violations),
            "script_heads": script_heads,
            "applied_heads": applied,
            "expected_schemas": sorted(schemas),
            "missing_schemas": sorted(
                set(schemas)
                - set(conn.execute(text("SELECT nspname FROM pg_namespace")).scalars())
            ),
            "module_violations": list(audit_live_schemas(conn, registry)),
            "public_violations": audit_live_catalog(conn),
            "catalog": [
                list(row)
                for row in conn.execute(
                    text(
                        "SELECT n.nspname, c.relname, c.relkind::text, "
                        "c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname NOT LIKE 'pg\\_%' "
                        "AND n.nspname <> 'information_schema' ORDER BY 1, 2"
                    )
                )
            ],
        }
    engine.dispose()
    print(json.dumps(report))


def serve(port: str) -> None:
    import uvicorn
    from dotmac_kernel import create_app

    uvicorn.run(create_app(full_assembly()), host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    {"migrate": migrate, "check": check, "serve": serve}[sys.argv[1]](*sys.argv[2:])

"""``alembic/env.py`` proves runtime prerequisites on a COMPLETE database.

The approvals lineage depends on the kernel's head, so a finished upgrade leaves
no ``alembic_version`` row for that head. ``context.get_head_revisions()``
omits it too, so the two sides still match and the proof runs. This pins that:
comparing with ``ScriptDirectory.get_heads()``, which keeps the depended-on
head, would skip the proof silently.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from dotmac_kernel.migrations import verify
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.prerequisites import OUTBOX_RELAY_V1
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent
_KERNEL_VERSIONS = ROOT / (
    "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)


@pytest.fixture
def empty_database(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    superuser = os.getenv("TEST_MIGRATION_DATABASE_URL")
    if not superuser:
        pytest.skip("TEST_MIGRATION_DATABASE_URL not set — this needs Postgres")
    name = f"env_proof_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        base = superuser.rpartition("/")[0]
        setup = create_engine(f"{base}/{name}", isolation_level="AUTOCOMMIT")
        with setup.connect() as conn:
            conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        setup.dispose()
        scheme, _, rest = base.partition("://")
        url = f"{scheme}://app_admin@{rest.rpartition('@')[2]}/{name}"
        monkeypatch.setenv("MIGRATION_DATABASE_URL", url)
        yield url
    finally:
        with server.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


def test_the_proof_runs_when_the_kernel_head_has_no_version_row(
    empty_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from app import assembly as reference

    # The premise needs a module lineage that depends on the kernel's actual
    # head, which the assembly's own bindings need not name.
    kernel_head = ScriptDirectory(str(_KERNEL_VERSIONS.parent)).get_current_head()
    bindings = tuple(
        replace(binding, provider_revision=kernel_head)
        if binding.prerequisite == OUTBOX_RELAY_V1.name
        else binding
        for binding in reference.assembly.prerequisite_bindings
    )
    monkeypatch.setattr(
        reference,
        "assembly",
        replace(reference.assembly, prerequisite_bindings=bindings),
    )

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    approvals = ROOT / (
        "packages/dotmac-approvals/src/dotmac_approvals/migrations/versions"
    )
    locations = cfg.get_main_option("version_locations")
    cfg.set_main_option("version_locations", f"{locations} {approvals}")
    cfg.attributes["module_plane_selections"] = (
        *reference.assembly.module_planes,
        ModulePlaneSelection(module="approvals", planes=(ModulePlane.TENANT,)),
    )
    proofs: list[object] = []
    monkeypatch.setattr(
        verify,
        "require_runtime_prerequisites",
        lambda bind, manifests: proofs.append(manifests),
    )

    command.upgrade(cfg, "0001_initial_tenant_schema")
    assert proofs == [], "a partial upgrade is not a complete database"

    command.upgrade(cfg, "heads")

    engine = create_engine(empty_database)
    with engine.connect() as conn:
        rows = set(conn.scalars(text("SELECT version_num FROM alembic_version")))
    engine.dispose()
    kernel_heads = {
        script.revision
        for script in ScriptDirectory.from_config(cfg).walk_revisions()
        if script.is_head and Path(script.path).parent == _KERNEL_VERSIONS
    }
    assert kernel_heads and not kernel_heads & rows, "the premise no longer holds"
    assert len(proofs) == 1

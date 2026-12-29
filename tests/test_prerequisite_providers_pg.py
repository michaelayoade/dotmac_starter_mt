"""Each prerequisite holds in a database that stops at its bound revision.

Together with ``tests/unit/test_revision_dependencies.py``: that one refuses to
move a released binding, this one refuses the reason to. A verifier that asks
more than its bound revision supplies fails here; the stronger contract is then
a new prerequisite name (``.v2``), not a moved binding.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - this repository's own alembic
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_kernel.migrations.verify import registered_verifiers
from dotmac_kernel.planes import (
    install_module_plane_selections,
    installed_module_plane_selections,
)
from dotmac_kernel.prerequisites import (
    install_prerequisite_bindings,
    installed_bindings,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.assembly import assembly
from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def own_database() -> Iterator[str]:
    given = os.getenv("TEST_MIGRATION_DATABASE_URL")
    if not given:
        pytest.skip("TEST_MIGRATION_DATABASE_URL not set: this needs Postgres")
    server = make_url(given)
    name = f"providers_{uuid.uuid4().hex[:12]}"
    admin = create_engine(server, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield server.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))


@pytest.fixture
def providers() -> Iterator[list[str]]:
    """The bound revisions, each after every one it brings along."""
    before = installed_bindings(), installed_module_plane_selections()
    install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
    install_module_plane_selections(assembly.module_planes)
    scripts = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
    yield sorted(
        {binding.provider_revision for binding in ASSEMBLY_PREREQUISITE_BINDINGS},
        key=lambda revision: len(scripts._upgrade_revs(revision, "base")),
    )
    install_prerequisite_bindings(before[0])
    install_module_plane_selections(before[1])


def test_every_prerequisite_holds_at_its_bound_revision(
    own_database: str, providers: list[str]
) -> None:
    engine = create_engine(own_database, poolclass=NullPool)
    verifiers = registered_verifiers()
    failed = []
    for revision in providers:
        subprocess.run(  # noqa: S603 - this repository's own alembic  # nosec B603
            [sys.executable, "-m", "alembic", "upgrade", revision],
            cwd=ROOT,
            env={**os.environ, "MIGRATION_DATABASE_URL": own_database},
            check=True,
            capture_output=True,
        )
        for binding in ASSEMBLY_PREREQUISITE_BINDINGS:
            if binding.provider_revision != revision:
                continue
            with engine.connect() as connection:
                try:
                    verifiers[binding.prerequisite](connection)
                except Exception as error:
                    failed.append(f"{binding.prerequisite} at {revision}: {error}")
    assert not failed, "\n".join(failed)

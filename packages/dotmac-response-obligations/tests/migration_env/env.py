"""Alembic environment for the module's own tests: the kernel lineage plus this
module's lineage, with the two effects bound to kernel revisions."""

from __future__ import annotations

import os

from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    RECORD_REMOVAL_V1,
    TENANT_SCOPE_CATALOG_V1,
    PrerequisiteBinding,
    install_prerequisite_bindings,
)
from sqlalchemy import create_engine, pool

from alembic import context

install_prerequisite_bindings(
    (
        PrerequisiteBinding(
            prerequisite=RECORD_REMOVAL_V1.name,
            provider_revision="0043_record_removal",
            provider_owner="kernel",
        ),
        PrerequisiteBinding(
            prerequisite=TENANT_SCOPE_CATALOG_V1.name,
            provider_revision="0001_initial_tenant_schema",
            provider_owner="kernel",
        ),
        PrerequisiteBinding(
            prerequisite=MODULE_DATABASE_ROLES_V1.name,
            provider_revision="0001_initial_tenant_schema",
            provider_owner="kernel",
        ),
    )
)


def run_migrations_online() -> None:
    engine = create_engine(
        os.environ["MIGRATION_DATABASE_URL"], poolclass=pool.NullPool
    )
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()

"""Alembic environment for the package's own tests: the kernel lineage plus the
five owners' lineages, with the three kernel effects bound to kernel revisions."""

from __future__ import annotations

import os

from dotmac_kernel.planes import (
    ModulePlane,
    ModulePlaneSelection,
    install_module_plane_selections,
)
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    RECORD_REMOVAL_V1,
    TENANT_SCOPE_CATALOG_V1,
    PrerequisiteBinding,
    install_prerequisite_bindings,
)
from sqlalchemy import create_engine, pool

from alembic import context

config = context.config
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
        PrerequisiteBinding(
            prerequisite=IDEMPOTENCY_LEDGER_V1.name,
            provider_revision="0018_idempotency_one_owner",
            provider_owner="kernel",
        ),
    )
)
install_module_plane_selections(
    tuple(
        ModulePlaneSelection(module=m, planes=(ModulePlane.TENANT,))
        for m in (
            "ticketing",
            "response_obligations",
            "operational_escalations",
            "surveys",
            "workforce",
        )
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

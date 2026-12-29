"""Alembic environment for the module's own tests: the kernel lineage plus the
reporting lineage, with the three effects the core needs bound to kernel
revisions. No assembly is involved."""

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
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
    PrerequisiteBinding,
    install_prerequisite_bindings,
)
from sqlalchemy import create_engine, pool

from alembic import context

config = context.config
install_prerequisite_bindings(
    (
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
        PrerequisiteBinding(
            prerequisite=TENANT_SETTINGS_V1.name,
            provider_revision="0021_setting_scope_alignment",
            provider_owner="kernel",
        ),
        PrerequisiteBinding(
            prerequisite=TENANT_AUDIT_LOG_V1.name,
            provider_revision="0029_audit_history_shape",
            provider_owner="kernel",
        ),
    )
)
install_module_plane_selections(
    config.attributes.get(
        "module_plane_selections",
        (
            ModulePlaneSelection(module="reporting", planes=(ModulePlane.TENANT,)),
            ModulePlaneSelection(module="files", planes=(ModulePlane.TENANT,)),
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

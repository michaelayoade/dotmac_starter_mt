"""Alembic environment — the reference ASSEMBLY's migration environment.

Connects as app_admin (RLS bypass) — set MIGRATION_DATABASE_URL or DATABASE_URL.

Composes two lineages (kernel-boundary Task 1c): the KERNEL base migrations
(shipped as `dotmac_kernel` package data) and this assembly's own migrations
(`alembic/versions`, currently the `a001` custom-fields adoption). The two
directories are listed in `alembic.ini`'s `version_locations`; `target_metadata`
below is composed from the kernel `Base` (all kernel models) PLUS the assembly's
feature models, so autogenerate sees the whole schema.

``app.assembly`` is composed unless the ini file names another one
(``dotmac_assembly``), as ``app/example/alembic.ini`` does. Its module planes
and its prerequisite bindings are the ones installed.
"""

from __future__ import annotations

import importlib
import logging
import os
from pathlib import Path

from dotmac_kernel.logging import setup_logging

# First, and instead of `alembic.ini`'s handlers: a migration failure can carry
# a database address or a row's values.
setup_logging()

from dotmac_kernel import (  # noqa: E402
    audit,  # noqa: F401  (register AuditEvent for autogenerate)
    entitlements,  # noqa: F401  (register TenantEntitlementGrant)
    idempotency_models,  # noqa: F401  (register Idempotency/PlatformIdempotencyRecord)
    models_platform,  # noqa: F401  (register PlatformAdmin/PlatformSession)
    module_facts,
    places,  # noqa: F401  (register Place)
    regions,  # noqa: F401  (register Region)
    removal,
    settings_models,  # noqa: F401  (register DomainSetting)
)
from dotmac_kernel.app_keys import other_application  # noqa: E402
from dotmac_kernel.exceptions import StartRefused  # noqa: E402
from dotmac_kernel.messaging import (  # noqa: E402
    models as messaging_models,  # noqa: F401  (register OutboxEvent/PlatformOutboxEvent)
)
from dotmac_kernel.messaging.handlers import (  # noqa: E402
    EVENT_HANDLERS_PROVIDER_KEY,
)
from dotmac_kernel.migrations.configuration import (  # noqa: E402
    select_migration_database_url,
    set_alembic_database_url,
)
from dotmac_kernel.migrations.draft import draft_review  # noqa: E402
from dotmac_kernel.migrations.environment import (  # noqa: E402
    changes_database,
    run_online_migrations,
)
from dotmac_kernel.migrations.revisions import report_revisions  # noqa: E402
from dotmac_kernel.migrations.verify import (  # noqa: E402
    require_runtime_prerequisites_at_heads,
)
from dotmac_kernel.models import (  # registers Tenant/Party/Role/PartyRole/AuthSession/UserCredential  # noqa: E402
    Base,
)
from dotmac_kernel.modules import ModuleRegistry  # noqa: E402
from dotmac_kernel.permission_provisioning import catalogue_of_assembly  # noqa: E402
from dotmac_kernel.planes import install_module_plane_selections  # noqa: E402
from dotmac_kernel.prerequisites import (  # noqa: E402
    install_prerequisite_bindings,
    refuse_no_bindings,
    refuse_unbound_partners,
)
from dotmac_kernel.source_applications import (  # noqa: E402
    declare_application,
    host_application_or_none,
)
from sqlalchemy import engine_from_config, pool, text  # noqa: E402

from alembic import context  # noqa: E402
from app.frame.application import applications  # noqa: E402

_LOG = logging.getLogger("alembic.env")

config = context.config
#: Which assembly is composed; its `alembic.ini` says so.
_COMPOSED = config.get_main_option("dotmac_assembly") or "app.assembly"
assembly = importlib.import_module(_COMPOSED).assembly
#: Whether it is an application with a list, whose name its keys record. The
#: reference applications and the tests' small ones take keys of any name.
_OWN = _COMPOSED.removesuffix(".assembly") in applications()
# The line a step leaves in the history names this application, by the web
# start's rule; a program that runs the upgrade itself has said it already.
if host_application_or_none() is None:
    declare_application(assembly.name)
set_alembic_database_url(
    config,
    database_url=select_migration_database_url(
        migration_database_url=os.getenv("MIGRATION_DATABASE_URL"),
        fallback_database_url=os.getenv("DATABASE_URL"),
    ),
)

# Installed BEFORE the revision map is built: a composed module lineage resolves
# its `depends_on` from these bindings at script-load time, so an assembly that
# composes a module without answering what it requires fails loudly here rather
# than ordering wrongly. The reference application's are written in
# `app/migration_bindings.py`.
install_prerequisite_bindings(assembly.prerequisite_bindings)
install_module_plane_selections(
    config.attributes.get("module_plane_selections", assembly.module_planes)
)
# The check above is per step; these two see what no step can.
refuse_no_bindings(assembly.modules)
context.script.get_heads()  # loads the steps, so that each has asked
refuse_unbound_partners(assembly.modules)

# The reference applications' own table, a step of `alembic/versions`: an
# application that doesn't take those steps doesn't have it.
if any(step.revision == "a001_adopt_cfd" for step in context.script.walk_revisions()):
    importlib.import_module("app.features.custom_fields.models")

target_metadata = Base.metadata

# What 0067 copies into `role_rights`: the rights this app composes.
config.attributes.setdefault("dotmac_permissions", catalogue_of_assembly(assembly))

#: ``alembic revision --autogenerate -x doctype=<kind>``: draft that kind.
_DOCTYPE = context.get_x_argument(as_dictionary=True).get("doctype")
_RECORDED = Path(__file__).resolve().parents[1] / "app/recorded_differences.tsv"


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        on_version_apply=report_revisions(),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section) or {}
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    listed = ModuleRegistry(assembly.modules).codes()
    # Only an upgrade or a downgrade touches the guards and counting functions.
    changes = changes_database(context)
    with connectable.connect() as connection, connection.begin():
        # First of all, and for `current` too, which a deploy asks before it
        # changes anything: another application's database.
        if _OWN and (said := other_application(connection, assembly.name)):
            raise StartRefused(said)  # the log writes this one's words
        # Refused before any change: a module the list lost is taken off with
        # the version that still has it.
        if (
            changes
            and connection.execute(
                text("SELECT pg_catalog.to_regclass('public.module_states')")
            ).scalar()
        ) and (said := removal.server_refusal(connection, listed)):
            raise removal.RemovalRefused(said)
    with connectable.connect() as connection:

        def verify_runtime_prerequisites() -> None:
            # A stateless module has no migration to verify what it CALLS, so
            # prove each enabled module's `runtime_requires` against the live
            # database here: a deploy refuses a database that lacks them.
            # Only once the database is at every head: a partial upgrade (to a
            # named predecessor, a scratch database) legitimately lacks storage a
            # later revision creates.
            complete = require_runtime_prerequisites_at_heads(
                connection,
                ModuleRegistry(assembly.modules).enabled_order(
                    set(assembly.disabled_modules)
                ),
                current_heads=context.get_context().get_current_heads(),
                script_heads=context.get_head_revisions(),
            )
            if changes and not complete:
                _LOG.warning(
                    "not at every head: no module guard stands and no module "
                    "can be taken off until a full upgrade"
                )
            if complete and changes:
                # What the database must know of each listed module, should
                # the application's list lose it later.
                own = assembly.providers.get(EVENT_HANDLERS_PROVIDER_KEY)
                module_facts.write(
                    connection,
                    ModuleRegistry(assembly.modules).startup_order(),
                    () if own is None else own.event_types,
                )

        run_online_migrations(
            context,
            connection,
            target_metadata=target_metadata,
            on_version_apply=(report_revisions(),),
            before=(lambda: module_facts.clear(connection)) if changes else None,
            after=verify_runtime_prerequisites,
            process_revision_directives=draft_review(
                target_metadata,
                _DOCTYPE,
                _RECORDED.read_text(encoding="utf-8").splitlines()
                if _RECORDED.exists()
                else (),
            ),
            compare_server_default=_DOCTYPE is not None,
        )


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

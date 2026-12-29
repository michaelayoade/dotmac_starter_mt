"""Ticketing's `ModuleManifest` — the second stateful module.

Four fields make it stateful, and they must match this module's row in
`dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER` (`TICKETING_MIGRATION_OWNER`)
exactly, or `NamespaceRegistry.from_manifests` refuses the composition at boot:

- `short_code="tkt"` → the derived, read-only schema `mod_tkt`
- `migration_prefix="tk"` → revision ids `tk_0001_…`
- `migration_branch="ticketing"` → how an `alembic_version` row is attributed
- `tables=(...)` + `platform_tables=(...)` → the composed gate rejects a
  migration creating anything outside these declarations, in both directions

## Two planes (ADR-0023)

This module is dual-plane: the same lifecycle serves a product data plane and a
control plane, so it declares its tables in two sets held to opposite isolation
contracts. `tables` is tenant-scoped (`tenant_id NOT NULL`, FORCEd RLS);
`platform_tables` is control-plane (no tenant column, no RLS, schema `USAGE` +
row DML for `platform_api`, REVOKEd from `app_user`). The classification is
declared here rather than inferred from the absence of a `tenant_id`, because a
tenant table that merely FORGOT its column would otherwise reclassify itself as
platform and lose its isolation silently.

**`tables` lists only this module's own tables.** Product link tables generated
by `dotmac_ticketing.linking`'s per-plane helpers are NOT declared here and must
not be: they live in the product's schema and lineage, and a module claiming
ownership of a table it does not create would make the live-catalog gate wrong
in the direction that matters.

## Why `core=False`

A product may genuinely not want tickets, so "is this tenant entitled to it" is
a real question. No `ticketing.use` capability is declared yet: it would gate
nothing the `ticketing.*` permissions do not already gate.

## No audit or outbox requirement

The core writes no audit table and no outbox row of its own: the application's
recorder port does, in the caller's save. So the core asks the database for
roles, the tenant catalogue and the at-most-once ledger, and nothing else.

## Screens and API

None here. This manifest is the module without screens: it needs kernel 0.1.0a113.
An application with staff pages composes `dotmac_ticketing.screens.manifest.module`
INSTEAD: the same module with its lists, record, pages and wording; it needs a
newer kernel and UI.
The application supplies `dotmac_ticketing.ports` (people, recorder, guard,
timers, numbers) before it calls a command.
"""

from __future__ import annotations

from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    RECORD_REMOVAL_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.wording import audit_words

from dotmac_ticketing import rule_effect  # noqa: F401 - offered to rules
from dotmac_ticketing.found import FIND_RIGHT
from dotmac_ticketing.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_ticketing.vocabulary import CORE_REASONS, register_reasons

# The reasons this module owns are declared at import, as the registry requires.
register_reasons(CORE_REASONS)

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "ticketing.ticket.create": "Ticket created",
        "ticketing.ticket.update": "Ticket changed",
        "ticketing.ticket.transition": "Status changed",
        "ticketing.ticket.assign": "Ticket assigned",
        "ticketing.ticket.merge": "Ticket merged",
        "ticketing.comment.add": "Comment added",
        "ticketing.confirmation.ask": "Confirmation requested",
        "ticketing.confirmation.settle": "Confirmation settled",
        "ticketing.comment.edit": "Comment changed",
        "ticketing.comment.delete": "Comment deleted",
        "ticketing.comment.attach": "File attached",
        "ticketing.comment.mentions": "Mentions changed",
    }
)

#: Everything here exists in kernel 0.1.0a113.
module = ModuleManifest(
    links=(
        # a leaver's running tickets, for "To hand over"
        LinkRef(
            "dotmac_ticketing.people_care_link:module",
            ("people", "ticketing"),
        ),
        LinkRef(
            "dotmac_ticketing.campaign_dates_link:module",
            ("ticketing", "party"),
        ),
    ),
    code="ticketing",
    version="0.1.0a5",
    core=False,
    # ── D1 database identity ────────────────────────────────────────────────
    short_code="tkt",
    migration_prefix="tk",
    migration_branch="ticketing",
    tables=TENANT_TABLES,
    platform_tables=PLATFORM_TABLES,
    api_routers=[],
    web_surfaces=(),
    permissions=[
        PermissionSpec(
            code=FIND_RIGHT,
            description="Let another application find tickets (on a key).",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="ticketing.read",
            description="Read tickets, their replies, notes and history.",
            default_roles=("agent", "supervisor", "admin"),
        ),
        PermissionSpec(
            code="ticketing.read_internal",
            description="Read the internal notes of tickets as data.",
            default_roles=("agent", "supervisor", "admin"),
        ),
        PermissionSpec(
            code="ticketing.work",
            description="Open tickets, reply, add notes, change status, take tickets.",
            default_roles=("agent", "supervisor", "admin"),
        ),
        PermissionSpec(
            code="ticketing.administer",
            description="Assign tickets to others and cancel tickets.",
            default_roles=("supervisor", "admin"),
        ),
        # held by no role until an administrator gives it
        PermissionSpec(
            code="ticketing.staff_figures",
            description="See other people's answering and solving figures.",
            default_roles=("ticketing.staff_figures",),
            sensitive=True,
        ),
        PermissionSpec(
            code="ticketing.regulator",
            description="Fill what a regulator's return asks of a ticket.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="ticketing.export",
            description="Export the ticket list.",
            default_roles=("supervisor", "admin"),
        ),
    ],
    words=_AUDIT_WORDS,
    audit_actions=[
        "ticketing.ticket.create",
        "ticketing.ticket.update",
        "ticketing.ticket.transition",
        "ticketing.ticket.assign",
        "ticketing.ticket.merge",
        "ticketing.comment.add",
        "ticketing.confirmation.ask",
        "ticketing.confirmation.settle",
        "ticketing.comment.edit",
        "ticketing.comment.delete",
        "ticketing.comment.attach",
        "ticketing.comment.mentions",
    ],
    # Ids and codes only, never text. See `dotmac_ticketing.actions`.
    outbox_event_types=[
        "ticketing.ticket.created",
        "ticketing.ticket.changed",
        "ticketing.ticket.status_changed",
        "ticketing.ticket.assigned",
        "ticketing.ticket.merged",
        "ticketing.comment.added",
        "ticketing.ticket.confirmation_asked",
        "ticketing.ticket.confirmation_settled",
        "ticketing.ticket.mentioned",
    ],
    # Split by PLANE: roles to create anything, a tenant catalogue only for the
    # tenant plane. Never the kernel's identity/RBAC/audit estate either way;
    # the assembly binds these effects to the revisions that supply them
    # (ADR-0006 D1 amendment).
    requires=(MODULE_DATABASE_ROLES_V1.name,),
    tenant_requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        RECORD_REMOVAL_V1.name,
        TENANT_SETTINGS_V1.name,  # read by the screens
    ),
    # ADR-0028. The assembly SELECTS the planes; see the dossier.
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
    plane_notices=(
        (
            ModulePlane.PLATFORM,
            "platform tickets have no recycle bin: they cannot be deleted or restored",
        ),
    ),
)

__all__ = ["module"]

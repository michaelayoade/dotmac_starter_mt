"""`dotmac_kernel.__version__` must equal the distribution version.

The kernel carries its version in TWO places that nothing kept in sync:
`packages/dotmac-kernel/pyproject.toml`'s `[tool.poetry] version` (what the
wheel is published as) and the `__version__` literal in
`dotmac_kernel/__init__.py` (what a consumer reads at runtime).

Caught during the 0.1.0a9 release prep: the pyproject bump landed, the literal
did not, and the floor-proof probe cheerfully printed ``kernel 0.1.0a8`` while
exercising a wheel built as ``0.1.0a9``. Every gate still passed, because no
test compared them.

That drift is worse than cosmetic. `__version__` is the value a consumer logs,
reports in a support bundle, or branches on when working around a known kernel
defect — so a stale literal makes a deployment lie about which kernel it is
running, and the lie survives exactly as long as nobody diffs two files by
hand.

Deliberately compares against the pyproject SOURCE rather than
`importlib.metadata.version`: in an editable install the installed metadata can
itself be stale, so asserting against it would let both values be wrong
together — which is the failure this test exists to catch.
"""

from __future__ import annotations

import ast
import importlib.util
import itertools
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import dotmac_kernel
import pytest

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
_KERNEL = PACKAGES / "dotmac-kernel"
_PYPROJECT = _KERNEL / "pyproject.toml"


def _declared_version() -> str:
    data = tomllib.loads(_PYPROJECT.read_text())
    return data["tool"]["poetry"]["version"]


def test_runtime_version_matches_the_distribution_version() -> None:
    declared = _declared_version()
    assert dotmac_kernel.__version__ == declared, (
        f"dotmac_kernel.__version__ is {dotmac_kernel.__version__!r} but "
        f"pyproject declares {declared!r} — bump BOTH: "
        "packages/dotmac-kernel/pyproject.toml and "
        "packages/dotmac-kernel/src/dotmac_kernel/__init__.py"
    )


def test_the_version_is_a_pep440_release_prerelease_or_development_marker() -> None:
    """A malformed version fails the publish late, after the build job has
    already run; catching the shape here keeps that failure local.

    An optional PEP 440 LOCAL segment (`+dev`) is accepted, and is not a
    loosening. After a release, main declares the released version plus a local
    segment, because main has diverged from the bytes that version names and a
    bare number would be a claim the tree cannot support -- the shape that let
    `dotmac-ui` 0.1.0a7 reach the registry without `map_frame`. No index accepts
    a local version, so the marker allocates nothing and cannot be published;
    `release-kernel.yml` compares its dispatched version against
    `poetry version --short`, so a release still requires the marker to be
    replaced by a real allocated number.
    """
    assert re.fullmatch(
        r"\d+\.\d+\.\d+(?:a|b|rc)?\d*(?:\+[a-zA-Z0-9]+(?:\.[a-zA-Z0-9]+)*)?",
        dotmac_kernel.__version__,
    ), f"not a PEP 440 version: {dotmac_kernel.__version__!r}"


# ── A module's floor is the kernel release that allocated its schema ─────────

# Each installable module's `dotmac-kernel` floor, and the CHANGELOG heading that
# must document why that release exists. A module cannot be registered by a
# kernel predating its `MIGRATION_OWNER_LEDGER` row — `NamespaceRegistry
# .from_manifests` raises `UnallocatedNamespaceError` — so the floor is not a
# preference and drifting it produces a runtime boot failure, not a warning.
#
# The exact numbers matter beyond correctness: a42 and a43 belong to the
# upstream train (Audit R1, Application Directory / Workspace). Two branches
# minting one kernel version collide in the changelog and leave a consumer
# unable to say which a42 it pinned, so the vendor modules renumbered to a44/a45
# rather than the foundations renumbering around them.
#
# Durable timers was allocated in a72. Immutable a73 belongs to the
# caller-session transaction release, a74-a77 to the vendor cohort, a78-a81 to
# the marketing cohort, and referrals and reseller management are ALLOCATED in
# a84 — never published, so they sit in UNPUBLISHED_ALLOCATION_FLOORS rather
# than here — and the consolidated ERP/Backoffice/general allocation follows
# in a85. Files, People and Tax moved to CAPABILITY_RAISED_FLOORS when their
# exact-replay writes adopted a98's public engine-free transaction surface;
# their allocations remain recorded there.
LEDGER_ALLOCATION_RELEASES: dict[str, str] = {
    # The commerce cohort: kernel a89 added BILLING/COLLECTIONS/ORDERS/
    # SUBSCRIPTIONS to MIGRATION_OWNER_LEDGER. Collections consumes nothing
    # newer; Billing and Subscriptions consume later capabilities recorded in
    # CAPABILITY_RAISED_FLOORS.
    "dotmac-collections": "0.1.0a89",
    "dotmac-forms": "0.1.0a88",
    "dotmac-support-access": "0.1.0a88",
    "dotmac-ai-operations": "0.1.0a88",
    "dotmac-compliance-reporting": "0.1.0a88",
    "dotmac-remote-access": "0.1.0a115",
    "dotmac-analytics": "0.1.0a85",
    "dotmac-documents": "0.1.0a85",
    "dotmac-document-rendering": "0.1.0a113",
    "dotmac-party": "0.1.0a85",
    "dotmac-payroll": "0.1.0a85",
    "dotmac-projects": "0.1.0a85",
    "dotmac-work-orders": "0.1.0a85",
    "dotmac-workflow-runtime": "0.1.0a88",
    # The ISP essential-domain cohort (ADR-0058) and the four customer-journey
    # owners land their ledger rows together in a91. The cohort was authored
    # against an isolated a85 that only ever existed on its own branch: every
    # PUBLISHED a85..a90 artifact carries none of these fourteen rows, so a85
    # was never an installable floor for them and is not recorded as one here.
    # a91 is both the allocation and the first kernel that can register any of
    # them, which is the ordinary rule rather than an exception — none of the
    # fourteen consumes a kernel capability newer than its own allocation.
    "dotmac-qualification": "0.1.0a91",
    "dotmac-services": "0.1.0a91",
    "dotmac-usage": "0.1.0a91",
    "dotmac-usage-rating": "0.1.0a91",
    "dotmac-service-access-policy": "0.1.0a91",
    "dotmac-workforce": "0.1.0a91",
    "dotmac-fx-policy": "0.1.0a91",
    "dotmac-service-orders": "0.1.0a91",
    "dotmac-payments": "0.1.0a91",
    "dotmac-service-changes": "0.1.0a91",
    # ADR-0026 allocated `mod_approvals` in a59; the corrected explicit
    # plane-selection contract lands in a61, so its row lives in
    # CAPABILITY_RAISED_FLOORS below rather than here.
    # Durable timers' ledger row (a72) is its allocation; its floor was raised
    # by the job runner's `dotmac_kernel.jobs` and so lives in
    # CAPABILITY_RAISED_FLOORS below.
    # Sites is the marketing cohort tip: a81 both allocates its lineage and is
    # the first installable kernel carrying all four marketing allocations.
    "dotmac-sites": "0.1.0a81",
    # The network cohort is NOT here: a82 minted all eleven allocations but was
    # never published, so their floor is a83 and their rows live in
    # UNPUBLISHED_ALLOCATION_FLOORS below.
    # Positioning is the ordinary case once more: a83 allocates `pos`/`po` and
    # every capability it consumes — `requires` (a56), the two prerequisite
    # names — predates that allocation, so the ledger row alone sets the floor.
    "dotmac-positioning": "0.1.0a83",
    # Money flows owns mod_mflows / mf, reserved in kernel source by #1055 and
    # first PUBLISHED in a110 (a109 carries no reservation), which also ships
    # the 0032 dispatch migration and the 0033/0034 append-only receipts it
    # composes over. Every other kernel surface it imports (money, cache,
    # messaging, idempotency, migrations.verify, prerequisites) predates a110.
    "dotmac-money-flows": "0.1.0a110",
}

# The exceptions: a module whose floor is set by a kernel CAPABILITY it consumes
# rather than by its own ledger row, because that capability landed later. The
# floor is always the HIGHER of the two — a kernel that cannot import the
# manifest never reaches the allocation check.
#
# Kept as a separate, reasoned map rather than by quietly omitting the module
# from the one above: an unlisted module is an untested floor, and "this one is
# special" has to say why.
CAPABILITY_RAISED_FLOORS = {
    # Their definitions and pages (`doctype_resource`) are in no published kernel
    # before a115; the second value stays the allocation.
    "dotmac-banking": ("0.1.0a115", "0.1.0a85"),
    "dotmac-inbox": ("0.1.0a115", "0.1.0a85"),
    "dotmac-procurement": ("0.1.0a115", "0.1.0a85"),
    "dotmac-fiber-plant": ("0.1.0a115", "0.1.0a82"),
    "dotmac-network-topology": ("0.1.0a115", "0.1.0a82"),
    "dotmac-pon-access": ("0.1.0a115", "0.1.0a82"),
    # Definitions, pages and record actions that no published kernel has; a111
    # allocated the schema.
    "dotmac-performance": ("0.1.0a115", "0.1.0a111"),
    # Payslip pages and definitions.
    "dotmac-payroll": ("0.1.0a115", "0.1.0a85"),
    # Allocated in a82; 0.3.0a1 runs its reservation commands on the command
    # road (`dotmac_kernel.commands`), in kernel 0.1.0a115.
    "dotmac-inventory": ("0.1.0a115", "0.1.0a82"),
    # These declare their audit columns with `dotmac_kernel.audit_columns`, in
    # the next kernel (a113); the second value stays the allocation.
    "dotmac-web-analytics": ("0.1.0a113", "0.1.0a86"),
    # Its manifest requires `tenant_settings.v1` (a113); reporting was
    # allocated in a111.
    # Its data sources state what each filter reads (`SourceFilter.reads`,
    # a115).
    "dotmac-reporting": ("0.1.0a115", "0.1.0a111"),
    # The recycle bin imports `dotmac_kernel.recycle_bin`, in the next kernel
    # (a113); the namespace was allocated in a85.
    "dotmac-records": ("0.1.0a113", "0.1.0a85"),
    # Its writes use a98's engine-free public savepoint API
    # (dotmac_kernel.transactions); the namespace was allocated in a85.
    # Audit column declarations raise it to a113.
    "dotmac-surveys": ("0.1.0a115", "0.1.0a85"),
    # Its sweep uses a98's engine-free public savepoint API
    # (dotmac_kernel.transactions); the namespace was allocated in a95. Events
    # go through the application's port, so nothing newer is consumed.
    "dotmac-response-obligations": ("0.1.0a98", "0.1.0a95"),
    # Its sweeps use a98's engine-free public savepoint API
    # (dotmac_kernel.transactions); the namespace was allocated in a91. Shown on
    # the a95 tag: the module does not import there (no `transactions`), and its
    # whole suite passes on the a98 tag.
    "dotmac-operational-escalations": ("0.1.0a98", "0.1.0a91"),
    # Composed-safe creators use a98's engine-free public savepoint API
    # (dotmac_kernel.transactions); the namespace was allocated in a85.
    # a4's posting-rule and timing commands read settings with a105's
    # `resolve_strict`, and its posting intake declares `ModuleManifest.jobs`
    # with `dotmac_kernel.jobs.JobSpec`, first published in a111; that
    # consumed capability outranks both. a85 stays the namespace allocation
    # coordinate.
    # Audit column declarations raise it to a113.
    "dotmac-accounting": ("0.1.0a113", "0.1.0a85"),
    # Historical admission consumes semantic_encoding's cv1 digest/frames and
    # canonical instants, first available in published a103. The namespace was
    # allocated in a85, which cannot supply those later public APIs.
    "dotmac-payables": ("0.1.0a103", "0.1.0a85"),
    # create_account and link_party_reference use a98's engine-free public
    # savepoint API (dotmac_kernel.transactions); the namespace was allocated
    # in a91. The strict-bound ERP runtime refuses dotmac_kernel.db.
    # `tenant_settings.v1` (a113), for the date settings the screens read,
    # raises it again.
    "dotmac-customers": ("0.1.0a113", "0.1.0a91"),
    # The claim liability's historical admission fingerprints its evidence with
    # Its approvals dependency needs a106; the cv1 digest/frames it also uses
    # were first published in a103. The namespace was allocated in a85.
    "dotmac-expenses": ("0.1.0a106", "0.1.0a85"),
    # Grant-bound Health writers consume the engine-free a98 savepoint API.
    "dotmac-platform-health": ("0.1.0a98", "0.1.0a88"),
    # Opening-window refusal recovery observes Kernel's exact-root rollback
    # latch. transactions.py existed in a98, but published a98-a104 export
    # only conflict_savepoint; the latch requires a105. a89 allocated Billing.
    "dotmac-billing": ("0.1.0a105", "0.1.0a89"),
    # Delivery resend owns no lineage and has no namespace allocation; it
    # registers a stateless ModuleManifest (supported since a88, the
    # config-layers coordinate) and consumes ConflictSavepointPhase,
    # claim_conflict_savepoint_commit, conflict_savepoint_requires_rollback
    # and current_conflict_savepoint, first published together in a105.
    "dotmac-delivery-resend": ("0.1.0a105", "0.1.0a88"),
    # Settings admin owns no lineage and no namespace allocation; it registers a
    # stateless contract-2 ModuleManifest (supported since a88, the config-layers
    # coordinate) and consumes the settings history writer, `stored_at` and
    # contract-2 web surfaces, matching its declared dependency floor of a110.
    # Its settings pages, wording and audit columns are a113.
    "dotmac-settings-admin": ("0.1.0a113", "0.1.0a88"),
    # Files has been raised three times and the table records only the highest:
    # mod_files was ALLOCATED in a54, a56 made fi_0001's prerequisite
    # declarations installable, a61 carried ADR-0028's `supported_plane_sets`
    # and `selected_module_planes`, and repairing its recorded engine-free debt
    # now makes it import `dotmac_kernel.transactions.conflict_savepoint`,
    # first published in a98. a54 stays as the allocation coordinate because
    # that is what this tuple's second element means -- the namespace release,
    # not the previous floor. Shipping a3's successor at a61 would declare a
    # floor the wheel cannot satisfy: a consumer resolving kernel a61-a97
    # passes the constraint and then fails at the import.
    # a98 held until a113: the manifest now imports `TENANT_SETTINGS_V1`.
    # Its data sources state what each filter reads (`SourceFilter.reads`,
    # a115).
    "dotmac-files": ("0.1.0a115", "0.1.0a54"),
    # a71 allocated mod_people and remained a1's effective floor. a2 imports
    # `dotmac_kernel.transactions.conflict_savepoint`, the public engine-free
    # transaction surface first published in a98. An earlier kernel has the
    # allocation but not that supported seam, so the consumed capability now
    # outranks the allocation while a71 remains the provenance coordinate.
    "dotmac-people": ("0.1.0a115", "0.1.0a71"),
    # Tax's a4 exact-replay ensures import the same public engine-free
    # transaction surface. Its namespace was allocated in a85, but tagged
    # kernel releases before a98 do not contain `dotmac_kernel.transactions`,
    # so allocation cannot remain the installable floor.
    "dotmac-tax": ("0.1.0a98", "0.1.0a85"),
    # The 0.2.0a1 extraction re-cut raises flush-only conflicts through
    # `dotmac_kernel.transactions.conflict_savepoint` (not the eager
    # `dotmac_kernel.db` module, whose backlog entry this change retires). The
    # transaction surface is first published in a98; a82 stays as the network
    # cohort's namespace allocation coordinate.
    "dotmac-ipam": ("0.1.0a98", "0.1.0a82"),
    # Allocated with the rest of the commerce cohort in a89, but guarded writes
    # consume the manifest-owned `charge_models` and `obligation_sources`
    # declarations that land in a94. The highest consumed capability wins, so
    # a94 is the honest floor even though the namespace is three releases older.
    "dotmac-subscriptions": ("0.1.0a94", "0.1.0a89"),
    # a87 minted the mod_fulfillment lineage. The saga also consumes the typed
    # provisioning participant, scoped request, asynchronous outcome envelope
    # and participant-decided compensation contract, all of which arrive in a89
    # -- a kernel below that cannot satisfy the participant port the module is
    # written against.
    # The words for its audit actions raise it to a113.
    "dotmac-fulfillment": ("0.1.0a113", "0.1.0a87"),
    # Immutable tag inspection is the evidence here: a71's changelog described
    # the campaign allocation early, but CAMPAIGNS_MIGRATION_OWNER first exists
    # in published tag a72. a73 is the operative floor because Sub-first
    # adoption invokes consent, idempotency and delivery with Sub's assembly-
    # owned Session; before a73 those services imported dotmac_kernel.db and
    # constructed a second engine/session runtime.
    "dotmac-campaigns": ("0.1.0a73", "0.1.0a72"),
    # ADR-0006 D1 amendment: every lineage below declares `ModuleManifest
    # .requires` and its root calls `resolve_depends_on` /
    # `require_prerequisites`. All three arrived in a56, so a kernel below that
    # cannot import the manifest, let alone run the migration — which is why
    # these moved out of LEDGER_ALLOCATION_RELEASES rather than keeping their
    # allocation floors.
    "dotmac-application-directory": ("0.1.0a56", "0.1.0a46"),
    # Audit column declarations raise it to a113.
    "dotmac-imports": ("0.1.0a113", "0.1.0a55"),
    # a56 raised this one first (the prerequisite contract). a97 raises it
    # again: 0.2.0a4 declares a `WebSurfaceContribution` at module contract
    # generation 2, and a kernel below a97 has neither the type nor generation 2
    # in `SUPPORTED_MODULE_CONTRACT_VERSIONS`, so it refuses the manifest at
    # import. Per this table's rule the floor is the highest capability the
    # module actually consumes, while a13 stays as the allocation evidence.
    # The tenant-audit prerequisite raises the highest consumed capability
    # again to published a106; a13 still records the namespace allocation.
    # `TENANT_SETTINGS_V1` (manifest and ts_0005) raises it again, to a113.
    "dotmac-template-studio": ("0.1.0a113", "0.1.0a13"),
    # Stateless and ships no ledger row, so the second value is only the first
    # tag that ships the `transactions` surface it consumes (a98). Sign-in
    # declares `tenant_settings.v1` (a113), the floor; access administration
    # imports `dotmac_kernel.identity_admin` (a111). See
    # LATER_SURFACES_RAISING_THE_FLOOR.
    # a115: the declared dashboard, report and step-by-step pages.
    "dotmac-staff-workspace": ("0.1.0a115", "0.1.0a98"),
    # ADR-0023 dual-plane (`platform_tables`, a53) raised this one first; the
    # prerequisite contract raises it again. The floor is always the highest
    # capability the module actually consumes, not the first one that moved it.
    # ADR-0028: both modules declare `supported_plane_sets`, added in a61, and
    # their lineages consume `selected_module_planes`. An earlier kernel raises
    # TypeError at manifest import, before the allocation check is ever reached,
    # so the capability outranks each module's own allocation.
    #
    # Ticketing passed through a56 (`requires`) and a60 (`tenant_requires`) on
    # the way here. The floor is always the highest capability the module
    # actually consumes, not the first one that moved it.
    # Release Catalog's typed module/product database-catalogue attestation
    # writers import the snapshot parsers first published in Kernel a100.
    # The older a56 platform_tables floor remains historically true, but it
    # is no longer sufficient for this distribution's runtime API imports.
    # supported_plane_sets remains omitted because the module is atomic. The
    # manifest's own new `database_catalog=` (`ModuleDatabaseCatalogContributionV1`)
    # import is the SAME a100 module the attestation writers already required,
    # so a100 still suffices — no further move.
    "dotmac-release-catalog": ("0.1.0a100", "0.1.0a44"),
    # The module's own suite fails on a91 and a95 (no
    # `dotmac_kernel.transactions`, used for the conflict savepoint) and passes
    # on a98. The screens are a separate package.
    # Audit column declarations raise it to a113.
    "dotmac-ticketing": ("0.1.0a113", "0.1.0a39"),
    # The job runner and the manifest's `jobs=` import `dotmac_kernel.jobs`
    # (JobSpec, resolve_job_handler), first published in a111; a110 has no such
    # module and refuses the manifest at import. a72 allocated mod_timers.
    # Its data sources state what each filter reads (`SourceFilter.reads`,
    # a115).
    "dotmac-durable-timers": ("0.1.0a115", "0.1.0a72"),
    # a61 (`supported_plane_sets`) held until a67 published `outbox_relay.v1`,
    # which this module's `ap_0002` verifies and its manifest declares. The
    # floor is always the HIGHEST capability actually consumed.
    # a67 held until a100: this module's own manifest now declares
    # `database_catalog=` (`ModuleDatabaseCatalogContributionV1`), importing
    # `dotmac_kernel.product_database_catalog`, first published in a100.
    # a100 held until a106: the manifest now imports `TENANT_AUDIT_LOG_V1`, the
    # tenant prerequisite for the audit trail that `ap_0005` onwards writes,
    # first published in a106.
    # a106 held until a113: the manifest now imports `TENANT_SETTINGS_V1`.
    "dotmac-approvals": ("0.1.0a113", "0.1.0a59"),
    # Numbering's own ledger row is a65, and for one release that WAS its floor
    # — every other capability it consumes (`platform_tables` a53,
    # `requires`/`tenant_requires` a56/a60, `supported_plane_sets` a61) predates
    # the allocation. a66 published `idempotency_ledger.v1`, the name for the
    # at-most-once tables `allocate` writes at request time. A kernel below a66
    # HAS those tables — `0018` created them — but does not know the name, so
    # `ModuleManifest.__post_init__` -> `validate_prerequisites` raises
    # `UnknownPrerequisiteError` at manifest import, before the allocation check
    # is ever reached. The floor moved for a capability, so the row moved with
    # it. a4 additionally imports the engine-free transaction seam at package
    # import for strict create/enroll. a98 publishes that surface; a97 does not.
    # a115: its definitions read `dotmac_kernel.record_numbers`.
    "dotmac-numbering": ("0.1.0a115", "0.1.0a65"),
    # Integration held a58 — its own ledger row — through `0.1.0a1`, `0.1.0a2`
    # and `0.1.0a3`, all PUBLISHED. `0.1.0a4` declares `idempotency_ledger.v1`,
    # the a66 name for the at-most-once tables `run_effect_once` has been
    # writing at request time since a1, and verifies it in `ig_0007`. The
    # tables themselves are far older than the floor: kernel `0018` created
    # them (ADR-0014). What a65 and below lack is the NAME — `validate_
    # prerequisites` raises `UnknownPrerequisiteError` while constructing the
    # manifest, so the module cannot be imported at all, let alone reach the
    # a58 allocation check. a6 then declares `platform_audit_log.v1`, published
    # in a68, and verifies it in `ig_0008`. Capability outranks allocation, as
    # everywhere else in this map; the highest named effect sets the floor.
    #
    # Unlike numbering, whose a1 was never published, this floor raise is
    # visible to consumers: `dotmac_integrator` can pin any of three released
    # versions that run on a58..a65, and a4 will not. a6 additionally excludes
    # a66/a67 because neither knows the audit effect. That is the correct trade
    # — every one of those installs on a kernel whose ledger it silently
    # requires and cannot state.
    # Raised again by the PROVISION runtime (ADR-0074): submit settles a
    # durable plan under `dotmac_kernel.transactions.conflict_savepoint`,
    # the public engine-free transaction surface first published in a98.
    # a58 stays as the allocation coordinate; capability outranks it.
    # Audit column declarations raise it to a113.
    "dotmac-integration": ("0.1.0a113", "0.1.0a58"),
    # Entitlement allocation held a56 through `0.1.0a1`..`0.1.0a4`, all four
    # PUBLISHED, and that a56 was `platform_tables` (ADR-0023) rather than its
    # a45 ledger row. `0.1.0a5` declares `idempotency_ledger.v1`, the a66 name
    # for the at-most-once tables `stage_allocation` has been writing at
    # request time since a1, and verifies it in `ea_0002`. a6 also declares the
    # platform audit effect and verifies it in `ea_0003`; a68 is the first
    # kernel release that names that second effect. The tables are far
    # older than the floor — kernel `0018` created them (ADR-0014). What a65
    # and below lack is the NAME: `validate_prerequisites` raises
    # `UnknownPrerequisiteError` while the manifest is being constructed, so
    # the module cannot be imported at all, let alone reach the a45 allocation
    # check. Capability outranks allocation, as everywhere else in this map,
    # and the highest capability consumed is what the floor names — which is
    # why this row moved off a56 rather than staying beside release-catalog.
    # Same visible break as integration's, and accepted for the same reason:
    # four released versions install on a56..a65, a5 will not, and a6 also
    # excludes a66/a67. Every one
    # of those four runs against a kernel whose ledger it silently requires
    # and cannot state.
    # a68 held until a100: this module's own manifest now declares
    # `database_catalog=` (`ModuleDatabaseCatalogContributionV1`), importing
    # `dotmac_kernel.product_database_catalog`, first published in a100.
    # The words for its audit actions raise it to a113.
    "dotmac-entitlement-allocation": ("0.1.0a113", "0.1.0a45"),
    # Both moved OUT of UNPUBLISHED_ALLOCATION_FLOORS below: that map's rule is
    # "the allocation itself is the highest thing needed, rounded up to the
    # first PUBLISHED kernel" (a74/a75 were never published; a77 is the first
    # installable kernel carrying either). That rule no longer describes these
    # two — each module's manifest now declares `database_catalog=`
    # (`ModuleDatabaseCatalogContributionV1`), importing
    # `dotmac_kernel.product_database_catalog`, first published in a100, a real
    # CAPABILITY above the rounded-up a77 allocation floor.
    # The words for their audit actions raise both to a113.
    "dotmac-commercial-agreements": ("0.1.0a113", "0.1.0a74"),
    "dotmac-licensing": ("0.1.0a113", "0.1.0a75"),
    # These name their audit actions with `dotmac_kernel.wording.audit_words`, in
    # the next kernel (a113); the second value stays the allocation.
    "dotmac-brand-profiles": ("0.1.0a113", "0.1.0a77"),
    "dotmac-deployment-control": ("0.1.0a113", "0.1.0a76"),
    "dotmac-inbox-operations": ("0.1.0a113", "0.1.0a91"),
    "dotmac-learning": ("0.1.0a113", "0.1.0a106"),
}

# The third rule, and the one the other two maps cannot state: a module whose
# own allocation IS the highest thing it needs, in a kernel release that was
# never published.
#
# `dotmac-release-catalog`'s entry above already records the operative test —
# "earliest PUBLISHED", not "earliest" — but it applies it to a CAPABILITY
# (`platform_tables`, source a53, first installable a56). These three apply it
# to the allocation itself. Putting them in CAPABILITY_RAISED_FLOORS would
# assert a capability raised them and none did; putting them in
# LEDGER_ALLOCATION_RELEASES would assert `floor == allocation` and pin three
# versions no installer can resolve. So they get a map that says the true
# reason, which is this file's standing preference over a stretched one.
#
# The ADR-0057 cohort was built as four stacked pull requests, each bumping the
# kernel to carry its own ledger row: a74 (`cg`), a75 (`li`), a76 (`dc`), a77
# (`bp`). Only the tip was releasable — a kernel release publishes ONE version,
# and a74..a76 exist as changelog history rather than as artifacts, exactly as
# a53..a55 do. a77 is therefore the first installable kernel carrying any of
# these four allocations, which makes it the floor of all four rather than of
# the last one.
#
# The marketing cohort follows the same rule: a78 (`mo`), a79 (`ct`), a80
# (`pb`) and a81 (`si`). a78..a80 are allocation history, while a81 is the first
# kernel artifact that can load any member. Sites sits in the ordinary map
# because its allocation equals that floor; the first three sit here because
# their source allocations are necessarily unpublished.
#
# Each value is (floor, allocation). Unlike the map above, the gap is not a
# consumer break: no released version of these modules ever floored at a74..a76,
# because none of them has been released at all.
UNPUBLISHED_ALLOCATION_FLOORS = {
    # The ADR-0040 pair, and the shortest possible instance of this rule: a84
    # allocates `rf` and `rm` and nothing else, and a85 — the consolidated
    # ERP/Backoffice/general allocation — landed on `main` and was published
    # before a84 was ever dispatched. So a84 is allocation history, exactly as
    # a53..a55, a74..a76, a78..a80 and a82 are, and a85 is the first kernel
    # artifact that can register either module. Both modules pinned `>=0.1.0a84`
    # while sitting in LEDGER_ALLOCATION_RELEASES, which asserted only that the
    # pin equals the allocation and never that the allocation is installable —
    # so the floor named a version no installer can resolve and every gate
    # stayed green. Moving them here is what puts them under the tag-backed
    # `skipped` check below.
    # The ADR-0036/0037/0038 network cohort: eleven allocations minted together
    # in a82, which the kernel changelog itself records as NOT PUBLISHED
    # SEPARATELY; INCLUDED IN 0.1.0a83. a83 allocated positioning on top and is
    # the first kernel ARTIFACT carrying any of the eleven, so it is the floor of
    # all eleven — exactly the a74..a76 -> a77 and a78..a80 -> a81 shape above.
    # They sat in LEDGER_ALLOCATION_RELEASES pinned to a82, where the assertion
    # is only that the pin equals the allocation; nothing asked whether a82 was
    # installable, so eleven packages declared an unresolvable floor and every
    # gate passed.
    "dotmac-assets": ("0.1.0a83", "0.1.0a82"),
    "dotmac-network-inventory": ("0.1.0a83", "0.1.0a82"),
    "dotmac-network-observability": ("0.1.0a83", "0.1.0a82"),
    "dotmac-network-assurance": ("0.1.0a83", "0.1.0a82"),
    "dotmac-network-control": ("0.1.0a83", "0.1.0a82"),
    "dotmac-network-access": ("0.1.0a83", "0.1.0a82"),
    "dotmac-referrals": ("0.1.0a85", "0.1.0a84"),
    "dotmac-reseller-management": ("0.1.0a85", "0.1.0a84"),
    "dotmac-media-observations": ("0.1.0a81", "0.1.0a78"),
    "dotmac-content": ("0.1.0a81", "0.1.0a79"),
    "dotmac-publishing": ("0.1.0a81", "0.1.0a80"),
    # `sales` won the three-way `sa` arbitration (#321) and its ledger row
    # entered kernel SOURCE at a87 — which was never dispatched and carries
    # no tag, so the published sequence runs a86 -> a88. a88 is the first
    # installable kernel that can register the module; a87 would name a
    # release no resolver can satisfy.
    "dotmac-sales": ("0.1.0a88", "0.1.0a87"),
}


# A stateless module owns no lineage, so it has no namespace allocation from
# which to derive a floor. Its floor is the first kernel release exporting the
# newest capability it imports. Keeping this separate from the allocation maps
# avoids inventing a namespace merely to fit their shape.
STATELESS_CAPABILITY_FLOORS: dict[str, str] = {
    # The engine consumes no kernel capability beyond registering a stateless
    # ModuleManifest, which a88 already supports (the dotmac-document-rendering
    # a1 floor). Sub pins a98, so adopting the engine never raises Sub's kernel
    # pin. ADR-0074.
    "dotmac-config-layers": "0.1.0a88",
    # The composition owns no table and no lineage; its floor is the highest of
    # the owner packages it composes (workforce a91, response obligations,
    # escalations, ratings and ticketing a98) and of its own use of
    # dotmac_kernel.transactions (a98). Its suite passes on the a98 tag.
    "dotmac-support-flows": "0.1.0a98",
}


@pytest.mark.parametrize(
    ("distribution", "floor"), sorted(STATELESS_CAPABILITY_FLOORS.items())
)
def test_a_stateless_module_floors_on_the_capability_it_imports(
    distribution: str, floor: str
) -> None:
    """Pin the capability floor and enforce the no-lineage premise."""
    package_dir = PACKAGES / distribution
    manifest = tomllib.loads(
        (package_dir / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert manifest["tool"]["poetry"]["dependencies"]["dotmac-kernel"] == f">={floor}"

    migrations = sorted(package_dir.glob("src/*/migrations"))
    assert not migrations, (
        f"{distribution} now ships a lineage at {migrations}; move its floor "
        "to an allocation-backed rule"
    )


def _alpha(release: str) -> int:
    """The alpha serial from `0.1.0aNN`.

    Compared as an int, not as a string: `"0.1.0a9" > "0.1.0a53"` is lexically
    true and numerically false, and this whole train is `0.1.0a*`.
    """
    # A PEP 440 local segment is stripped before comparison. `0.1.0a99+dev` is
    # a99 plus local changes, and PEP 440 sorts a local version ABOVE the same
    # public version -- so it satisfies exactly the floors a99 satisfies. Failing
    # here instead would make a development marker look like a floor violation.
    public = release.split("+", 1)[0]
    match = re.fullmatch(r"0\.1\.0a(\d+)", public)
    assert match, f"unexpected release form {release!r}"
    return int(match.group(1))


def _kernel_changelog() -> str:
    return (PACKAGES / "dotmac-kernel" / "CHANGELOG.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("distribution", "release"), sorted(LEDGER_ALLOCATION_RELEASES.items())
)
def test_module_floor_is_the_release_that_allocated_its_schema(
    distribution: str, release: str
) -> None:
    manifest = tomllib.loads(
        (PACKAGES / distribution / "pyproject.toml").read_text(encoding="utf-8")
    )
    floor = manifest["tool"]["poetry"]["dependencies"]["dotmac-kernel"]
    assert floor == f">={release}", (
        f"{distribution} pins {floor!r}; its ledger row landed in {release}, and "
        "an earlier kernel cannot register the module at all"
    )


@pytest.mark.parametrize(
    ("distribution", "floors"), sorted(CAPABILITY_RAISED_FLOORS.items())
)
def test_a_capability_raised_floor_is_above_its_allocation(
    distribution: str, floors: tuple[str, str]
) -> None:
    """The exception, pinned so it stays deliberate.

    A module consuming a kernel capability newer than its namespace must pin the
    capability's release. Pinning the allocation instead would install a kernel
    that cannot import the manifest at all — a `TypeError` at boot, not a
    degraded feature.
    """
    floor, allocation = floors
    manifest = tomllib.loads(
        (PACKAGES / distribution / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert manifest["tool"]["poetry"]["dependencies"]["dotmac-kernel"] == f">={floor}"
    assert _alpha(floor) > _alpha(allocation), (
        f"{distribution} is listed as capability-raised but its floor {floor} is "
        f"not above its allocation {allocation} — move it to "
        "LEDGER_ALLOCATION_RELEASES"
    )


def _kernel_tag_serials() -> set[int]:
    """Every PUBLISHED kernel alpha serial, read from immutable tags.

    Reuses the publication sweep's tag reader rather than a second
    `git tag` of its own, so "what is published" has one answer in this
    repository. A refusal is a FAILURE, never a skip: `actions/checkout`
    fetches no tags by default, and a tag-blind version of this test would
    report green while comparing an empty set against everything — the exact
    hole `test_declared_publication.py` documents having had.
    """
    spec = importlib.util.spec_from_file_location(
        "declared_publication_sweep",
        PACKAGES.parent / "scripts" / "declared_publication_sweep.py",
    )
    assert spec is not None and spec.loader is not None
    sweep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sweep)
    tags = sweep.git_tags()
    serials = {
        int(match.group(1))
        for tag in tags
        if (match := re.fullmatch(r"dotmac-kernel-v0\.1\.0a(\d+)", tag))
    }
    assert serials, (
        "no dotmac-kernel-v0.1.0a* tag is visible, so this test would pass by "
        "seeing nothing. Fetch tags (`git fetch --tags`) — a tag-blind run is "
        "a hole, not a pass"
    )
    return serials


def _public_exports(source: str) -> set[str]:
    """Read the explicit public contract without importing released code."""
    tree = ast.parse(source)
    bound = (
        {
            alias.asname or alias.name
            for node in tree.body
            if isinstance(node, ast.Import | ast.ImportFrom)
            for alias in node.names
        }
        | {
            node.name
            for node in tree.body
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        }
        | {
            # module-level constants a published ``__all__`` may legitimately name
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign | ast.AnnAssign)
            for target in (
                node.targets if isinstance(node, ast.Assign) else [node.target]
            )
            if isinstance(target, ast.Name)
        }
    )
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        ):
            exports = ast.literal_eval(node.value)
            assert isinstance(exports, list | tuple) and all(
                isinstance(name, str) for name in exports
            ), "published __all__ must be a literal sequence of names"
            assert set(exports) <= bound, "published exports must bind real symbols"
            return set(exports)
    pytest.fail("published surface has no explicit __all__")


def _first_published_kernel_tag_containing(
    path: str, *, public_symbols: frozenset[str] = frozenset()
) -> str:
    """Derive a public-surface floor from immutable released source.

    A changelog claim or a copied version literal cannot establish when an
    import became installable. The tag object is the published artifact: ask
    each visible kernel release whether it actually contains the required
    path, then return the earliest one that does.
    """
    for serial in sorted(_kernel_tag_serials()):
        tag = f"dotmac-kernel-v0.1.0a{serial}"
        try:
            result = subprocess.run(  # noqa: S603 — fixed git argv, no shell
                ["git", "cat-file", "-e", f"{tag}:{path}"],  # noqa: S607
                cwd=PACKAGES.parent,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            pytest.fail(f"cannot inspect published kernel tag {tag}: {exc}")
        assert result.returncode in {
            0,
            1,
            128,
        }, f"git could not inspect {tag}:{path}: {result.stderr.strip()}"
        if result.returncode != 0:
            continue
        if public_symbols:
            released = subprocess.run(  # noqa: S603 — fixed git argv, no shell
                ["git", "show", f"{tag}:{path}"],  # noqa: S607
                cwd=PACKAGES.parent,
                capture_output=True,
                text=True,
                check=False,
            )
            assert released.returncode == 0, released.stderr.strip()
            if not public_symbols <= _public_exports(released.stdout):
                continue
        return f"0.1.0a{serial}"
    pytest.fail(
        f"no visible published kernel tag contains {path} "
        f"with public exports {sorted(public_symbols)}"
    )


def _transaction_symbols_used(source: str) -> frozenset[str]:
    """Resolve direct aliases and module attributes; prose is not consumption."""
    tree = ast.parse(source)
    direct: dict[str, str] = {}
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "dotmac_kernel.transactions":
                direct.update(
                    (alias.asname or alias.name, alias.name) for alias in node.names
                )
            elif node.module == "dotmac_kernel":
                modules.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name == "transactions"
                )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "dotmac_kernel.transactions":
                    modules.add(alias.asname or alias.name)
                elif alias.name == "dotmac_kernel":
                    modules.add(f"{alias.asname or alias.name}.transactions")
    used = {
        direct[node.id]
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in direct
    }
    used.update(
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Load)
        and ast.unparse(node.value) in modules
    )
    assert "*" not in direct, "transaction wildcard imports conceal consumed symbols"
    return frozenset(used)


def _mentions_the_transaction_surface(source: Path) -> bool:
    """Both spellings reach the same module, so both must be detected.

    `import dotmac_kernel.transactions` and `from dotmac_kernel import
    transactions` bind the identical module; only the first contains the
    dotted literal. Matching one spelling would let a consumer adopt the
    surface through the other and keep a stale floor -- the very defect this
    derivation exists to catch, reintroduced through a narrower detector.
    """
    return bool(_transaction_symbols_used(source.read_text(encoding="utf-8")))


def _distributions_consuming_the_transaction_surface() -> tuple[str, ...]:
    """Derive the consumers; never restate them.

    A hand-kept tuple here is how `dotmac-files` came to ship a stale a61
    floor while importing a98's surface: the import was repaired, the floor
    was not raised, and no list named it. Scanning the packages means a
    distribution is covered the moment it adopts the surface, without anyone
    remembering to add a row. `dotmac-kernel` is excluded because it OWNS
    `transactions.py` rather than consuming it across a version boundary.
    """
    consumers = {
        package.name
        for package in PACKAGES.iterdir()
        if package.is_dir()
        and package.name != "dotmac-kernel"
        and (package / "src").is_dir()
        and any(
            _mentions_the_transaction_surface(source)
            for source in (package / "src").rglob("*.py")
        )
    }
    assert consumers, "no package consumes the engine-free transaction surface"
    return tuple(sorted(consumers))


@pytest.mark.parametrize(
    "distribution", _distributions_consuming_the_transaction_surface()
)
def test_engine_free_transaction_import_floor_is_the_first_tag_that_ships_it(
    distribution: str,
) -> None:
    """The consumed symbols' floor is derived from tags, never from file presence.

    Distributions actually use the public surface, and their declared
    capability-raised floor must be the earliest published tag containing its
    public exports. File presence alone cannot prove a later-added symbol's
    availability. This also refuses a needlessly raised floor or a source
    repair that drops consumption while retaining its compatibility cost.
    """
    package_dir = PACKAGES / distribution
    symbols = frozenset().union(
        *(
            _transaction_symbols_used(source.read_text(encoding="utf-8"))
            for source in (package_dir / "src").rglob("*.py")
        )
    )
    assert symbols, f"{distribution} no longer consumes the transaction surface"
    # A stateless module has no allocation, so its floor lives in the stateless
    # map; every other consumer's lives in the capability-raised map. Exactly
    # one of them answers (test_a_module_has_exactly_one_floor_rule).
    if distribution in STATELESS_CAPABILITY_FLOORS:
        floor = STATELESS_CAPABILITY_FLOORS[distribution]
    else:
        floor, _allocation = CAPABILITY_RAISED_FLOORS[distribution]
    # A consumer that also imports a LATER public surface floors at the later
    # surface's first tag; every surface's tag is still derived, never typed.
    later = LATER_SURFACES_RAISING_THE_FLOOR.get(distribution, ())
    for entry in later:
        # ``path`` or ``path::Symbol,Symbol``: the latter names the public
        # symbols whose first tag sets the floor in an older, existing module.
        path = entry.partition("::")[0]
        # A later surface raises the floor only while it is actually imported;
        # a dropped import must not keep a needlessly raised floor passing.
        dotted = path.split("/src/", 1)[1].removesuffix(".py").replace("/", ".")
        assert any(
            isinstance(node, ast.ImportFrom) and node.module == dotted
            for source in package_dir.rglob("*.py")
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
        ), f"{distribution} no longer imports {dotted}; drop it from the map"
    transaction_floor = _first_published_kernel_tag_containing(
        "packages/dotmac-kernel/src/dotmac_kernel/transactions.py",
        public_symbols=symbols,
    )
    expected = max(
        (
            transaction_floor,
            *(
                _first_published_kernel_tag_containing(
                    entry.partition("::")[0],
                    public_symbols=frozenset(
                        part for part in entry.partition("::")[2].split(",") if part
                    ),
                )
                for entry in later
            ),
        ),
        key=lambda version: int(version.rsplit("a", 1)[1]),
    )
    assert floor == expected, (
        f"{distribution} must floor at the first published tag of the latest "
        f"kernel surface it imports ({expected}), not {floor}"
    )


#: Consumers of the transaction surface whose floor another, later public
#: kernel surface raises. Each entry is a path whose first published tag is
#: derived from the tags themselves.
LATER_SURFACES_RAISING_THE_FLOOR: dict[str, tuple[str, ...]] = {
    # The health page's lines and the outside-call counter (a113).
    "dotmac-integration": (
        "packages/dotmac-kernel/src/dotmac_kernel/app_health.py",
        "packages/dotmac-kernel/src/dotmac_kernel/monitoring/outbound.py",
        # Audit column declarations.
        "packages/dotmac-kernel/src/dotmac_kernel/audit_columns.py",
    ),
    # The manifest's `database_catalog=` imports
    # `dotmac_kernel.product_database_catalog` (first published in a100).
    # Later still, its `tenant_requires` imports `TENANT_AUDIT_LOG_V1` (a106).
    "dotmac-approvals": (
        "packages/dotmac-kernel/src/dotmac_kernel/product_database_catalog.py",
        "packages/dotmac-kernel/src/dotmac_kernel/prerequisites.py::TENANT_AUDIT_LOG_V1",
        "packages/dotmac-kernel/src/dotmac_kernel/prerequisites.py::TENANT_SETTINGS_V1",
    ),
    # The manifest requires `tenant_settings.v1`.
    "dotmac-template-studio": (
        "packages/dotmac-kernel/src/dotmac_kernel/prerequisites.py::TENANT_SETTINGS_V1",
    ),
    # The sign-in and access services import `dotmac_kernel.identity_admin`
    # (a111); sign-in declares `tenant_settings.v1`.
    "dotmac-staff-workspace": (
        "packages/dotmac-kernel/src/dotmac_kernel/identity_admin.py",
        "packages/dotmac-kernel/src/dotmac_kernel/prerequisites.py::TENANT_SETTINGS_V1",
        # Its readiness check is a kernel public probe.
        "packages/dotmac-kernel/src/dotmac_kernel/public_probes.py",
        # The health page (a113).
        "packages/dotmac-kernel/src/dotmac_kernel/app_health.py",
        # The declared pages (a115).
        "packages/dotmac-kernel/src/dotmac_kernel/page_types.py",
        "packages/dotmac-kernel/src/dotmac_kernel/page_drafts.py",
        "packages/dotmac-kernel/src/dotmac_kernel/page_lookups.py",
        "packages/dotmac-kernel/src/dotmac_kernel/dataset_totals.py",
    ),
    "dotmac-numbering": ("packages/dotmac-kernel/src/dotmac_kernel/record_numbers.py",),
    # The commands create the person through `identity_admin.create_person`.
    # The manifest requires `tenant_settings.v1` too.
    "dotmac-customers": (
        "packages/dotmac-kernel/src/dotmac_kernel/identity_admin.py",
        "packages/dotmac-kernel/src/dotmac_kernel/prerequisites.py::TENANT_SETTINGS_V1",
    ),
    # The posting-rule and timing commands read settings with
    # `settings_resolver.resolve_strict` (an existing module; the symbol first
    # ships in a105), so the symbol, not the path, sets that coordinate. The
    # posting intake (`posting_jobs.py`) imports `dotmac_kernel.jobs` for
    # `JobSpec` / `ModuleManifest.jobs`, a module first published in a111,
    # which is the later surface and so the floor.
    "dotmac-accounting": (
        "packages/dotmac-kernel/src/dotmac_kernel/settings_resolver.py::resolve_strict",
        "packages/dotmac-kernel/src/dotmac_kernel/jobs.py",
        "packages/dotmac-kernel/src/dotmac_kernel/audit_columns.py",
    ),
    # Task queueing imports `transactions.conflict_savepoint`; the job manifest
    # already imports `dotmac_kernel.jobs` (first published in a111), the later
    # surface and so the floor. The next kernel release raises it again for
    # `TaskSpec`.
    "dotmac-durable-timers": (
        "packages/dotmac-kernel/src/dotmac_kernel/jobs.py::JobSpec",
        # The manifest declares a dataset.
        "packages/dotmac-kernel/src/dotmac_kernel/datasets.py",
    ),
    # Audit column declarations.
    # The sealed survey link is the kernel's secret type, the later surface.
    "dotmac-surveys": ("packages/dotmac-kernel/src/dotmac_kernel/record_secrets.py",),
    "dotmac-ticketing": ("packages/dotmac-kernel/src/dotmac_kernel/audit_columns.py",),
    "dotmac-payroll": ("packages/dotmac-kernel/src/dotmac_kernel/doctype_resource.py",),
    "dotmac-banking": ("packages/dotmac-kernel/src/dotmac_kernel/doctype_resource.py",),
    "dotmac-inbox": ("packages/dotmac-kernel/src/dotmac_kernel/doctype_resource.py",),
    "dotmac-procurement": (
        "packages/dotmac-kernel/src/dotmac_kernel/doctype_resource.py",
    ),
    "dotmac-fiber-plant": (
        "packages/dotmac-kernel/src/dotmac_kernel/doctype_resource.py",
    ),
    "dotmac-network-topology": (
        "packages/dotmac-kernel/src/dotmac_kernel/doctype_resource.py",
    ),
    "dotmac-pon-access": (
        "packages/dotmac-kernel/src/dotmac_kernel/doctype_resource.py",
    ),
    # The staff definitions and their pages.
    "dotmac-people": ("packages/dotmac-kernel/src/dotmac_kernel/doctype_resource.py",),
    # Audit column declarations, the column catalogue, the settings page, the
    # signed-in person and the declared import kinds.
    "dotmac-imports": (
        "packages/dotmac-kernel/src/dotmac_kernel/audit_columns.py",
        "packages/dotmac-kernel/src/dotmac_kernel/wording.py",
        "packages/dotmac-kernel/src/dotmac_kernel/settings_pages.py",
        "packages/dotmac-kernel/src/dotmac_kernel/signed_in.py",
        "packages/dotmac-kernel/src/dotmac_kernel/contributions.py::active_contributions",
    ),
    # Its recycle bin is the kernel's.
    "dotmac-records": ("packages/dotmac-kernel/src/dotmac_kernel/recycle_bin.py",),
    # Both require `tenant_settings.v1`.
    "dotmac-files": (
        "packages/dotmac-kernel/src/dotmac_kernel/prerequisites.py::TENANT_SETTINGS_V1",
    ),
    "dotmac-reporting": (
        "packages/dotmac-kernel/src/dotmac_kernel/prerequisites.py::TENANT_SETTINGS_V1",
    ),
}


@pytest.mark.parametrize(
    "source",
    [
        "from dotmac_kernel.transactions import "
        "conflict_savepoint_requires_rollback as latch\nlatch(db)",
        "import dotmac_kernel.transactions as tx\n"
        "tx.conflict_savepoint_requires_rollback(db)",
        "from dotmac_kernel import transactions as tx\n"
        "tx.conflict_savepoint_requires_rollback(db)",
        "import dotmac_kernel.transactions\n"
        "dotmac_kernel.transactions.conflict_savepoint_requires_rollback(db)",
        "import dotmac_kernel as kernel\n"
        "kernel.transactions.conflict_savepoint_requires_rollback(db)",
    ],
)
def test_transaction_consumption_resolves_aliases_and_module_attributes(
    source: str,
) -> None:
    assert _transaction_symbols_used(source) == {"conflict_savepoint_requires_rollback"}


@pytest.mark.parametrize(
    "source",
    [
        '"from dotmac_kernel.transactions import conflict_savepoint"',
        "# dotmac_kernel.transactions.conflict_savepoint(db)",
        "from dotmac_kernel.transactions import conflict_savepoint",
    ],
)
def test_transaction_prose_and_unused_imports_are_not_consumption(source: str) -> None:
    assert not _transaction_symbols_used(source)


@pytest.mark.parametrize(
    ("floor", "symbol", "publish_latch", "refusal"),
    [
        ("0.1.0a105", "conflict_savepoint_requires_rollback", True, None),
        ("0.1.0a89", "conflict_savepoint_requires_rollback", True, "not 0.1.0a89"),
        ("0.1.0a98", "conflict_savepoint_requires_rollback", True, "not 0.1.0a98"),
        (
            "0.1.0a105",
            "conflict_savepoint_requires_rollback",
            False,
            "no visible published",
        ),
        ("0.1.0a105", "unknown_transaction_export", True, "no visible published"),
    ],
)
def test_transaction_floor_guard_uses_released_exports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    floor: str,
    symbol: str,
    publish_latch: bool,
    refusal: str | None,
) -> None:
    """Plant stale floors and module-present/export-absent published artifacts."""
    source_dir = tmp_path / "dotmac-billing" / "src"
    source_dir.mkdir(parents=True)
    (source_dir / "service.py").write_text(
        f"from dotmac_kernel.transactions import {symbol} as latch\nlatch(db)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys.modules[__name__], "PACKAGES", tmp_path)
    monkeypatch.setitem(CAPABILITY_RAISED_FLOORS, "dotmac-billing", (floor, "0.1.0a89"))
    monkeypatch.setattr(
        sys.modules[__name__],
        "_kernel_tag_serials",
        lambda: {98, 104, 105},
    )

    def released_source(
        argv: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        exports = ["conflict_savepoint"]
        if publish_latch and argv[-1].startswith("dotmac-kernel-v0.1.0a105:"):
            exports.append("conflict_savepoint_requires_rollback")
        source = (
            f"from dotmac_kernel._transactions import {', '.join(exports)}\n"
            f"__all__ = {exports!r}\n"
        )
        return subprocess.CompletedProcess(argv, 0, source, "")

    monkeypatch.setattr(subprocess, "run", released_source)
    if refusal is None:
        test_engine_free_transaction_import_floor_is_the_first_tag_that_ships_it(
            "dotmac-billing"
        )
    else:
        with pytest.raises((AssertionError, pytest.fail.Exception), match=refusal):
            test_engine_free_transaction_import_floor_is_the_first_tag_that_ships_it(
                "dotmac-billing"
            )


@pytest.mark.parametrize(
    ("distribution", "floors"), sorted(UNPUBLISHED_ALLOCATION_FLOORS.items())
)
def test_an_unpublished_allocation_rounds_up_to_the_first_installable_kernel(
    distribution: str, floors: tuple[str, str]
) -> None:
    """The third rule, proven against tags rather than against prose.

    Two halves, and the second is the one that matters. The first says the
    module pins the floor. The second says the floor is honestly derived: NO
    kernel was ever published in `[allocation, floor)`, so rounding up was
    forced rather than chosen. Without it the map would accept any floor above
    the allocation, which is how a module quietly acquires a floor higher than
    it needs and stops installing on kernels that would have run it perfectly.
    """
    floor, allocation = floors
    manifest = tomllib.loads(
        (PACKAGES / distribution / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert manifest["tool"]["poetry"]["dependencies"]["dotmac-kernel"] == f">={floor}"
    assert _alpha(floor) > _alpha(allocation), (
        f"{distribution}'s floor {floor} is not above its allocation "
        f"{allocation}; if the allocation IS installable this row belongs in "
        "LEDGER_ALLOCATION_RELEASES"
    )
    lower, upper = _alpha(allocation), _alpha(floor)
    skipped = sorted(s for s in _kernel_tag_serials() if lower <= s < upper)
    assert not skipped, (
        f"{distribution} floors at {floor} but kernel 0.1.0a{skipped[0]} is "
        f"published and already carries the {allocation} allocation — the floor "
        "must name the FIRST installable kernel, not a later one"
    )


def test_a_module_has_exactly_one_floor_rule() -> None:
    """The maps must not overlap, or a module's floor has more than one answer.

    Checked pairwise rather than by summing three lengths against a set: a
    module listed in all three would leave the totals wrong in a way that is
    obvious, but one listed in two of three is the realistic mistake and the
    pairwise form names which two.
    """
    maps = {
        "LEDGER_ALLOCATION_RELEASES": set(LEDGER_ALLOCATION_RELEASES),
        "CAPABILITY_RAISED_FLOORS": set(CAPABILITY_RAISED_FLOORS),
        "UNPUBLISHED_ALLOCATION_FLOORS": set(UNPUBLISHED_ALLOCATION_FLOORS),
        "STATELESS_CAPABILITY_FLOORS": set(STATELESS_CAPABILITY_FLOORS),
    }
    for left, right in itertools.combinations(sorted(maps), 2):
        assert not maps[left] & maps[right], (
            f"{sorted(maps[left] & maps[right])} is in both {left} and {right}; "
            "a module's floor must have exactly one rule"
        )


def test_every_releasable_module_has_a_floor_rule() -> None:
    """The other half of "exactly one" — and what keeps an EMPTY map watched.

    The map has been empty before, so this does not trust parametrization alone:
    it reads the release allowlist — the closed set of things that may be
    PUBLISHED — and requires every member to appear in exactly one floor map.
    Discovery, not enumeration: adding an allowlist entry enrols it here, the
    way `test_module_version_sync.py` already does for versions.

    The union may legitimately be a superset. `dotmac-imports` and
    `dotmac-template-studio` carry floors while still unpublishable, which is
    the correct direction — an untested floor is the defect, a tested one on an
    unreleased module is just early.
    """
    allowlist = set(
        json.loads(
            (PACKAGES.parent / ".github/release-modules.json").read_text("utf-8")
        )["modules"]
    )
    assert allowlist, "the allowlist is empty; this gate would prove nothing"
    unruled = sorted(
        allowlist
        - set(LEDGER_ALLOCATION_RELEASES)
        - set(CAPABILITY_RAISED_FLOORS)
        - set(UNPUBLISHED_ALLOCATION_FLOORS)
        - set(STATELESS_CAPABILITY_FLOORS)
    )
    assert not unruled, (
        f"releasable module(s) {unruled} have no floor rule — a module absent "
        "from both maps has an untested kernel floor, and nothing would notice "
        "it drifting"
    )


@pytest.mark.parametrize(
    "release",
    sorted(
        {*LEDGER_ALLOCATION_RELEASES.values()}
        | {floor for floor, _ in CAPABILITY_RAISED_FLOORS.values()}
        | {floor for floor, _ in UNPUBLISHED_ALLOCATION_FLOORS.values()}
        | set(STATELESS_CAPABILITY_FLOORS.values())
    ),
)
def test_each_allocation_release_is_documented(release: str) -> None:
    """A floor pointing at a release the changelog never explains is a version
    number nobody can audit."""
    assert f"## {release} —" in _kernel_changelog()


def test_no_vendor_module_claims_an_upstream_train_version() -> None:
    """a42 and a43 are spoken for. This test is the reason the renumber cannot
    silently come back: it fails if any vendor module's floor lands on one.

    Reads BOTH maps. It read only the allocation map until that map emptied,
    at which point it was asserting the empty set against a constant — green,
    and blind to every floor the fleet actually pins.
    """
    contested = {"0.1.0a42", "0.1.0a43"}
    floors = {
        *LEDGER_ALLOCATION_RELEASES.values(),
        *(floor for floor, _ in CAPABILITY_RAISED_FLOORS.values()),
        *(allocation for _, allocation in CAPABILITY_RAISED_FLOORS.values()),
        *(floor for floor, _ in UNPUBLISHED_ALLOCATION_FLOORS.values()),
        *(allocation for _, allocation in UNPUBLISHED_ALLOCATION_FLOORS.values()),
        *STATELESS_CAPABILITY_FLOORS.values(),
    }
    assert floors, "no floors to check; this gate would pass for the wrong reason"
    assert floors & contested == set()


def test_the_kernel_is_at_least_every_module_floor() -> None:
    """The composed assembly ships ONE kernel, so it must satisfy every module
    installed beside it — otherwise the composition cannot boot."""
    declared = tomllib.loads(
        (PACKAGES / "dotmac-kernel" / "pyproject.toml").read_text(encoding="utf-8")
    )["tool"]["poetry"]["version"]
    floors = {
        *LEDGER_ALLOCATION_RELEASES.values(),
        # The capability-raised floors belong here too, and are the ones most
        # likely to outrun the kernel: they move when a module adopts a NEW
        # kernel feature, not once when its namespace is allocated.
        *(floor for floor, _ in CAPABILITY_RAISED_FLOORS.values()),
        # These cannot outrun the kernel by construction — an unpublished
        # allocation rounds UP to a published release, and the kernel is at
        # least every release it has ever cut — but reading all three maps is
        # what stops the assertion going quiet if a map is renamed or emptied.
        *(floor for floor, _ in UNPUBLISHED_ALLOCATION_FLOORS.values()),
        # Stateless modules still consume kernel capabilities even though no
        # namespace allocation exists for them.
        *STATELESS_CAPABILITY_FLOORS.values(),
    }
    for release in floors:
        assert _alpha(declared) >= _alpha(release), (
            f"kernel is {declared} but a module floors at {release}"
        )

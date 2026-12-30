"""Module manifest + registry (module control-plane directive, step 2).

`ModuleManifest` is the **versioned** expansion of `FeatureManifest`: the single
declaration point for what an installed module IS. `ModuleRegistry` is the one
place that answers "is the installed set of modules coherent?" — unique codes,
compatible contract versions, satisfied dependencies, no cycles — and derives a
**deterministic startup order** plus the installed-module/version inventory that
health and diagnostics surfaces report.

Pure and in-memory, like `capabilities` and `profiles`: no database, no I/O, no
FastAPI app. It **describes installed code**; it never grants entitlement (WS2
owns that) and it never deploys anything (the vendor control plane owns that).

## What this manifest deliberately does NOT declare

The directive's `ModuleManifest` sketch also lists `entity_types` and
`health_checks`, and its `settings` field in the sense of declaring individual
setting SPECS (a spec is declared in its feature's own spec module and
registered with `dotmac_kernel.settings_resolver`; the manifest declares only
the DOMAINS a module owns). Those are absent because the directive's governance
list says CI must fail when "a declaration has no consumer" — adding the field
before the registry that reads it would ship exactly that. Each lands with the
code that consumes it; ADR-0008 describes the shape every one of them takes.

## Compatibility with `FeatureManifest`

Existing consumers keep working, unchanged, two ways:

1. **Adaptation** — the registry accepts a `FeatureManifest` anywhere a
   `ModuleManifest` is expected and adapts it via `ModuleManifest.from_feature`
   (`name` → `code`, `routers` → `api_routers`, no declared version →
   `UNVERSIONED`, no dependencies).
2. **Aliases** — `ModuleManifest` exposes read-only `name` and `routers`
   properties, so `mount_features`, `install_surface_globals`,
   `CapabilityCatalogue.from_manifests`, and an assembly's own manifest-walking
   code accept an adapted module without a single call-site change.

## Determinism

`startup_order()` is a pure function of (declaration order, dependency edges):
dependencies first, **declaration order as the tiebreak**. Declaration order —
not alphabetical — is the tiebreak on purpose: an assembly's `FEATURE_MODULES`
list is a deliberate mount order (route matching is first-match-wins), so
introducing the registry must not silently reorder an assembly whose modules
declare no dependencies. Same manifests in, same order out, every boot.
"""

from __future__ import annotations

import importlib
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final

from fastapi import APIRouter
from sqlalchemy import PrimaryKeyConstraint, UniqueConstraint

from dotmac_kernel.app_health import HealthSection
from dotmac_kernel.contributions import (
    Contribution,
    ContributionError,
    ContributionRegistry,
    EventHandlerSpec,
    ExtensionPoint,
    Follower,
    LoadedModules,
    hold_handler,
)
from dotmac_kernel.features import FeatureManifest, NavItem
from dotmac_kernel.jobs import (
    JobSpec,
    JobSpecError,
    RunFailed,
    TaskSpec,
    handler_package,
    resolve_declared_handler,
    resolve_job_handler,
    resolve_task_handler,
)
from dotmac_kernel.namespaces import (
    HOST_SCHEMA,
    MIGRATION_OWNER_LEDGER,
    MigrationOwner,
    NamespaceRegistry,
    module_schema,
    validate_branch_label,
    validate_migration_prefix,
    validate_short_code,
)
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.outbox_event_types import (
    KERNEL_EVENT_TYPES,
    OutboxEventTypeRegistry,
)
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import (
    ModulePlane,
    ModulePlaneSelection,
    ModulePlaneSelectionError,
    declared_planes,
)
from dotmac_kernel.planes import (
    supported_plane_sets as _supported_plane_sets,
)
from dotmac_kernel.prerequisites import (
    DuplicatePrerequisiteError,
    validate_prerequisite_name,
    validate_prerequisites,
)
from dotmac_kernel.product_database_catalog import (
    ModuleDatabaseCatalogContributionV1,
)
from dotmac_kernel.public_probes import PublicProbe, ReadinessCheck
from dotmac_kernel.public_routes import PublicRouter
from dotmac_kernel.status_vocabulary import StatusVocabularySpec
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution

_LOG = logging.getLogger(__name__)

if TYPE_CHECKING:
    # Type-only: `capabilities` imports THIS module for `AnyManifest`, so a
    # runtime import here would close the cycle. Annotations are lazy
    # (`from __future__ import annotations`), so the name is only ever
    # needed by a type-checker.
    from dotmac_kernel.capabilities import CapabilitySpec
    from dotmac_kernel.dataset_query import AddedFields
    from dotmac_kernel.datasets import Dataset, FileFeed, FileKind
    from dotmac_kernel.flags import FeatureFlagSpec
    from dotmac_kernel.lists import FigureSpec, ListSpec
    from dotmac_kernel.records import RecordButton, RecordSpec, RelationSpec
    from dotmac_kernel.setting_scopes import ScopeKindSpec
    from dotmac_kernel.setting_value_types import ValueTypeSpec
    from dotmac_kernel.settings_pages import (
        SettingsExempt,
        SettingsGroup,
        SettingsPageSpec,
    )
    from dotmac_kernel.settings_resolver import SettingSpec
    from dotmac_kernel.wording import ColumnCatalogueSpec

# The module-contract generation this kernel implements. A module declares the
# generation it was BUILT against (`ModuleManifest.contract_version`); the
# kernel declares which generations it can still load. Bump
# KERNEL_MODULE_CONTRACT_VERSION when the manifest contract changes in a way a
# module author must react to, and drop the old value from
# SUPPORTED_MODULE_CONTRACT_VERSIONS only when support genuinely ends — an
# installed module built for an unsupported generation must fail loudly at
# startup, never load half-understood.
KERNEL_MODULE_CONTRACT_VERSION: Final[int] = 2
# Contract 1 is the bounded compatibility generation for absolute
# ``web_routers`` + path-based ``nav``.  Contract 2 replaces that anonymous
# surface with typed ``web_surfaces``.  Both load during the migration window.
# An omitted version is inferred from the authored shape: legacy browser fields
# mean 1, while v2 surfaces and headless manifests mean the current generation.
# This private sentinel never survives ``ModuleManifest.__post_init__``.
_INFER_MODULE_CONTRACT_VERSION: Final[int] = -1
SUPPORTED_MODULE_CONTRACT_VERSIONS: Final[frozenset[int]] = frozenset({1, 2})

# The version recorded for a module adapted from a `FeatureManifest`, which
# declares no version of its own. It is deliberately a real, sortable version
# rather than `None` or `"unknown"`: the inventory always has a version column,
# and `0.0.0` reads unambiguously as "this module has not declared one yet".
UNVERSIONED: Final[str] = "0.0.0"


#: Module codes only the kernel may own (its built-in platform surface owner).
RESERVED_MODULE_CODES: Final[frozenset[str]] = frozenset({"kernel_platform"})


class ModuleRegistryError(ValueError):
    """Base for every fail-closed module-registry validation error, so a caller
    can catch the whole class of "the installed module set is incoherent"."""


class DuplicateModuleError(ModuleRegistryError):
    """Two manifests declared the same module code — there is no single owner."""


class ModuleContractVersionError(ModuleRegistryError):
    """A module declares a contract version this kernel does not support."""


class MissingModuleDependencyError(ModuleRegistryError):
    """A module depends on a code that is not installed (or, for
    `enabled_order`, not enabled in this deployment)."""


class ModuleDependencyCycleError(ModuleRegistryError):
    """The dependency graph contains a cycle, so no startup order exists."""


class UnknownModuleError(KeyError):
    """A module code was looked up that is not registered."""


MONEY_STATUSES = frozenset({"road", "open", "reference"})
TABLE_KINDS = frozenset({"money", "quantity", "reference", "log"})


@dataclass(frozen=True)
class MoneyTable:
    """One table of a module that holds money or stock.

    ``kind`` is what it holds: ``money``, ``quantity``, ``reference`` or ``log``
    (what happened, added to and not rewritten). ``status`` is who writes it:
    ``road``, through commands only, and through the doors its ``writers`` name,
    each as ``"module:door"`` (`command_guard.told`);
    ``open``, still past them by the ``writers`` named; ``reference`` (that kind
    only), no amount and no command writes it, for ``reason``.
    """

    table: str
    status: str
    writers: tuple[str, ...] = ()
    reason: str = ""
    kind: str = ""

    def __post_init__(self) -> None:
        if self.kind not in TABLE_KINDS or (
            (self.kind == "reference") != (self.status == "reference")
        ):
            raise ModuleRegistryError(
                f"money table {self.table!r}: state its kind (money, quantity, "
                "reference or log); only a reference table has the status "
                "reference"
            )
        missing = (
            self.status not in MONEY_STATUSES
            or (self.status == "open" and not self.writers)
            # a road table's writer is a door: whose command, and its name
            or (self.status == "road" and any(":" not in w for w in self.writers))
            or (self.status == "reference" and not self.reason.strip())
        )
        if missing:
            raise ModuleRegistryError(
                f"money table {self.table!r}: a status is road, open with its "
                'writers (a road table\'s as "module:door"), or reference with a '
                "reason"
            )


#: What a link does outside its own tables; each needs a setting that starts off.
LINK_EFFECTS = frozenset({"sends_outside", "gives_access", "moves_money"})


@dataclass(frozen=True)
class OpenWork:
    """What of a module is still open where no kind's running status says so:
    the rows of ``table`` matching ``where``, a condition on its columns written
    by the module. ``reason`` says it in words, with what ends it."""

    table: str
    where: str
    reason: str
    #: While such a row stands the module is not switched off either: only it
    #: could end what it did to somebody (a stop of an unpaid account).
    keeps_on: bool = False
    #: A column expression of ``table`` that names a row to a person; the
    #: refusals name the first five by it, in place of the id.
    named_by: str = ""
    #: The point whose givers end it, where the module needs a link for that:
    #: they stay on with the module while such a row stands.
    ended_by: str = ""

    def __post_init__(self) -> None:
        if self.ended_by and not self.keeps_on:
            raise ModuleRegistryError(
                f"open work of {self.table!r}: only what keeps its module on "
                "names the point that ends it"
            )
        if ";" in self.named_by or "%" in self.named_by:
            raise ModuleRegistryError(f"open work of {self.table!r}: one name")
        if ";" in self.where or "%" in self.where:
            raise ModuleRegistryError(f"open work of {self.table!r}: one condition")
        # written into a database function too, which is given no values
        if re.search(r"(?<!:):[a-z_]", self.where):
            raise ModuleRegistryError(
                f"open work of {self.table!r}: a condition takes no value"
            )


@dataclass(frozen=True)
class LinkRef:
    """A link a module owns, as text, so that nothing is imported before every
    module it joins is in the application's list. ``target`` is
    ``"pkg.file:attribute"`` naming a manifest with the same ``joins``."""

    target: str
    joins: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "joins", tuple(self.joins))
        module, _, attribute = self.target.partition(":")
        if not module or not attribute or len(set(self.joins)) < 2:
            raise ModuleRegistryError(
                f"link {self.target!r}: 'pkg.file:name' and two modules or more"
            )


def _check_names_once(names: Sequence[str]) -> None:
    seen: set[str] = set()
    for name in names:
        validate_prerequisite_name(name)
        if name in seen:
            raise DuplicatePrerequisiteError(
                f"prerequisite {name!r} is declared twice in one list"
            )
        seen.add(name)


def _unique_rules(table: Any) -> set[str]:
    """The names of a table's unique constraints and unique indexes."""
    constraints = (
        str(found.name)
        for found in table.constraints
        if isinstance(found, UniqueConstraint | PrimaryKeyConstraint) and found.name
    )
    indexes = (str(found.name) for found in table.indexes if found.unique)
    return {*constraints, *indexes}


@dataclass(frozen=True)
class ModuleManifest:
    """One installed module's declaration (module control-plane directive).

    `code` is the stable identifier every other authority references (a
    dependency edge, a deployment profile's required/forbidden set, a capability
    owner). `version` is the module's own release version; `contract_version` is
    the kernel manifest generation it was built against — the two are
    independent, and only the latter gates loading.
    """

    code: str
    version: str
    contract_version: int = _INFER_MODULE_CONTRACT_VERSION
    # What this module lets somebody without an account open by a link
    # (`access_links.LinkPurpose`).
    link_purposes: Sequence[Any] = field(default_factory=tuple)
    # Grounds on which another module's command may run without its right
    # (`contributions.CommandGround`).
    command_grounds: Sequence[Any] = field(default_factory=tuple)
    # Module codes that must be installed (and, at mount time, enabled) for this
    # module to work. Edges, not imports: modules still never import each other.
    dependencies: Sequence[str] = field(default_factory=tuple)
    # Modules only the TENANT plane needs: an assembly that selects that plane
    # must hold them, one that runs the platform plane alone need not. Where one
    # is installed it comes first, and what is contributed to it counts.
    tenant_dependencies: Sequence[str] = field(default_factory=tuple)
    # JSON API routers — mounted for every enabled module, always (`web_enabled`
    # has no say). Named per the directive; `routers` below is the compat alias.
    api_routers: Sequence[APIRouter] = field(default_factory=tuple)
    # HTML/HTMX admin-portal routers — mounted only when `web_enabled` is True.
    web_routers: Sequence[APIRouter] = field(default_factory=tuple)
    nav: Sequence[NavItem] = field(default_factory=tuple)
    # Contract 2's interactive-browser declarations.  A surface owns relative
    # routers, named-route navigation, namespaced package data and its supported
    # UI generations; the assembly supplies the facet prefix/auth/profile.
    web_surfaces: Sequence[WebSurfaceContribution] = field(default_factory=tuple)
    # Capability codes this module declares (see `dotmac_kernel.capabilities`).
    # A bare code or a `CapabilitySpec` — see `dotmac_kernel.capabilities`.
    capabilities: Sequence[str | CapabilitySpec] = field(default_factory=tuple)
    # Feature flags this module declares and owns — see `dotmac_kernel.flags`.
    feature_flags: Sequence[FeatureFlagSpec] = field(default_factory=tuple)
    # Permissions this module declares and owns — the actor-authorization
    # counterpart of `capabilities` (tenant entitlement). Referenced by
    # `dotmac_kernel.deps.require_permission`; see `dotmac_kernel.permissions`.
    permissions: Sequence[PermissionSpec] = field(default_factory=tuple)
    # Audit actions this module declares and owns. Enforced at the write by
    # `dotmac_kernel.audit.write_audit_event`; see `dotmac_kernel.audit_actions`.
    audit_actions: Sequence[str] = field(default_factory=tuple)
    # Durable outbox routing codes this module consumes and owns. A producer
    # may enqueue one only after the installed manifest set declares it.
    outbox_event_types: Sequence[str] = field(default_factory=tuple)
    # Product-neutral provisioning participants implemented by this module.
    # The codes are an open manifest-owned vocabulary consumed by Fulfillment.
    provisioning_participants: Sequence[str] = field(default_factory=tuple)
    # Product-owned recurring charge-model and obligation-source codes. They
    # are open manifest vocabularies consumed by dotmac-subscriptions; the
    # kernel carries declarations but does not enumerate their members.
    charge_models: Sequence[str] = field(default_factory=tuple)
    obligation_sources: Sequence[str] = field(default_factory=tuple)
    # Status vocabularies this module owns: stored status code -> label + tone.
    # Read by the `status_of` template global; see `dotmac_kernel.status_vocabulary`.
    status_vocabularies: Sequence[StatusVocabularySpec] = field(default_factory=tuple)
    # Setting domains this module declares and owns. Enforced when a spec is
    # registered and at the write; see `dotmac_kernel.setting_domains`.
    setting_domains: Sequence[str] = field(default_factory=tuple)
    # Setting VALUE types this module declares — each a `ValueTypeSpec` owning
    # how its values are stored and read back. See
    # `dotmac_kernel.setting_value_types`.
    setting_value_types: Sequence[ValueTypeSpec] = field(default_factory=tuple)
    # Scope kinds this module introduces — levels in the settings hierarchy,
    # each naming where it sits. See `dotmac_kernel.setting_scopes`.
    scope_kinds: Sequence[ScopeKindSpec] = field(default_factory=tuple)
    # ── D1: database namespace + migration lineage identity (ADR-0006) ──────
    # `short_code` is the registry-ALLOCATED database identity of a STATEFUL
    # module (see `dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER`). Its schema
    # is the derived, read-only `db_schema` property — `mod_<short_code>` — so
    # there is no settable schema attribute anything can re-point at runtime,
    # and the namespace is never inferred from `code` or any display name.
    # A STATELESS module leaves all four fields at their defaults: it declares
    # no database namespace at all.
    short_code: str | None = None
    # Immutable, globally unique short prefix for this owner's revision ids
    # (`<prefix>_<sequence>_<slug>`). Allocated in the same ledger row.
    migration_prefix: str | None = None
    # The module lineage's own Alembic branch label. Defaults to `code`; an
    # explicit value exists so a module whose code is not a legal label (or
    # which must keep a historical label through a rename) can still declare
    # one. Globally unique — it is how an `alembic_version` row is attributed.
    migration_branch: str | None = None
    # The unqualified tables this module OWNS inside its schema. The composed
    # migration gate rejects a create outside this declaration; the live-catalog
    # gate checks the declaration in both directions after migrations run.
    tables: Sequence[str] = field(default_factory=tuple)
    # The PLATFORM-plane tables this module owns inside the SAME schema: no
    # `tenant_id`, no RLS, granted to the platform roles and REVOKEd from the
    # tenant application role. Declared separately from `tables` rather than
    # inferred, because the two planes are held to opposite contracts and an
    # inferred plane is a plane nobody reviewed — a table that simply forgot its
    # `tenant_id` would silently reclassify itself as platform and lose its
    # isolation. See ADR-0023.
    #
    # A capability only declares both when it genuinely operates in both
    # security contexts. Most modules leave this empty and stay tenant-only.
    platform_tables: Sequence[str] = field(default_factory=tuple)
    # The logical database effects this module's LINEAGE needs another lineage
    # to have supplied — `dotmac_kernel.prerequisites`. Distinct from
    # `dependencies`, which orders module *code* by module code; this orders
    # *migrations* by verifiable database capability, and deliberately never
    # names a foreign revision. The assembly binds each entry to the revision
    # that supplies it, so the same module composes into a Starter that runs the
    # kernel lineage and into ERP, which structurally cannot.
    requires: Sequence[str] = field(default_factory=tuple)
    # Effects only the TENANT plane needs.  These declarations never select a
    # plane: bindings answer where an effect comes from, while the assembly's
    # explicit ModulePlaneSelection answers what it intends to install.
    tenant_requires: Sequence[str] = field(default_factory=tuple)
    # The symmetric PLATFORM-plane prerequisites. Empty is legitimate: a plane
    # may need nothing beyond the module's common `requires`.
    platform_requires: Sequence[str] = field(default_factory=tuple)
    # Plane combinations the module's ONE lineage can build independently.
    # Empty preserves the atomic historical contract: every declared plane is
    # installed together. A module listing alternatives requires its assembly
    # to choose one explicitly; prerequisite availability never chooses for it.
    supported_plane_sets: Sequence[Sequence[ModulePlane | str]] = field(
        default_factory=tuple
    )
    # Money (`dotmac_kernel.commands`): the order this module's rows are locked
    # in, a status for every table, and the names of its commands. A module that
    # declares either of the last two answers for every table.
    lock_order: Sequence[str] = field(default_factory=tuple)
    money_tables: Sequence[MoneyTable] = field(default_factory=tuple)
    commands: Sequence[str] = field(default_factory=tuple)
    # (command, table, unique rule) for each command whose repeats the owner's
    # own functions hold (`Command.owner_repeats`): the rule in the database
    # that stops a second booking. The start refuses where it isn't there.
    repeat_rules: Sequence[tuple[str, str, str]] = field(default_factory=tuple)
    core: bool = True
    enabled_by_default: bool = True
    #: Why an installation cannot switch this module off; empty: it can
    #: (`module_choice`). What a module that stays on needs stays on too.
    stays_on: str = ""
    #: The module keeps money. Until it says which of its tables hold it
    #: (`money_tables`), it cannot be switched off: nobody can tell it is empty.
    keeps_money: bool = False
    #: Open work the lifecycles don't show: it keeps the module from being taken
    #: out of the application (`module_facts`). None: not said, and a module that
    #: ``keeps_money`` or has ``money_tables`` can then not be taken off. ``()``:
    #: the lifecycles show it all.
    still_open: Sequence[OpenWork] | None = None
    seed: Callable[[], None] | None = None
    # Optional, fully structural release-catalogue contribution. `tables` and
    # `platform_tables` above remain the one owner of table identity and plane;
    # this contribution is accepted only when it describes that declaration
    # exactly. It is last to preserve every historical positional constructor.
    database_catalog: ModuleDatabaseCatalogContributionV1 | None = None
    # Background jobs this module owns (contract 2). Declaration only: the
    # kernel validates them (unique code per module, cadence, explicit plane,
    # handler path resolvable at registry construction); the runner in
    # `dotmac-durable-timers` executes them. Last, to preserve every positional
    # constructor.
    jobs: Sequence[JobSpec] = field(default_factory=tuple)
    #
    # Kernel facilities this STATELESS module CALLS at request time, named by
    # prerequisite (`dotmac_kernel.prerequisites`). `requires` means "order my
    # migrations after this effect", which is meaningless for a module that has
    # no lineage, so the registry still refuses `requires` there. Calling a
    # facility is a different obligation: a runtime dependency that composition
    # must refuse when the assembly cannot supply it (`create_app` checks every
    # entry against the assembly's binding table, the same one `requires`
    # resolves through). Legal ONLY on a stateless module: a stateful module
    # keeps `requires` plus a verifying migration, nothing is relaxed for it.
    # Appended last to preserve every historical positional constructor.
    runtime_requires: Sequence[str] = field(default_factory=tuple)
    # The top-level Python package job handlers must live in. None means the
    # convention `dotmac_<code>`; set it only for a module whose package does not
    # follow it. Never inferred from another module's router or seed.
    job_package: str | None = None
    # What a tenant may set, grouped into pages: `dotmac_kernel.settings_pages`.
    # Validated at start-up by `create_app`. Appended last to preserve every
    # positional constructor.
    settings_pages: Sequence[SettingsPageSpec] = field(default_factory=tuple)
    # Groups this module's pages sit in. The app may relabel, reorder or merge
    # them; two modules declaring one code must agree on its default title.
    settings_groups: Sequence[SettingsGroup] = field(default_factory=tuple)
    # Registered settings of this module with no page, and why (person choice or
    # system). A test lists any setting with neither.
    settings_exempt: Sequence[SettingsExempt] = field(default_factory=tuple)
    # The settings area (one module) offers its frame (menu, search, filters) to
    # pages other modules draw themselves: called as provider(request, db, tenant,
    # party, active_page_code) and returns the template context. Stored on
    # ``app.state.settings_workspace``; at most one module declares it.
    settings_workspace: Callable[..., Any] | None = None
    # Labels a tenant may rename, one `LocalizedText` each (the labels of status
    # values and columns are renameable without being listed again). See
    # `dotmac_kernel.wording`.
    words: Sequence[LocalizedText] = field(default_factory=tuple)
    # Column catalogues of this module's lists: key, label, default, required.
    column_catalogues: Sequence[ColumnCatalogueSpec] = field(default_factory=tuple)
    # Lists and figures this module declares once: `dotmac_kernel.lists`.
    # Validated at start-up by `create_app`; both optional.
    lists: Sequence[ListSpec] = field(default_factory=tuple)
    figures: Sequence[FigureSpec] = field(default_factory=tuple)
    # What can be exported and reported on, each under this module's code:
    # `dotmac_kernel.datasets`. Read back with `installed_datasets()`.
    datasets: Sequence[Dataset] = field(default_factory=tuple)
    # Files outside parties take, and which data feeds each. Checked together
    # at start-up.
    file_kinds: Sequence[FileKind] = field(default_factory=tuple)
    file_feeds: Sequence[FileFeed] = field(default_factory=tuple)
    # Fields on a data object of this module or of one it depends on, there
    # while this module is loaded (`dataset_query.AddedFields`).
    added_fields: Sequence[AddedFields] = field(default_factory=tuple)
    # What of this module's records a person may name on a record of their own,
    # without the right to read them: ``Partner("module.kind", names)`` where
    # ``names(db, tenant_id, person_id, ids=())`` gives ``(id, name)`` of theirs.
    own_choices: Sequence[Any] = field(default_factory=tuple)
    # What choosing a record in a form says about it: `choice_says.ChoiceSays`.
    choice_says: Sequence[Any] = field(default_factory=tuple)
    # Public, read-only routes (GET/HEAD, exact paths) open before sign-in; the
    # assembly opts in path by path. See `dotmac_kernel.public_routes`.
    public_routes: Sequence[PublicRouter] = field(default_factory=tuple)
    # Pages open without signing in that take a form or a parameter: what the
    # kernel applies to each. See `dotmac_kernel.open_pages`.
    open_pages: Sequence[OpenPage] = field(default_factory=tuple)
    #: Routes with no sign-in that answer only ok or not ok, each with its
    #: reason. Mounted by the monitoring set-up. See `dotmac_kernel.public_probes`.
    public_probes: Sequence[PublicProbe] = field(default_factory=tuple)
    #: Checks `/health/ready` requires while this module is enabled, such as the
    #: columns its sign-in reads.
    readiness_checks: Sequence[ReadinessCheck] = field(default_factory=tuple)
    #: Lines for the administrator's health page. See `dotmac_kernel.app_health`.
    health_sections: Sequence[HealthSection] = field(default_factory=tuple)
    # Records this module declares once, and the relations whose link it owns
    # (a reference it holds itself): `dotmac_kernel.records`. Validated at start-up.
    records: Sequence[RecordSpec] = field(default_factory=tuple)
    relations: Sequence[RelationSpec] = field(default_factory=tuple)
    #: Buttons on records of this module or of ones it reaches. The one way to
    #: put something on another module's page; a contribution to a module in
    #: ``works_with`` is a check or an object, never something shown.
    record_buttons: Sequence[RecordButton] = field(default_factory=tuple)
    # The `outbox_event_types` this module's OWN consumer claims (for example
    # its own relay runner). The application's event-handler relay refuses a
    # handler for them. Appended last to preserve positional constructors.
    claimed_event_types: Sequence[str] = field(default_factory=tuple)
    # Whole families the module's own consumer claims, e.g. one type per lane:
    # every type starting with a prefix is owned and claimed by this module.
    # A prefix lies under the module's code and ends with a dot.
    claimed_event_prefixes: Sequence[str] = field(default_factory=tuple)
    # On-demand tasks this module owns. Declaration only, like `jobs`.
    tasks: Sequence[TaskSpec] = field(default_factory=tuple)
    # Lists other modules may add to, what this module adds to theirs, and its
    # event consumers: `dotmac_kernel.contributions`.
    extension_points: Sequence[ExtensionPoint] = field(default_factory=tuple)
    contributions: Sequence[Contribution] = field(default_factory=tuple)
    event_handlers: Sequence[EventHandlerSpec] = field(default_factory=tuple)
    #: The signals this module calls its followers with (``"module.signal"``).
    #: A follower of a signal that is not declared would never be called.
    signals: Sequence[str] = field(default_factory=tuple)
    # Further named groups of this module's words: (code, words). Each group has
    # its own `<code>.words` setting row and its own entry on the Words page, so a
    # module that took over another's screens keeps the names a tenant saved.
    # A word listed here is owned by the group. Appended last, as above.
    word_sets: Sequence[tuple[str, Sequence[LocalizedText]]] = field(
        default_factory=tuple
    )

    # What an application gives up by installing this module on a plane, said
    # once when the application is composed with that plane selected.
    plane_notices: Sequence[tuple[ModulePlane, str]] = field(default_factory=tuple)

    #: Module codes used when they are there: what they add is left out while
    #: they are off. Never imported, never a database key; reached by
    #: contribution, event or command name only.
    works_with: Sequence[str] = field(default_factory=tuple)
    #: The commands of other modules that this module's actions run
    #: (``action(..., asks=)``); `module_manifest` collects them.
    asks: Sequence[str] = field(default_factory=tuple)
    #: ``{own command: (commands of other modules)}``: what may be run in that
    #: command's ``then`` for somebody without the other module's right, where
    #: that module agrees from its own rows (``Command.consequence``).
    consequences: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: Its records hold staff's pay: every one of its kinds is marked so
    #: (``doctype.never_outward``).
    holds_staff_money: bool = False
    #: This module is the books: an app that has it binds its ledger
    #: (``booking.bind_ledger``); an app without it keeps what is to be booked.
    keeps_books: bool = False
    #: The link manifests this module owns (`LinkRef`). Each is loaded where all
    #: it joins are in the application's list.
    links: Sequence[LinkRef] = field(default_factory=tuple)
    #: Set on a link only: the modules it connects. It runs exactly while all of
    #: them run, owns no table, is not offered on the Modules page and is
    #: needed by nothing.
    joins: Sequence[str] = field(default_factory=tuple)
    #: A link says what it does: names from `LINK_EFFECTS`, or ``"none"``.
    effects: Sequence[str] = field(default_factory=tuple)
    #: For a link with an effect: the yes/no setting, off at first, that its own
    #: code reads before doing it. The preview of switching on names it.
    switch: SettingSpec[bool] | None = None
    #: A link only: what works today that this connection takes over. Its switch
    #: then starts on. The links that may say so are a reviewed list.
    replaces: str = ""
    #: What this module does after something else happened, while it runs
    #: (`contributions.Follower`).
    followers: Sequence[Follower] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.code:
            raise ModuleRegistryError("module manifest requires a non-empty `code`")
        if self.code in RESERVED_MODULE_CODES:
            raise ModuleRegistryError(
                f"module code {self.code!r} is reserved for the kernel's own "
                "built-in surface"
            )
        if not self.version:
            raise ModuleRegistryError(
                f"module {self.code!r} requires a non-empty `version`"
            )
        if self.contract_version == _INFER_MODULE_CONTRACT_VERSION:
            object.__setattr__(
                self,
                "contract_version",
                1 if self.web_routers or self.nav else KERNEL_MODULE_CONTRACT_VERSION,
            )
        for name in (
            "dependencies",
            "tenant_dependencies",
            "api_routers",
            "web_routers",
            "nav",
            "web_surfaces",
            "capabilities",
            "permissions",
            "audit_actions",
            "outbox_event_types",
            "provisioning_participants",
            "charge_models",
            "obligation_sources",
            "status_vocabularies",
            "setting_domains",
            "setting_value_types",
            "scope_kinds",
            "tables",
            "platform_tables",
            "feature_flags",
            "requires",
            "tenant_requires",
            "platform_requires",
            "jobs",
            "runtime_requires",
            "settings_pages",
            "settings_groups",
            "words",
            "column_catalogues",
            "lists",
            "figures",
            "datasets",
            "file_kinds",
            "file_feeds",
            "added_fields",
            "own_choices",
            "choice_says",
            "public_routes",
            "open_pages",
            "public_probes",
            "readiness_checks",
            "health_sections",
            "records",
            "relations",
            "claimed_event_types",
            "claimed_event_prefixes",
            "tasks",
            "extension_points",
            "contributions",
            "event_handlers",
            "word_sets",
            "lock_order",
            "money_tables",
            "commands",
            "works_with",
            "asks",
            "repeat_rules",
            "record_buttons",
            "links",
            "joins",
            "effects",
            "followers",
            "signals",
        ):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        if self.still_open is not None:
            object.__setattr__(self, "still_open", tuple(self.still_open))
            # a mistyped name would be counted as nothing open
            named = {item.table for item in self.still_open}
            if stray := sorted(named - {*self.tables, *self.platform_tables}):
                raise ModuleRegistryError(
                    f"module {self.code!r}: still_open names no table of it: "
                    f"{', '.join(stray)}"
                )
        self._validate_link()
        if both := sorted(set(self.works_with) & {*self.dependencies, self.code}):
            raise ModuleRegistryError(
                f"module {self.code!r}: works_with {both} is itself or required"
            )
        reached = {*self.works_with, *self.dependencies, *self.joins}
        if stray := [a for a in self.asks if a.split(".", 1)[0] not in reached]:
            raise ModuleRegistryError(
                f"module {self.code!r}: asks {stray} of a module it neither "
                "depends on nor works with"
            )
        if stray := [s for s in self.signals if s.partition(".")[0] != self.code]:
            raise ModuleRegistryError(
                f"module {self.code!r}: {stray} is not a signal under its own code"
            )
        for follower in self.followers:
            owner, _, signal = follower.on.partition(".")
            if signal and owner not in (self.code, *reached):
                raise ModuleRegistryError(
                    f"module {self.code!r}: follows {follower.on!r} of a module it "
                    "neither depends on nor works with"
                )
        if stray := [
            one
            for one, then in self.consequences.items()
            if one not in self.commands
            or any(other.split(".", 1)[0] not in reached for other in then)
        ]:
            raise ModuleRegistryError(
                f"module {self.code!r}: consequences {stray} are not its own "
                "commands followed by ones of a module it reaches"
            )
        self._validate_money()
        self._validate_repeat_rules()
        unowned = sorted(set(self.claimed_event_types) - set(self.outbox_event_types))
        if unowned:
            raise ModuleRegistryError(
                f"module {self.code!r} claims event types it does not declare in "
                f"`outbox_event_types`: {', '.join(unowned)}"
            )
        for prefix in self.claimed_event_prefixes:
            if not (prefix.startswith(f"{self.code}.") and prefix.endswith(".")):
                raise ModuleRegistryError(
                    f"module {self.code!r} may claim only prefixes under its own "
                    f"code ending in a dot, got {prefix!r}"
                )
        self._validate_jobs()
        self._validate_tasks()
        self._validate_contribution_types()
        if self.web_surfaces and (self.web_routers or self.nav):
            raise ModuleRegistryError(
                f"module {self.code!r} declares both legacy and v2 web surfaces; "
                "use exactly one contract shape"
            )
        if self.contract_version < 2 and self.web_surfaces:
            raise ModuleRegistryError(
                f"module {self.code!r} uses module contract "
                f"{self.contract_version}; `web_surfaces` requires contract 2"
            )
        if self.contract_version >= 2 and (self.web_routers or self.nav):
            raise ModuleRegistryError(
                f"module {self.code!r} uses module contract "
                f"{self.contract_version}; contract 2 web UI must use "
                "`web_surfaces`, not legacy `web_routers`/`nav`"
            )
        object.__setattr__(
            self,
            "supported_plane_sets",
            tuple(tuple(planes) for planes in self.supported_plane_sets),
        )
        # Only the names' shape here: whether each is registered is asked when
        # the app is put together, so the order of imports doesn't matter.
        for names in (
            self.requires,
            self.tenant_requires,
            self.platform_requires,
            self.runtime_requires,
        ):
            _check_names_once(names)
        prerequisite_lists = {
            "requires": set(self.requires),
            "tenant_requires": set(self.tenant_requires),
            "platform_requires": set(self.platform_requires),
            "runtime_requires": set(self.runtime_requires),
        }
        overlap = {
            name
            for name in set().union(*prerequisite_lists.values())
            if sum(name in values for values in prerequisite_lists.values()) > 1
        }
        if overlap:
            raise ModuleRegistryError(
                f"module {self.code!r} declares {sorted(overlap)} in more than "
                "one prerequisite list — an effect is common, tenant-only, or "
                "platform-only, never two at once"
            )
        if self.tenant_requires and not self.tables:
            raise ModuleRegistryError(
                f"module {self.code!r} declares `tenant_requires` but owns no "
                "tenant tables — the list names what the TENANT PLANE needs, so "
                "a module without one has nothing to condition on"
            )
        if self.tenant_dependencies and not self.tables:
            raise ModuleRegistryError(
                f"module {self.code!r} declares `tenant_dependencies` but owns no "
                "tenant tables"
            )
        if set(self.tenant_dependencies) & set(self.dependencies):
            raise ModuleRegistryError(
                f"module {self.code!r} names a dependency for every plane and for "
                "the tenant plane alone"
            )
        if self.platform_requires and not self.platform_tables:
            raise ModuleRegistryError(
                f"module {self.code!r} declares `platform_requires` but owns no "
                "platform tables — the list names what the PLATFORM PLANE needs"
            )
        if (
            self.requires or self.tenant_requires or self.platform_requires
        ) and self.migration_prefix is None:
            raise ModuleRegistryError(
                f"module {self.code!r} declares migration prerequisites but owns "
                "no lineage — `requires` orders migrations, so a module with no "
                "migrations has nothing to order"
            )
        if self.runtime_requires and (
            self.short_code is not None
            or self.migration_prefix is not None
            or self.migration_branch is not None
            or self.tables
            or self.platform_tables
        ):
            raise ModuleRegistryError(
                f"module {self.code!r} declares `runtime_requires` but is "
                "stateful (it owns a lineage, schema or tables) — "
                "`runtime_requires` is legal only on a stateless module. A "
                "stateful module declares `requires` and verifies the effect "
                "in a migration"
            )
        try:
            supported = _supported_plane_sets(self)
        except ModulePlaneSelectionError as exc:
            raise ModuleRegistryError(f"module {self.code!r}: {exc}") from exc
        declared = frozenset(declared_planes(self))
        if self.supported_plane_sets:
            if len(set(supported)) != len(supported):
                raise ModuleRegistryError(
                    f"module {self.code!r} repeats a supported plane set"
                )
            for planes in supported:
                if not frozenset(planes) <= declared:
                    raise ModuleRegistryError(
                        f"module {self.code!r} supports planes outside its table "
                        f"declaration: {[plane.value for plane in planes]}"
                    )
            if tuple(sorted(declared, key=lambda plane: plane.value)) not in supported:
                raise ModuleRegistryError(
                    f"module {self.code!r} must retain its full declared plane set "
                    "as a supported installation"
                )
            object.__setattr__(self, "supported_plane_sets", supported)
        self._validate_namespace()
        self._validate_database_catalog()
        # Last: what a kind with steps and no money gets from its definition.
        from dotmac_kernel.record_defaults import declare

        declare(self)

    def _validate_link(self) -> None:
        if not self.joins:
            if self.effects or self.switch is not None or self.replaces:
                raise ModuleRegistryError(
                    f"module {self.code!r}: only a link says effects and a switch"
                )
            return
        refused = [
            name
            for name in (
                "dependencies",
                "tenant_dependencies",
                "works_with",
                "links",
                "extension_points",
                "tables",
                "platform_tables",
                "money_tables",
                "keeps_money",
                "keeps_books",
                "short_code",
                "migration_prefix",
                "migration_branch",
                "stays_on",
                "requires",
                "tenant_requires",
                "platform_requires",
            )
            if getattr(self, name)
        ]
        if refused or not self.enabled_by_default:
            raise ModuleRegistryError(
                f"link {self.code!r} has no tables and no choice of its own: "
                f"{', '.join(refused) or 'enabled_by_default'}"
            )
        if len(set(self.joins)) != len(self.joins) or len(self.joins) < 2:
            raise ModuleRegistryError(f"link {self.code!r} joins two modules or more")
        if self.code in self.joins:
            raise ModuleRegistryError(f"link {self.code!r} joins itself")
        effects = set(self.effects)
        if not effects or effects - LINK_EFFECTS - {"none"}:
            raise ModuleRegistryError(
                f"link {self.code!r} says its effects: "
                f"{', '.join(sorted(LINK_EFFECTS))}, or 'none'"
            )
        if effects == {"none"}:
            if self.replaces:
                raise ModuleRegistryError(
                    f"link {self.code!r}: replaces is for a link with a switch"
                )
            return
        if "none" in effects or self.switch is None:
            raise ModuleRegistryError(
                f"link {self.code!r} {', '.join(sorted(effects))}: it names the "
                "setting that switches that on"
            )
        starts_on = bool(self.replaces.strip())
        if self.switch.value_type != "boolean" or self.switch.default is not starts_on:
            raise ModuleRegistryError(
                f"link {self.code!r}: the switch is a yes/no setting that starts "
                f"{'on' if starts_on else 'off'}"
            )
        self._hold_back()

    def _hold_back(self) -> None:
        """What the switch holds back. ``after_rollback`` and a platform job
        have no organisation whose setting could be read."""
        silent = [
            name
            for name, held in (
                *((f"a follower of {f.on!r}", f) for f in self.followers),
                *((h.name, h) for h in self.event_handlers),
                *((f"job {j.code!r}", j) for j in self.jobs),
                *(
                    (f"task {t.code!r}", t)
                    for t in self.tasks
                    if isinstance(t, TaskSpec)
                ),
            )
            if not held.even_off and not held.held_because.strip()
        ]
        if silent:
            raise ModuleRegistryError(
                f"link {self.code!r}: {', '.join(silent)}: say even_off (it ends "
                "or takes back) or held_because"
            )
        unreadable = [
            "an after_rollback follower"
            for f in self.followers
            if f.on == "after_rollback" and not f.even_off
        ] + [
            f"the platform job {j.code!r}"
            for j in self.jobs
            if j.plane == ModulePlane.PLATFORM and not j.even_off
        ]
        if unreadable:
            raise ModuleRegistryError(
                f"link {self.code!r}: {', '.join(unreadable)} can't read the "
                "switch; say even_off, or declare it otherwise"
            )
        for handler in self.event_handlers:
            if not handler.even_off:
                hold_handler(handler.name, self.switch)
        object.__setattr__(
            self,
            "tasks",
            tuple(
                t
                if not isinstance(t, TaskSpec) or t.even_off
                else replace(t, held_by=self.switch)
                for t in self.tasks
            ),
        )
        object.__setattr__(
            self,
            "jobs",
            tuple(
                j if j.even_off else replace(j, held_by=self.switch) for j in self.jobs
            ),
        )

    def _validate_repeat_rules(self) -> None:
        if not self.repeat_rules:
            return
        # The kernel's own repeat record is one of the rules a module may name.
        from dotmac_kernel import idempotency_models  # noqa: F401
        from dotmac_kernel.models import Base

        named = [command for command, _, _ in self.repeat_rules]
        if len(named) != len(set(named)) or set(named) - set(self.commands):
            raise ModuleRegistryError(
                f"module {self.code!r}: repeat_rules names each of its commands "
                "at most once"
            )
        for command, table, rule in self.repeat_rules:
            if not any(
                rule in _unique_rules(found)
                for found in Base.metadata.tables.values()
                if found.name == table
            ):
                raise ModuleRegistryError(
                    f"command {command!r}: table {table!r} has no unique rule {rule!r}"
                )

    def _validate_money(self) -> None:
        """A table without a status stops the start, for a money module."""
        from dotmac_kernel.record_defaults import default_names

        # A command given by a definition makes no module a money module.
        if not (self.money_tables or set(self.commands) - default_names(self)):
            return
        owned = {*self.tables, *self.platform_tables}
        stated = [item.table for item in self.money_tables]
        if unset := sorted(owned - set(stated)):
            raise ModuleRegistryError(
                f"module {self.code!r} handles money and states no status for: "
                f"{', '.join(unset)}"
            )
        if len(stated) != len(set(stated)) or set(stated) - owned:
            raise ModuleRegistryError(
                f"module {self.code!r} states a money status twice, or for a "
                "table it does not own"
            )
        platform = set(self.platform_tables)
        if tenantless := sorted(
            platform
            & {
                *self.lock_order,
                *(item.table for item in self.money_tables if item.status == "road"),
            }
        ):
            raise ModuleRegistryError(
                f"module {self.code!r}: {', '.join(tenantless)} is a platform table "
                "without tenant_id; the command road locks and reads by tenant, so "
                "it can be neither a road table nor in lock_order"
            )
        if set(self.lock_order) - owned or len(self.lock_order) != len(
            set(self.lock_order)
        ):
            raise ModuleRegistryError(
                f"module {self.code!r}: lock_order names each of its tables once"
            )

    def _validate_jobs(self) -> None:
        if not self.jobs:
            return
        if self.contract_version < 2:
            raise ModuleRegistryError(
                f"module {self.code!r} uses module contract "
                f"{self.contract_version}; `jobs` requires contract 2"
            )
        seen: set[str] = set()
        for job in self.jobs:
            if not isinstance(job, JobSpec):
                raise ModuleRegistryError(
                    f"module {self.code!r} `jobs` entries must be JobSpec, "
                    f"got {type(job).__name__}"
                )
            if job.code in seen:
                raise ModuleRegistryError(
                    f"module {self.code!r} declares job {job.code!r} twice"
                )
            seen.add(job.code)
            declared = declared_planes(self)
            if (
                job.plane == ModulePlane.PLATFORM
                and ModulePlane.PLATFORM not in declared
            ):
                raise ModuleRegistryError(
                    f"module {self.code!r} job {job.code!r} runs on the PLATFORM "
                    "plane but the module declares no platform_tables"
                )
            if (
                job.plane == ModulePlane.TENANT
                and declared
                and ModulePlane.TENANT not in declared
            ):
                raise ModuleRegistryError(
                    f"module {self.code!r} job {job.code!r} runs on the TENANT "
                    "plane but the module owns only platform tables"
                )

    def _validate_contribution_types(self) -> None:
        for name, kind in (
            ("extension_points", ExtensionPoint),
            ("contributions", Contribution),
            ("event_handlers", EventHandlerSpec),
        ):
            for item in getattr(self, name):
                if not isinstance(item, kind):
                    raise ModuleRegistryError(
                        f"module {self.code!r} `{name}` entries must be "
                        f"{kind.__name__}, got {type(item).__name__}"
                    )

    def _validate_tasks(self) -> None:
        if not self.tasks:
            return
        if self.contract_version < 2:
            raise ModuleRegistryError(
                f"module {self.code!r} uses module contract "
                f"{self.contract_version}; `tasks` requires contract 2"
            )
        declared = declared_planes(self)
        if declared and ModulePlane.TENANT not in declared:
            raise ModuleRegistryError(
                f"module {self.code!r} declares tasks, which run on the TENANT "
                "plane, but owns only platform tables"
            )
        seen: set[str] = set()
        for task in self.tasks:
            if not isinstance(task, TaskSpec):
                raise ModuleRegistryError(
                    f"module {self.code!r} `tasks` entries must be TaskSpec, "
                    f"got {type(task).__name__}"
                )
            if task.code in seen:
                raise ModuleRegistryError(
                    f"module {self.code!r} declares task {task.code!r} twice"
                )
            seen.add(task.code)
        by_code = {task.code: task for task in self.tasks}
        for task in self.tasks:
            if task.on_failed is not None:
                self._validate_on_failed(task, by_code.get(task.on_failed))

    def _validate_on_failed(self, task: TaskSpec, target: TaskSpec | None) -> None:
        name = f"module {self.code!r} task {task.code!r} on_failed {task.on_failed!r}"
        if target is None:
            raise ModuleRegistryError(f"{name} is not a task of this module")
        if target.on_failed is not None:
            raise ModuleRegistryError(f"{name} has an on_failed of its own")
        if target.args_model is not RunFailed:
            raise ModuleRegistryError(f"{name} must take RunFailed as its args_model")
        if not target.safe_to_repeat:
            raise ModuleRegistryError(f"{name} must be safe to repeat")
        # Nothing follows a signal that fails or is cancelled, so neither may
        # happen lightly.
        if Exception not in target.retry_on or target.max_attempts < 2:
            raise ModuleRegistryError(
                f"{name} must retry any failure: retry_on=(Exception,)"
            )
        if target.cancel != "owner":
            raise ModuleRegistryError(f"{name} must declare cancel='owner'")
        # The key is filled in the save that ends the run: it must stay short.
        if "{args" in (target.concurrency_key or ""):
            raise ModuleRegistryError(f"{name} cannot key on the failed run's args")

    def _validate_namespace(self) -> None:
        """Stateful and stateless are the only two coherent shapes (D1).

        A module either declares a full database identity (short code AND
        migration prefix, from one ledger row) or none of it. A half-declared
        module — tables with no schema, a prefix with no namespace — would
        write into `public`, which is exactly the compatibility namespace D1
        closes to installable modules.
        """
        stateful_signals = (
            self.short_code is not None,
            self.migration_prefix is not None,
            bool(self.tables),
            bool(self.platform_tables),
        )
        if not any(stateful_signals):
            if self.migration_branch is not None:
                raise ModuleRegistryError(
                    f"module {self.code!r} declares a migration branch but no "
                    "database namespace — a stateless module owns no lineage"
                )
            return
        if self.short_code is None:
            raise ModuleRegistryError(
                f"module {self.code!r} declares migration/table state but no "
                f"`short_code`, so its tables would land in {HOST_SCHEMA!r} — "
                "the compatibility namespace, which is not available to "
                "installable modules (ADR-0006 D1)"
            )
        if self.migration_prefix is None:
            raise ModuleRegistryError(
                f"module {self.code!r} owns schema {self.db_schema!r} but "
                "declares no `migration_prefix` — a stateful module needs a "
                "lineage of its own"
            )
        validate_short_code(self.short_code)
        validate_migration_prefix(self.migration_prefix)
        validate_branch_label(self.migration_branch or self.code)
        seen: set[str] = set()
        for table in self.tables:
            if table in seen:
                raise ModuleRegistryError(
                    f"module {self.code!r} declares table {table!r} twice"
                )
            seen.add(table)
        # A table belongs to exactly ONE plane. Declaring it in both would ask
        # the live-catalog gate to hold it to two opposite contracts at once —
        # tenant-scoped WITH forced RLS and platform-scoped WITHOUT it — and
        # whichever branch ran second would decide, silently. ADR-0023.
        for table in self.platform_tables:
            if table in seen:
                raise ModuleRegistryError(
                    f"module {self.code!r} declares table {table!r} in BOTH the "
                    "tenant and platform planes — a table has one plane, and "
                    "the two are held to opposite isolation contracts "
                    "(ADR-0023)"
                )
            seen.add(table)

    def _validate_database_catalog(self) -> None:
        """Keep structural facts subordinate to the existing table owner.

        Older manifests omit the contribution and continue to load. A product
        may publish a *complete* database snapshot only after every installed
        stateful manifest supplies one; that completeness refusal belongs to
        ``ProductDatabaseCatalogSnapshot.from_assembly``.
        """

        contribution = self.database_catalog
        if contribution is None:
            return
        if not isinstance(contribution, ModuleDatabaseCatalogContributionV1):
            raise ModuleRegistryError(
                f"module {self.code!r} database_catalog must be a "
                "ModuleDatabaseCatalogContributionV1"
            )
        if not self.is_stateful or self.db_schema is None:
            raise ModuleRegistryError(
                f"stateless module {self.code!r} cannot contribute database structure"
            )
        migration_owner = self.migration_owner()
        if (
            migration_owner is None
            or migration_owner.revision_pattern().fullmatch(contribution.lineage_head)
            is None
        ):
            raise ModuleRegistryError(
                f"module {self.code!r} database_catalog lineage head "
                f"{contribution.lineage_head!r} does not belong to its "
                f"{self.migration_prefix!r} migration lineage"
            )
        expected = frozenset((*self.tables, *self.platform_tables))
        actual = frozenset(table.name for table in contribution.tables)
        if actual != expected:
            raise ModuleRegistryError(
                f"module {self.code!r} database_catalog must reference exactly its "
                f"existing table declarations; missing={sorted(expected - actual)}, "
                f"unknown={sorted(actual - expected)}"
            )

    # ── D1 derived views ────────────────────────────────────────────────────

    @property
    def db_schema(self) -> str | None:
        """The module's immutable Postgres schema, or `None` if stateless.

        Derived, read-only, and built only by `namespaces.module_schema` — the
        `mod_` form is structural, not a convention a manifest can opt out of.
        """
        return None if self.short_code is None else module_schema(self.short_code)

    @property
    def is_stateful(self) -> bool:
        """True when this module owns a database namespace."""
        return self.short_code is not None

    def migration_owner(self) -> MigrationOwner | None:
        """This module's migration-lineage owner, or `None` if stateless.

        Declaration only — `NamespaceRegistry.from_manifests` is what checks it
        against the immutable ledger allocation.
        """
        if self.short_code is None or self.migration_prefix is None:
            return None
        return MigrationOwner(
            owner=self.code,
            prefix=self.migration_prefix,
            branch_label=self.migration_branch or self.code,
            db_schema=module_schema(self.short_code),
        )

    # ── Compatibility aliases ───────────────────────────────────────────────
    # Read-only views under the `FeatureManifest` names, so every existing
    # manifest consumer accepts a `ModuleManifest` unchanged. They are
    # properties (not fields) precisely so there is exactly one stored value per
    # concept and the two names can never drift apart.

    @property
    def name(self) -> str:
        """`FeatureManifest.name` alias for `code`."""
        return self.code

    @property
    def routers(self) -> Sequence[APIRouter]:
        """`FeatureManifest.routers` alias for `api_routers`."""
        return self.api_routers

    @classmethod
    def from_feature(
        cls,
        manifest: FeatureManifest,
        *,
        version: str = UNVERSIONED,
        contract_version: int | None = None,
        dependencies: Sequence[str] = (),
        short_code: str | None = None,
        migration_prefix: str | None = None,
        migration_branch: str | None = None,
        tables: Sequence[str] = (),
        platform_tables: Sequence[str] = (),
    ) -> ModuleManifest:
        """Adapt a `FeatureManifest` into a `ModuleManifest`.

        The keyword arguments exist so an assembly can enrich a feature it has
        not yet migrated (pin a real version, declare its edges) without
        rewriting the feature package. Defaults preserve today's meaning
        exactly: no declared version, no dependencies, and — for D1 — no
        database namespace, which is correct for a host-assembly feature: its
        tables live in the `public` compatibility namespace, owned by the
        `assembly` migration owner, not by the feature.
        """
        selected_contract = contract_version
        if selected_contract is None:
            selected_contract = (
                1
                if manifest.web_routers or manifest.nav
                else KERNEL_MODULE_CONTRACT_VERSION
            )
        return cls(
            code=manifest.name,
            version=version,
            contract_version=selected_contract,
            dependencies=dependencies,
            short_code=short_code,
            migration_prefix=migration_prefix,
            migration_branch=migration_branch,
            tables=tables,
            platform_tables=platform_tables,
            api_routers=manifest.routers,
            links=manifest.links,
            job_package=manifest.job_package,
            web_routers=manifest.web_routers,
            nav=manifest.nav,
            capabilities=manifest.capabilities,
            feature_flags=manifest.feature_flags,
            permissions=manifest.permissions,
            audit_actions=manifest.audit_actions,
            outbox_event_types=manifest.outbox_event_types,
            provisioning_participants=manifest.provisioning_participants,
            charge_models=manifest.charge_models,
            obligation_sources=manifest.obligation_sources,
            setting_domains=manifest.setting_domains,
            setting_value_types=manifest.setting_value_types,
            scope_kinds=manifest.scope_kinds,
            core=manifest.core,
            enabled_by_default=manifest.enabled_by_default,
            stays_on=manifest.stays_on,
            seed=manifest.seed,
        )


# Anywhere the kernel walks "the assembly's modules", either shape is accepted:
# a not-yet-migrated `FeatureManifest` or a full `ModuleManifest`.
AnyManifest = FeatureManifest | ModuleManifest


@dataclass(frozen=True, slots=True)
class ModuleInventoryEntry:
    """One row of the installed-module inventory reported to health/diagnostics.

    `enabled` is deployment state (this deployment's `disabled` set +
    `enabled_by_default`); everything else is what the installed code declares.
    """

    code: str
    version: str
    contract_version: int
    dependencies: tuple[str, ...]
    core: bool
    enabled: bool
    # D1: the module's Postgres schema (`None` = stateless), and the branch
    # label its `alembic_version` rows carry. Reported so an operator can
    # explain any row in the composed version table from the inventory alone.
    db_schema: str | None = None
    migration_branch: str | None = None

    def as_dict(self) -> dict[str, object]:
        """JSON-safe row — the shape a diagnostics payload embeds."""
        return {
            "code": self.code,
            "version": self.version,
            "contract_version": self.contract_version,
            "dependencies": list(self.dependencies),
            "core": self.core,
            "enabled": self.enabled,
            "db_schema": self.db_schema,
            "migration_branch": self.migration_branch,
        }


def _held_time(manifest: ModuleManifest, job: JobSpec) -> JobSpec:
    """A job of a module that holds money or stock keeps the time it declares,
    until it says in which hours it may be moved (``change_hours``)."""
    if job.change_hours is not None:
        return job
    if any(t.kind in ("money", "quantity") for t in manifest.money_tables):
        return replace(job, pausable=False)
    return job


class ModuleRegistry:
    """The validated set of installed modules, in deterministic startup order.

    Construction is validation: a registry that exists is a module set that
    passed every check (unique codes, supported contract versions, satisfied
    dependencies, acyclic, coherent database namespaces). Module failures raise
    a `ModuleRegistryError` subclass; namespace failures raise a
    `dotmac_kernel.namespaces.NamespaceError` subclass — fail closed either
    way, never a partially-loaded deployment.

    D1 (ADR-0006): this registry is also where a module's database namespace
    and migration prefix are ASSIGNED. It builds a `NamespaceRegistry` from the
    installed manifests plus the kernel's immutable allocation ledger, so a
    module that invented, re-pointed, or contested a namespace cannot be
    registered at all.
    """

    __slots__ = (
        "_by_code",
        "_contributions",
        "_namespaces",
        "_order",
        "left_out_links",
    )

    def __init__(
        self,
        manifests: Iterable[AnyManifest],
        *,
        supported_contract_versions: Set[int] = SUPPORTED_MODULE_CONTRACT_VERSIONS,
    ) -> None:
        declared = [
            m if isinstance(m, ModuleManifest) else ModuleManifest.from_feature(m)
            for m in manifests
        ]
        declared = self._with_links(declared)
        #: ``(joined modules, those of them not listed)`` of each link left out.
        self.left_out_links = self._left_out(declared)
        for joins, missing in self.left_out_links:
            _LOG.info(
                "link of %s left out: %s not installed",
                " and ".join(joins),
                ", ".join(missing),
            )
        self._check_unique_codes(declared)
        self._check_contract_versions(declared, supported_contract_versions)
        self._check_dependencies_installed(declared)
        self._check_prerequisites(declared)
        self._check_job_handlers(declared)
        self._check_lock_ranks(declared)
        self._namespaces: NamespaceRegistry = NamespaceRegistry.from_manifests(declared)
        self._order: tuple[ModuleManifest, ...] = self._topological_order(declared)
        self._by_code: dict[str, ModuleManifest] = {m.code: m for m in self._order}
        try:
            self._contributions = ContributionRegistry(self._order)
        except ContributionError as exc:
            raise ModuleRegistryError(str(exc)) from exc
        self._check_event_handlers(self._order)
        self._check_asked(self._order)
        self._check_needed_modules(self._order)
        from dotmac_kernel.command_guard import close_to_rules

        close_to_rules(self._order)
        if any(manifest.money_tables for manifest in self._order):
            # Only then: the guard is a hook on every engine.
            from dotmac_kernel.command_guard import guard

            guard(self._order)

    # ── Validation ──────────────────────────────────────────────────────────

    @staticmethod
    def _left_out(
        declared: Sequence[ModuleManifest],
    ) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
        listed = {m.code for m in declared if not m.joins}
        return tuple(
            dict.fromkeys(
                (ref.joins, missing)
                for owner in declared
                for ref in owner.links
                if (missing := tuple(sorted(set(ref.joins) - listed)))
            )
        )

    @staticmethod
    def _with_links(declared: list[ModuleManifest]) -> list[ModuleManifest]:
        """The listed manifests and, of the links they own, those whose modules
        are all listed. One whose module isn't is not even imported."""
        listed = {m.code for m in declared if not m.joins}
        found = list(declared)
        for owner in declared:
            package = owner.job_package or f"dotmac_{owner.code}"
            for ref in owner.links:
                if owner.code not in ref.joins:
                    raise ModuleRegistryError(
                        f"module {owner.code!r} owns a link it is not part of: "
                        f"{ref.target!r}"
                    )
                if not set(ref.joins) <= listed:
                    continue
                name, _, attribute = ref.target.partition(":")
                if not name.startswith(f"{package}."):
                    raise ModuleRegistryError(
                        f"link {ref.target!r} is not a file of {owner.code!r}"
                    )
                try:
                    link = getattr(importlib.import_module(name), attribute)
                except (ImportError, AttributeError) as exc:
                    raise ModuleRegistryError(
                        f"link {ref.target!r} can't be loaded: {exc}"
                    ) from exc
                if not isinstance(link, ModuleManifest) or set(link.joins) != set(
                    ref.joins
                ):
                    raise ModuleRegistryError(
                        f"link {ref.target!r} does not join {sorted(ref.joins)}"
                    )
                if link not in found:
                    found.append(link)
        for link in found:
            if missing := sorted(set(link.joins) - listed):
                raise MissingModuleDependencyError(
                    f"link {link.code!r} joins modules that are not listed: "
                    f"{', '.join(missing)}"
                )
        return found

    @staticmethod
    def _check_prerequisites(manifests: Sequence[ModuleManifest]) -> None:
        for manifest in manifests:
            validate_prerequisites(manifest.requires)
            validate_prerequisites(manifest.tenant_requires)
            validate_prerequisites(manifest.platform_requires)
            validate_prerequisites(manifest.runtime_requires)

    @staticmethod
    def _check_lock_ranks(manifests: Sequence[ModuleManifest]) -> None:
        """A module with commands says where its rows come when several modules'
        are locked together: its own ledger row, app-owned modules too."""
        ranked = {
            owner.owner
            for owner in MIGRATION_OWNER_LEDGER
            if owner.lock_rank is not None
        }
        from dotmac_kernel.record_defaults import default_names

        # A definition's own actions are ordered by parents and links.
        if missing := sorted(
            m.code
            for m in manifests
            if set(m.commands) - default_names(m) and m.code not in ranked
        ):
            raise ModuleRegistryError(
                f"module(s) {', '.join(missing)} declare commands and have no lock "
                "rank: give each one's row in "
                "dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER one"
            )

    @staticmethod
    def _check_unique_codes(manifests: Sequence[ModuleManifest]) -> None:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for manifest in manifests:
            if manifest.code in seen:
                duplicates.add(manifest.code)
            seen.add(manifest.code)
        if duplicates:
            listed = ", ".join(repr(code) for code in sorted(duplicates))
            raise DuplicateModuleError(
                f"module code(s) declared by more than one manifest: {listed} — "
                "a module code has exactly one owning manifest"
            )

    @staticmethod
    def _check_contract_versions(
        manifests: Sequence[ModuleManifest], supported: Set[int]
    ) -> None:
        bad = sorted(
            (m.code, m.contract_version)
            for m in manifests
            if m.contract_version not in supported
        )
        if bad:
            listed = ", ".join(f"{code!r} (contract v{ver})" for code, ver in bad)
            supported_listed = ", ".join(str(v) for v in sorted(supported))
            raise ModuleContractVersionError(
                f"module(s) built against an unsupported manifest contract: "
                f"{listed}; this kernel supports contract version(s) "
                f"{supported_listed}"
            )

    @staticmethod
    def _check_dependencies_installed(manifests: Sequence[ModuleManifest]) -> None:
        installed = {m.code for m in manifests}
        missing = sorted(
            (m.code, dep)
            for m in manifests
            for dep in m.dependencies
            if dep not in installed
        )
        if missing:
            listed = ", ".join(f"{code!r} -> {dep!r}" for code, dep in missing)
            raise MissingModuleDependencyError(
                f"module dependency not installed: {listed}"
            )

    @staticmethod
    def _check_job_handlers(manifests: Sequence[ModuleManifest]) -> None:
        """Every declared job handler must import, be a plain synchronous
        function, accept the contract signature, and live in the declaring
        module's own package (``dotmac_<code>`` unless ``job_package`` says
        otherwise), so a typo or a cross-module import fails the start, not the
        first due run. A ``job_package`` is itself checked: it may not be the
        kernel, nor a ``dotmac_*`` package other than the module's own
        ``dotmac_<code>``, nor another manifest's effective ``dotmac_*`` package."""
        effective = {
            manifest.code: manifest.job_package or f"dotmac_{manifest.code}"
            for manifest in manifests
            if not manifest.joins
        }
        for manifest in manifests:
            expected = manifest.job_package or f"dotmac_{manifest.code}"
            declared = manifest.job_package
            # A link lives in the package of one of the modules it joins.
            if manifest.joins and declared in {effective[c] for c in manifest.joins}:
                expected = declared
            elif declared is not None and (
                declared == "dotmac_kernel"
                or (
                    declared.startswith("dotmac_")
                    and (
                        declared != f"dotmac_{manifest.code}"
                        or any(
                            code != manifest.code and package == declared
                            for code, package in effective.items()
                        )
                    )
                )
            ):
                raise ModuleRegistryError(
                    f"module {manifest.code!r}: job_package {declared!r} belongs "
                    "to the kernel or to another module"
                )
            declarations: list[tuple[str, JobSpec | TaskSpec]] = [
                *(("job", job) for job in manifest.jobs),
                *(("task", task) for task in manifest.tasks),
            ]
            for kind, declaration in declarations:
                try:
                    if isinstance(declaration, TaskSpec):
                        resolve_task_handler(declaration)
                    else:
                        resolve_job_handler(declaration)
                except JobSpecError as exc:
                    raise ModuleRegistryError(
                        f"module {manifest.code!r}: {exc}"
                    ) from exc
                package = handler_package(declaration.handler)
                if package != expected:
                    raise ModuleRegistryError(
                        f"module {manifest.code!r}: {kind} {declaration.code!r} "
                        f"handler {declaration.handler!r} is in package "
                        f"{package!r}, expected "
                        f"{expected!r} (set `job_package` only if the module's "
                        "package does not follow `dotmac_<code>`)"
                    )

    @staticmethod
    def _topological_order(
        manifests: Sequence[ModuleManifest],
    ) -> tuple[ModuleManifest, ...]:
        """Dependencies first, declaration order as the tiebreak (see module
        docstring). Repeatedly emits the EARLIEST-DECLARED manifest whose
        dependencies are all already emitted; if none qualifies, what remains
        contains a cycle."""
        remaining = list(manifests)
        installed = {m.code for m in manifests}
        emitted: set[str] = set()
        order: list[ModuleManifest] = []
        while remaining:
            for index, manifest in enumerate(remaining):
                after = (
                    *manifest.dependencies,
                    *(d for d in manifest.tenant_dependencies if d in installed),
                    *manifest.joins,
                )
                if all(dep in emitted for dep in after):
                    order.append(manifest)
                    emitted.add(manifest.code)
                    del remaining[index]
                    break
            else:
                cycle = ModuleRegistry._find_cycle(remaining)
                raise ModuleDependencyCycleError(
                    "module dependency cycle: " + " -> ".join(cycle)
                )
        return tuple(order)

    @staticmethod
    def _find_cycle(manifests: Sequence[ModuleManifest]) -> list[str]:
        """One concrete cycle among `manifests`, as a closed path
        (`a -> b -> a`) — a diagnosable message beats "there is a cycle".

        Deterministic: nodes are visited in declaration order and each node's
        edges in declared order, so the same graph always names the same cycle.
        """
        deps = {m.code: (*m.dependencies, *m.tenant_dependencies) for m in manifests}
        path: list[str] = []
        on_path: set[str] = set()
        settled: set[str] = set()

        def walk(code: str) -> list[str] | None:
            if code in on_path:
                return [*path[path.index(code) :], code]
            if code in settled or code not in deps:
                return None
            path.append(code)
            on_path.add(code)
            for dep in deps[code]:
                found = walk(dep)
                if found is not None:
                    return found
            path.pop()
            on_path.discard(code)
            settled.add(code)
            return None

        for manifest in manifests:
            found = walk(manifest.code)
            if found is not None:
                return found
        # Unreachable: `_topological_order` only calls this when it is stuck,
        # which means a cycle exists among `manifests`.
        raise ModuleDependencyCycleError(
            "module dependency cycle among: "
            + ", ".join(sorted(m.code for m in manifests))
        )

    # ── Reading the registry ────────────────────────────────────────────────

    def startup_order(self) -> tuple[ModuleManifest, ...]:
        """Every INSTALLED module, dependencies first (see module docstring)."""
        return self._order

    def namespaces(self) -> NamespaceRegistry:
        """The validated D1 namespace/migration-owner composition for this
        module set — what the composed migration gate and the post-migration
        live-catalog gate both read."""
        return self._namespaces

    def codes(self) -> frozenset[str]:
        """Every installed module code."""
        return frozenset(self._by_code)

    def get(self, code: str) -> ModuleManifest:
        try:
            return self._by_code[code]
        except KeyError as exc:
            raise UnknownModuleError(f"module {code!r} is not installed") from exc

    def is_installed(self, code: str) -> bool:
        return code in self._by_code

    @property
    def contributions(self) -> ContributionRegistry:
        return self._contributions

    def event_handlers(
        self, disabled: Set[str] = frozenset()
    ) -> tuple[tuple[str, EventHandlerSpec], ...]:
        """`(module code, spec)` for every handler of an enabled module, and the
        ``even_off`` ones of a module switched off."""
        from dotmac_kernel.module_choice import still_owes

        enabled = self.enabled_codes(disabled)
        return tuple(
            (m.code, spec)
            for m in self._order
            for spec in m.event_handlers
            if m.code in enabled or (spec.even_off and still_owes(m))
        )

    @staticmethod
    def _check_needed_modules(manifests: Sequence[ModuleManifest]) -> None:
        """An action or section that is there only with another module names one
        its owner knows of, so a typing mistake can't remove it unsaid."""
        for manifest in manifests:
            known = {
                *manifest.works_with,
                *manifest.dependencies,
                *manifest.tenant_dependencies,
                *manifest.joins,
                *(code for link in manifest.links for code in link.joins),
            }
            named = [a for spec in manifest.lists for a in spec.actions]
            # the History section every defined kind has is the kernel's own, so
            # no module is asked to know of it; what a module names still is
            named += [
                s
                for spec in manifest.records
                for s in spec.sections
                if (getattr(s, "key", ""), getattr(s, "needs_module", ""))
                != ("trail", "audit_history")
            ]
            for part in named:
                needed = getattr(part, "needs_module", "")
                if needed and needed not in known:
                    raise ModuleRegistryError(
                        f"module {manifest.code!r}: needs_module {needed!r} is not "
                        "a module it works with, needs or links"
                    )

    @staticmethod
    def _check_asked(manifests: Sequence[ModuleManifest]) -> None:
        """A command another module's action asks for is one its owner has."""
        installed = {m.code: m for m in manifests}
        for manifest in manifests:
            for asked in getattr(manifest, "asks", ()):
                owner = installed.get(asked.split(".", 1)[0])
                # a create is the kind's own form, not a named command; the
                # action's check refuses a kind without one
                if asked.endswith(".create"):
                    continue
                if owner is not None and asked not in owner.commands:
                    raise ModuleRegistryError(
                        f"module {manifest.code!r} asks {asked!r}, which "
                        f"{owner.code!r} does not have"
                    )

    @staticmethod
    def _check_event_handlers(manifests: Sequence[ModuleManifest]) -> None:
        """A handler listens to its own events or a dependency's, is its own
        module's function, and is named under the module's code."""
        if not any(m.event_handlers for m in manifests):
            return
        vocabulary = OutboxEventTypeRegistry.from_manifests(manifests)
        seen: set[tuple[str, str]] = set()
        for manifest in manifests:
            package = manifest.job_package or f"dotmac_{manifest.code}"
            for spec in manifest.event_handlers:
                where = f"module {manifest.code!r}: event handler {spec.name!r}"
                if not spec.name.startswith(f"{manifest.code}."):
                    raise ModuleRegistryError(
                        f"{where} must be named under the module's code"
                    )
                if (spec.event_type, spec.name) in seen:
                    raise ModuleRegistryError(f"{where} is declared twice")
                seen.add((spec.event_type, spec.name))
                if spec.event_type not in KERNEL_EVENT_TYPES:
                    owner = vocabulary.owner(spec.event_type)
                    works = (*manifest.works_with, *manifest.joins)
                    if owner is None and spec.event_type.split(".", 1)[0] in works:
                        owner = None  # its module is not installed: nothing comes
                    elif owner is None:
                        raise ModuleRegistryError(
                            f"{where}: no installed module declares {spec.event_type!r}"
                        )
                    if owner not in (
                        None,
                        manifest.code,
                        *manifest.dependencies,
                        *works,
                    ):
                        raise ModuleRegistryError(
                            f"{where} listens to {owner!r}, which the module does "
                            "not depend on"
                        )
                    claimant = vocabulary.claimant(spec.event_type)
                    if claimant is not None and owner is not None:
                        raise ModuleRegistryError(
                            f"{where}: {spec.event_type!r} is claimed by module "
                            f"{claimant!r}"
                        )
                jobs = {job.code for job in manifest.jobs}
                if spec.after_absence not in (
                    "",
                    "nothing",
                    *jobs,
                ) and not spec.after_absence.startswith("nothing: "):
                    raise ModuleRegistryError(
                        f"{where}: after_absence names a job of the module, "
                        "or 'nothing'"
                    )
                # Answering makes the job due: it may not pass the hours of a
                # job that moves money, nor act for a person.
                if any(
                    job.code == spec.after_absence
                    and (job.change_hours is not None or job.acts_for)
                    for job in manifest.jobs
                ):
                    raise ModuleRegistryError(
                        f"{where}: a catch-up job has no change_hours and acts "
                        "for nobody"
                    )
                if spec.task:
                    module_code, _, code = spec.task.partition(":")
                    if module_code != manifest.code or code not in {
                        task.code for task in manifest.tasks
                    }:
                        raise ModuleRegistryError(
                            f"{where}: {spec.task!r} is no task of the module"
                        )
                for path in (spec.handler, spec.dead_letter):
                    if not path:
                        continue
                    try:
                        resolve_declared_handler(
                            "event", spec.name, path, "(event, tenant_db)"
                        )
                    except JobSpecError as exc:
                        raise ModuleRegistryError(
                            f"module {manifest.code!r}: {exc}"
                        ) from exc
                    if handler_package(path) != package:
                        raise ModuleRegistryError(
                            f"{where} {path!r} is not in package {package!r}"
                        )

    def enabled_codes(self, disabled: Set[str] = frozenset()) -> frozenset[str]:
        """Installed AND deployment-enabled: not in `disabled`, and not opted out
        via `enabled_by_default=False`. This is the single definition of
        "enabled" the mount/seed/inventory paths all read."""
        return LoadedModules.of(self._order, disabled).codes

    def loaded(self, disabled: Set[str] = frozenset()) -> LoadedModules:
        """The one set of this deployment, refused as :meth:`enabled_order`
        refuses it. Its ``codes`` are what the start check takes."""
        self.enabled_order(disabled)
        return LoadedModules.of(self._order, disabled)

    def enabled_order(
        self, disabled: Set[str] = frozenset()
    ) -> tuple[ModuleManifest, ...]:
        """`startup_order()` filtered to the enabled modules.

        Fails closed when an enabled module depends on one that is NOT enabled:
        "dependencies satisfied" means the dependency is actually running, not
        merely present on disk. Disabling a module that something else needs is
        a deployment misconfiguration, and it must surface at startup rather
        than as a mystery 500 on the first request that crosses the edge.
        """
        enabled = self.enabled_codes(disabled)
        unsatisfied = sorted(
            (m.code, dep)
            for m in self._order
            if m.code in enabled
            for dep in m.dependencies
            if dep not in enabled
        )
        if unsatisfied:
            listed = ", ".join(f"{code!r} -> {dep!r}" for code, dep in unsatisfied)
            raise MissingModuleDependencyError(
                f"enabled module depends on a module that is not enabled: {listed}"
            )
        return tuple(m for m in self._order if m.code in enabled)

    def jobs(
        self,
        disabled: Set[str] = frozenset(),
        *,
        module_planes: Iterable[ModulePlaneSelection] | None = None,
    ) -> tuple[tuple[str, JobSpec], ...]:
        """`(module code, JobSpec)` for every job of an ENABLED module, in
        startup order then declaration order - what the job runner reads.

        Pass the assembly's ``module_planes`` so a job is returned only when its
        plane is one the assembly installs for that module (for example `files`
        installed tenant-only yields no platform job). Without it every declared
        plane is assumed installed.
        """
        from dotmac_kernel.module_choice import still_owes

        enabled = self.enabled_codes(disabled)
        selected: dict[str, frozenset[ModulePlane]] = {}
        if module_planes is not None:
            for selection in module_planes:
                selected[selection.module] = frozenset(
                    ModulePlane(plane) for plane in selection.planes
                )
        return tuple(
            (m.code, _held_time(m, job))
            for m in self._order
            for job in m.jobs
            if (m.code in enabled or (job.even_off and still_owes(m)))
            if m.code not in selected or ModulePlane(job.plane) in selected[m.code]
        )

    # ── Inventory (health / diagnostics) ────────────────────────────────────

    def inventory(
        self, disabled: Set[str] = frozenset()
    ) -> tuple[ModuleInventoryEntry, ...]:
        """The installed-module/version inventory, sorted by code.

        Sorted by CODE, not startup order, because this is a report a human or a
        monitor diffs across deployments — a stable row order makes two
        inventories comparable. `startup_order` is reported separately by
        `inventory_payload`.
        """
        enabled = self.enabled_codes(disabled)
        return tuple(
            ModuleInventoryEntry(
                code=m.code,
                version=m.version,
                contract_version=m.contract_version,
                dependencies=tuple(m.dependencies),
                core=m.core,
                enabled=m.code in enabled,
                db_schema=m.db_schema,
                migration_branch=(
                    (m.migration_branch or m.code) if m.is_stateful else None
                ),
            )
            for m in sorted(self._order, key=lambda m: m.code)
        )

    def inventory_payload(
        self, disabled: Set[str] = frozenset()
    ) -> Mapping[str, object]:
        """JSON-safe diagnostics payload: what is installed, at what version,
        which are enabled, and the order they start in.

        The kernel provides the CONTRACT, not an endpoint. Public `/health` is
        liveness only and deliberately discloses none of this; an authenticated
        platform diagnostics surface is the module control-plane's own step and
        composes this payload.
        """
        return {
            "kernel_contract_version": KERNEL_MODULE_CONTRACT_VERSION,
            "modules": [entry.as_dict() for entry in self.inventory(disabled)],
            "startup_order": [m.code for m in self.enabled_order(disabled)],
            # D1 item 5: `alembic_version` stays the migration truth, and this
            # is the attribution that makes its rows explainable — every branch
            # label in the composed version table maps to exactly one owner and
            # (for a module) one schema.
            "migration_owners": [
                {
                    "owner": owner.owner,
                    "prefix": owner.prefix,
                    "branch_label": owner.branch_label,
                    "db_schema": owner.db_schema,
                }
                for owner in sorted(self._namespaces.owners(), key=lambda o: o.owner)
            ],
        }


__all__ = [
    "KERNEL_MODULE_CONTRACT_VERSION",
    "SUPPORTED_MODULE_CONTRACT_VERSIONS",
    "UNVERSIONED",
    "OpenWork",
    "AnyManifest",
    "DuplicateModuleError",
    "LINK_EFFECTS",
    "LinkRef",
    "MissingModuleDependencyError",
    "ModuleContractVersionError",
    "ModuleDependencyCycleError",
    "ModuleInventoryEntry",
    "ModuleManifest",
    "ModuleRegistry",
    "ModuleRegistryError",
    "UnknownModuleError",
]

# dotmac-kernel — compatibility & public API

This document defines the **supported public surface** of `dotmac-kernel` and
the stability guarantees around it. The authoritative machine-readable manifest
is `dotmac_kernel.__init__` (`SUPPORTED_MODULES`, `INTERNAL_MODULES`, the
curated top-level `__all__`, and each supported module's own `__all__`); this
document is its prose companion. The governance test
`tests/architecture/test_kernel_public_surface.py` enforces that the reference
assembly imports only what is documented here.

The current kernel version is the `[tool.poetry] version` in this package's
`pyproject.toml` (pre-release `0.x` alphas; per-release notes in
`CHANGELOG.md`) — it is deliberately not repeated here, where it would drift.

## List pagination presentation

`dotmac_kernel.query.pagination_context(*, total, limit, offset)` is public and
pairs with `components/table_macros.html::table_pagination(request, pagination,
label="items", page_sizes=(10, 25, 50), hidden_fields=())`. Integers must satisfy
`total >= 0`, `limit >= 1`, `offset >= 0`; violations raise `ValueError`.

The returned dict contains `total`, `limit`, the unchanged requested `offset`,
`current_page`, `total_pages` (at least 1), `page_items` (integers with `None`
ellipses), `page_start`, `page_end`, `prev_offset`, `has_prev`, and `has_next`.
The helper does not run or clamp a query. At an offset outside a nonempty
collection, or a positive offset into an empty collection, the displayed range
is 0–0 and `current_page` is `None`: no page link is falsely marked active.
Navigation stays anchored at the last valid window; Previous returns directly
to `(total_pages - 1) * limit` for a nonempty stale offset and to zero for
an empty stale offset; valid pages use `max(offset - limit, 0)`. Empty offset zero retains `current_page == 1`.
Valid offsets preserve their existing ranges and page windows.

The macro preserves URL query parameters, uses `prev_offset` for Previous,
and resets offset to zero on its page-size GET form. `hidden_fields` supplies
filters for that form. Assemblies provide the `table-pagination*`,
`pagination-*`, and `rows-per-page` styling and Kernel `components.js` delegated
submission behavior. The older `pagination(page, total_pages, base_url)` macro
is unchanged. Source, deliberate departures and outstanding consumer retirement
gates are recorded in [the UI inventory](../../docs/inventories/ui-build-once-20261110.md).

## Render-local product filters

`dotmac_kernel.templating.render(request, name, context=None, *,
status_code=200, filters=None)` accepts an optional
`Mapping[str, Callable[..., Any]]`. It snapshots the mapping before rendering.
Names must be nonempty dot-separated identifiers; values must be callable.
A non-mapping or noncallable value raises `TypeError`; an invalid name or a
collision with any canonical filter, including Jinja builtins and Kernel's
`local_datetime`/`local_date`, raises `ValueError` before template rendering.
A failed validation does not install any filters.

None/empty mappings follow the existing canonical path. Nonempty mappings apply
only to that response and its includes/imports/macros through an ephemeral
same-owner environment overlay, with copied filter/global dictionaries and no
bytecode cache. The canonical loader, autoescape, context processors, request,
CSRF, branding/surface enrichment, status and TemplateResponse metadata remain
in force. Caller filter functions retain their own behavior and state; Kernel
does not copy callables or make them safe to execute untrusted code.

The private `templates` singleton and `static_asset_url` Python helper remain
unsupported product imports. Products pass filter callables through `render`
and product context through its existing `context` argument. This extension
adds no getter or persistent environment. `compose_templates` remains one
process-global composition, with the last composition winning; render-local
filters do not isolate different applications' concurrent loader compositions.
This extension is unpublished and awaits hosted and installed-artifact
qualification; [the source inventory](../../docs/inventories/ui-build-once-20261110.md)
records the Academy caller and related ERP/Sub owners.

## Request-feedback partials

Products using the canonical `render` composition may include
`components/request_feedback_assets.html` **once in the document head**, and
`components/toasts.html` **once near the body end**. Kernel `base.html` already
includes both. The head partial links `/static/css/toasts.css`, loads
`/static/js/components.js`, then defers the existing CSP
`/static/js/alpine.min.js`, with Kernel-owned content hashes. Mount Kernel's
public `static_dir()` at `/static` in the product's declared asset composition.
The consumer supplies the existing Dotmac UI role-token stylesheet and retains
its own HTMX and CSRF assets; it need not load Kernel `main.css` or a CSS reset.
Do not mix another Alpine instance or duplicate a submit-on-change listener.

`components.js` remains the sole toast/feedback behavior owner. `show-toast`
events, `window.showToast`, and the existing HX-Trigger bridge drive the live
region; responseError/sendError emit a fixed opaque failure message. Messages
use x-text, not HTML. The scoped stylesheet owns only `#toast-container` and
its descendants. Toast status roles, dismissal and transitions are preserved.
The shared dark store changes no product theme without an explicit binding.
These extracted partials are unpublished and await hosted/browser and verified
installed-artifact acceptance; source and consumer gaps are recorded in the
[UI inventory](../../docs/inventories/ui-build-once-20261110.md).

## Settings: the minimal core, and everything else

Nine modules carry settings — `settings_resolver`, `settings_models`,
`settings_admin`, `settings_cache`, `settings_crypto`, `setting_domains`,
`setting_scopes`, `setting_value_types`, `secret_sources` — plus history,
retention, BYOK, change events and bulk reads inside them. **A new application
needs three things from all of that.** The rest exists because a product asked
for it, and adopting a piece because it exists is how a configuration system
becomes a subsystem.

Everything below is public and supported. This section is about what to REACH
FOR, not what is allowed.

### The core three

1. **Declare your domains** on the owning module's manifest
   (`setting_domains=(...)`). A domain is an open registered string, so naming
   one costs no kernel change (ADR-0008).
2. **Register your specs** — `register_specs([SettingSpec(...)])` at import
   time, in the module that owns them.
3. **Read them** — `resolve_value(db, domain, key, tenant_id=...)`.

That is a complete, multi-tenant, RLS-isolated, admin-editable settings system.
Single-tenant is the same code path with one tenant row, not a second one.

### Everything else, and the condition for reaching for it

Take these ONE AT A TIME, when the stated condition is true of your
application. None is a prerequisite for another unless noted.

| Capability | Reach for it when |
|---|---|
| `resolve_with_source` | A screen must show WHERE a value came from. |
| `resolve_many` | One screen resolves many keys and the per-key queries show up. |
| `settings_cache` | Profiling says resolution is hot. Inert until you `install_settings_cache(store)`; secrets are never cached. |
| `setting_scopes` (beyond platform/tenant) | You genuinely have a level between or below them — per-site, per-reseller, per-user. Most products never do. |
| `setting_value_types` (beyond the built-ins) | A value has a shape the built-in types cannot store correctly, AND that shape is specific to your product. `money` and `list` already exist — do not model currency as a string or a sequence as comma-separated text. A shape a second product would also need belongs in the kernel, not here: two products declaring their own `list` fork the vocabulary, which is what ADR-0008 exists to prevent. |
| `settings_crypto` | You store a secret AS a setting. Needs the `settings-crypto` extra. |
| `KeyProvider` | Encryption keys live in a secret store rather than the environment. |
| `secret_sources` | Secret material lives in a store and is NOT a setting (ADR-0009). |
| BYOK (per-tenant keys) | A specific customer contractually requires its own key material. |
| `DomainSettingHistory` + `SettingChangeContext` | You must answer "who changed this, and when". |
| Change events | Another system must react to a setting changing. `settings_change_events` defaults to `False`: an event with no relay accumulates. |
| `required_at` + `validate_required_settings` | A deployment is invalid without a value, and you want it to fail at boot rather than at first use. |
| `seed_settings_from_env` | Automatic. Env is a bootstrap input, never a read-time fallback. |

### What adopting the core does NOT commit you to

Nothing in the second table. There is no initialisation order that forces the
cache on, no migration that presumes history is wanted, and no scope kind you
must declare. A deployment that registers specs and calls `resolve_value` and
does nothing else is a supported, complete configuration.

## What is public

A name is public **only** if it is either:

- in the curated top-level `dotmac_kernel.__all__` (`from dotmac_kernel import
  X`), or
- in the `__all__` of a module listed in `SUPPORTED_MODULES`
  (`from dotmac_kernel.<module> import X`).

Everything else — any module not in `SUPPORTED_MODULES`, any name not in a
supported module's `__all__`, and every underscore-prefixed name — is **private
and may change or disappear without a deprecation cycle**.

### Two entry points

1. **Top-level (import-safe) API** — `from dotmac_kernel import ...`. This subset
   has no import-time database/engine or I/O side effect, so `import
   dotmac_kernel` succeeds without `DATABASE_URL`. It covers models, exceptions,
   feature manifests, config, identity/query helpers, security primitives, audit,
   and the settings read/declare contract.
2. **Supported submodules** — `from dotmac_kernel.<module> import ...`. The
   eager DB session owner and engine live here (not at the top level). Route
   guards in `dotmac_kernel.deps` are safe to import before database
   configuration: `get_db` and `get_platform_db` defer entry into the owner
   until FastAPI resolves the dependency for a request. Kernel services that
   receive a caller-owned `Session` remain import- and invocation-safe: they do
   not enter that eager owner merely to open a SAVEPOINT.

### Owning your own database runtime

`dotmac_kernel.db` is the reference assembly's runtime, not the only one a
product may have. It is one instance of
`dotmac_kernel.session_runtime.DatabaseRuntime`, and a product that resolves
its own DSNs, holds its own credentials or answers to its own tenancy table
constructs its own instead:

```python
from dotmac_kernel.session_runtime import DatabaseRuntime

db_runtime = DatabaseRuntime.from_urls(
    database_url=my_settings.database_url,
    tenant_lookup=resolve_my_organization,        # your tenancy table
    legacy_tenant_settings=("app.current_org_id",),  # shrink-only, see below
)
```

`session_runtime` imports no settings and constructs no engine of its own, so
importing it costs nothing and requires no `DATABASE_URL`; only entering a
runtime you built does. It is also framework-free — `request_session` takes a
tenant id rather than a request, and the four-line web adapter that reads
tenancy off request state stays yours (`dotmac_kernel.db.get_db` is the
reference one).

### Request sessions: when they commit, and what the app must own

On supported FastAPI versions, a kernel request session opened by a route dependency commits what was written before the response starts. Work done while a response body is being produced is committed at the end of the request and is not covered.
One routed call uses one session per database role. All four
kernel session dependencies go through `dotmac_kernel.request_sessions`; a
product with its own adapter calls `serve_request_session(connection, runtime,
tenant_id)` or `serve_platform_request_session(connection, runtime)` instead of
the runtime's generators, and inherits both behaviours:

```python
from dotmac_kernel.request_sessions import serve_request_session
from fastapi.requests import HTTPConnection

def get_db(connection: HTTPConnection):
    yield from serve_request_session(connection, my_runtime, tenant_id_of(connection))
```

- **Order.** Solve guards, run the endpoint, build the response, commit, send,
  background tasks, close the session. A failed commit raises before anything is
  sent, so no success status, cookie, `Location` or `HX-Redirect` leaves and the
  normal error handlers answer. Supported FastAPI: 0.111 to 0.117 and 0.121 to
  0.140. 0.118 to 0.120 are refused.
- **What the commit does not do.** It commits the same root transaction once. It
  runs no statement, begin, refresh, expire or tenant re-priming first, so an
  app's own `before_commit` guard sees the same transaction and connection and
  may refuse; a refusal gives an error answer and nothing is saved. Loaded values
  are not expired by this final commit.
- **One session.** `db.get_db` and `deps.get_db`, `Depends(..., use_cache=False)`
  and guards of one routed call all get the session already open for that call,
  runtime, plane and tenant id. A tenant session and a platform session in one
  request are two commits, both before the answer; if the second fails the first
  stays saved.
- **Sessions opened elsewhere.** The promise covers sessions opened as route
  dependencies. A session opened by hand outside a routed call (middleware, the
  middleware of a mounted sub-application, a stream, a background task) is its
  own session: it is not stored, not shared with the route, and commits when its
  own block ends.
- **Cancellation.** The commit runs on its own thread and is waited for in a
  shielded wait. A cancel that arrives meanwhile is raised after the commit has
  ended, saved or failed; before the commit starts nothing is saved. While a
  commit runs, only its thread touches or closes the session, so a request that
  ends early never closes it underneath the commit. A shutdown with no graceful
  timeout waits for a running commit, so both parts are saved; database lock and
  statement timeouts bound that wait. With a short graceful timeout (for example
  uvicorn's `--timeout-graceful-shutdown`) the server may stop before the commit
  ends: nothing is reported as saved, no half of the change is kept, and the
  client sees a dropped connection.
- **Async-handler scan.** The repository's check that no `async def` does
  blocking database work covers `app/` and the kernel only.
- **Tenant access follows the life of the request.** Later transactions of a
  request get its tenant setting again only while the request is open or
  committed. After it ended, was cancelled or failed, nothing applies it.
  A plain `def` handler goes on running after its request was cancelled; on the
  platform session no tenant setting stops a later self-commit.
- **Do not declare a kernel session with `scope="function"`.** It could close
  while a guard still shares it; `create_app` refuses it.
- **Generator endpoints and streamed bodies carry no promise.** When the endpoint
  itself yields the body, or a response body writes to the session, that work runs
  after the response has started. It is committed at the end of the request; if
  that fails the client may already have been answered. The late-write warning
  covers ORM changes only (pending objects and flushes); a statement executed
  directly is committed too but is not reported.
- **Routes the commit order cannot cover are refused.** `create_app` refuses a
  `frontend(...)` route whose dependencies use a kernel session (its files are
  sent while FastAPI's stacks are still open), and a route that takes
  `DatabaseRuntime.request_session` or `platform_request_session` itself as a
  dependency (directly, as a subclass override or inside `functools.partial`).
  This check is best effort: a session opened through some other helper function
  is not seen.
- **Streams and late work.** The commit happens before the first byte. On FastAPI
  0.121 and later a stream may read through the request session afterwards (a new
  transaction with the same tenant); query inside the generator, an open
  server-side cursor does not survive. Late writes are committed when the request
  ends and logged as a warning; they carry no promise to the client. On 0.111 to
  0.117 the session is already closed when the stream runs.
- **A discarded response is never sent.** When the commit fails, a
  `StreamingResponse` that was already built never starts, so a generator's
  `finally` never runs, and its background task never runs. The kernel never sees
  the response and cannot close what it owns. Anything opened before the response
  was returned and closed only inside the response body (an upstream client, a
  file handle) must be opened inside the generator, or owned by a request-scoped
  `yield` dependency:

  ```python
  async def upstream():
      owner = UpstreamOwner()          # holds client and response; aclose() is idempotent
      try:
          yield owner
      finally:
          await owner.aclose()         # closes after the stream ends, or at once if discarded
  ```

  On FastAPI 0.121 and later that dependency closes after the stream ends, or
  straight away when the commit fails. Below 0.118 it closes before the stream
  starts, so use this pattern only on 0.121 or later.
- **Dependencies that swallow errors.** A dependency of your own that swallows
  every exception can hide a failed commit on FastAPI 0.115, and the success
  answer still goes out; a function-scoped one that swallows the endpoint's error
  lets the half-done work commit and then answers with an error. On 0.121 and
  later a swallowed commit failure gives an error.
- **Start-up checks and your CI.** `create_app` refuses unsupported FastAPI
  versions and unsafe route shapes, and the lifespan runs an in-memory probe;
  `dotmac_kernel.testing.run_save_timing_probe` runs the same probe in an
  adopter's own tests. The probe runs in the lifespan of the app that `create_app`
  builds; an application mounted inside another one does not run it. Mounted
  sub-apps and `BaseHTTPMiddleware` share the request scope and keep the order;
  routes of a mounted sub-app are not walked by the route checks.

Under a strict database binding (`bind_database_runtime(..., required=True)`,
or `ProductAssemblySpec.require_database_runtime`), `import dotmac_kernel.db`
succeeds from kernel a113 and serves ONLY `conflict_savepoint`; every other name
raises the strict-binding `RuntimeError` when asked for. Two consequences: a
mistaken use of the module is found when the code runs, not when the file is
imported, and `"dotmac_kernel.db" in sys.modules` is no evidence that an engine
exists (check that `engine`/`runtime` are refused). Prefer
`dotmac_kernel.transactions.conflict_savepoint`.

Two rules travel with it:

- **`app.current_tenant` is not a knob.** Every composed module's RLS policy
  evaluates `public.app_current_tenant_id()`, which reads that exact setting;
  the prerequisite verifier pins the semantics. A runtime priming a different
  name yields a database where every policy silently matches nothing, and RLS
  fails CLOSED, so the symptom is zero rows rather than an error.
  `legacy_tenant_settings` primes ADDITIONAL names alongside it, never instead
  of it.
- **`legacy_tenant_settings` is a ratchet, not a feature.** It exists for
  tables a product has not yet moved onto a composed module lineage. Expose it
  through the `legacy_tenant_settings` property and assert in your own
  architecture test that the count only ever falls; empty is the finished
  state.

### Supported modules and their public names

| Module | Public names |
|---|---|
| `dotmac_kernel.app_factory` | `create_app`, `prepare_command` (a server command's start: the application's name, history words, rights, setting defaults and database, no pages), `LayeredStaticFiles` |
| `dotmac_kernel.assembly` | `ProductAssemblySpec`, `ProductSecurityPolicy`, `ModulePlaneSelection`, `StartupCheck`, `StartupHook` |
| `dotmac_kernel.api_documentation` | `ApiDocumentationPolicy`, `ApiDocumentationPolicyError`, `ApiDocumentationPolicyViolation`, `DocumentationPlane`, `DocumentationExposure`, `DocumentationRoute`, `POLICIES`, `classify_environment`, `api_documentation_policy`, `environment_api_documentation_policy`, `documentation_arguments`, `documentation_routes`, `audit_api_documentation`, `mount_bearer_protected_document`, and the path/plane constants (who may read an assembly's API documentation. `ProductAssemblySpec.api_documentation` is REQUIRED — `create_app` refuses to build without it. Suppression happens at FastAPI construction; resolution fails closed to production) |
| `dotmac_kernel.app_health` | `BACKUP_STATUS_SCHEMA`, `DEPLOYMENT`, `KERNEL_SECTIONS`, `NOT_WORKING`, `OPERATOR`, `ORGANISATION`, `UNDECLARED`, `UNKNOWN`, `WORKING`, `HealthAction`, `HealthContext`, `HealthLine`, `HealthSection`, `ReadSection`, `aware`, `context_for`, `declared_tenancy`, `health_sections`, `read_deployment_sections`, `read_sections`, `withheld` |
| `dotmac_kernel.audit` | `ACTOR_TYPES`, `AuditEvent`, `MissingAuditActorError`, `UnknownAuditActorTypeError`, `resolve_audit_actor`, `write_audit_event`, `PlatformAuditEvent`, `write_platform_audit_event` |
| `dotmac_kernel.audit_columns` | `audited`, `AuditColumns`, `AuditColumnsError`, `declaration_of`, `is_private`, `looks_sensitive`, `undeclared_columns`, `withheld` (what the audit may say about a table's columns) |
| `dotmac_kernel.audit_record` | `set_audit_actor`, `set_audit_person`, `record_type`, `UnrecordedWriteError`, `CREATED_ACTION`, `CHANGED_ACTION`, `DELETED_ACTION`, `MIGRATED_ACTION`, `RECORD_ACTIONS`, `BULK_ROW_LIMIT`, `as_one_line`, `job_actor`, `install_celery_job_actor`, `unrecorded_cascades`, `refuse_unrecorded_cascades` (changed values in the change's own transaction; limits in the module docstring) |
| `dotmac_kernel.migrations.environment` | `run_online_migrations` (the online half of an app's `alembic/env.py`) |
| `dotmac_kernel.migrations.recorded` | `recording_migrations` (one audit line per revision, organisation and recorded table) |
| `dotmac_kernel.audit_actions` | `AuditActionRegistry`, `AuditActionsNotInstalledError`, `DuplicateAuditActionError`, `UndeclaredAuditActionError`, `install_audit_actions`, `active_audit_actions` (audit-action registry; also top-level — see "Manifest declaration catalogues" below) |
| `dotmac_kernel.outbox_event_types` | `OutboxEventTypeRegistry`, `OutboxEventTypesNotInstalledError`, `DuplicateOutboxEventTypeError`, `UndeclaredOutboxEventTypeError`, `install_outbox_event_types`, `active_outbox_event_types` (outbox routing vocabulary; also top-level) |
| `dotmac_kernel.branding` | `get_brand`, `get_request_branding`, `load_branding`, `reset_brand_cache`, `RETIRED_BRAND_KEYS`, `reject_retired_brand_keys` (`sanitize_branding_css` was REMOVED in 0.1.0a47 — see CHANGELOG) |
| `dotmac_kernel.capabilities` | `CapabilityCatalogue`, `DuplicateCapabilityError`, `UndeclaredCapabilityError` (WS1 capability catalogue; also top-level) |
| `dotmac_kernel.capability_contract` | `CAPABILITY_CONTRACT_SCHEMA`, `CAPABILITY_SCHEMA_DIALECT`, `CAPABILITY_SCHEMA_DATA_CLASSIFICATION_KEY`, `CapabilityContractSnapshot`, `CapabilitySchemaDocument`, `CapabilitySchemaDataClassification`, `CapabilityOperation`, `CapabilityConfigField`, `CapabilityEndpointRequirement`, `CapabilityCheck`, `CapabilityConfigValueType`, `CapabilityConfigValueFormat`, `CapabilityEndpointType`, `CapabilityCheckStage`, `CapabilityEvidenceType`, `CapabilityContractError`, `CapabilityContractDigestMismatchError`, `CapabilitySchemaDigestMismatchError` (canonical product-owned capability contract and held schema documents; also top-level) |
| `dotmac_kernel.capability_composition` | `CAPABILITY_COMPOSITION_SCHEMA`, `CapabilityCompositionSnapshot`, `CapabilityEvidenceBinding`, `CapabilityCompositionError`, `CapabilityCompositionDigestMismatchError` (canonical value-free cross-capability evidence mappings; also top-level) |
| `dotmac_kernel.channel_policy` | `CHANNEL_POLICY_KEY`, `ChannelPolicyError`, `make_spec`, `resolve_channels`, `validate_policy_document` |
| `dotmac_kernel.config` | `Settings`, `settings`, `validate_settings` |
| `dotmac_kernel.consent` | `ConsentError`, `filter_eligible`, `is_marketing`, `list_suppressions`, `may_send`, `normalize_address`, `normalize_channel`, `register_marketing_categories`, `register_numeric_channels`, `registered_marketing_categories`, `restore_transactional`, `suppress`, `suppression_reason`, `suppression_reasons_for_addresses`, `unsuppress`, `unsuppress_marketing` |
| `dotmac_kernel.consent_models` | `REASON_BOUNCE`, `REASON_COMPLAINT`, `REASON_ERASURE`, `REASON_MANUAL`, `REASON_UNSUBSCRIBE`, `SCOPE_ALL`, `SCOPE_MARKETING`, `SUPPRESSION_REASONS`, `SUPPRESSION_SCOPES`, `CommunicationSuppression` |
| `dotmac_kernel.entitlements` | `TenantEntitlementGrant`, `EntitlementDecision`, `grant_entitlement`, `is_entitled` (WS2 entitlement grant store + evaluator; also top-level) |
| `dotmac_kernel.credential_lifecycle` | `CredentialAccountRef`, `CredentialAccountRecoveryAuthorizationV1`, `CredentialAccountResetCompletionReceiptV1`, `CredentialAccountResetPort`, `CredentialAccountSessionRevocationCompletionV1`, `CredentialLifecycle`, `CredentialSubjectRef`, `CredentialSnapshot`, `CredentialVerificationResult`, `CredentialVerificationVerdict`, `CredentialResetTargetV1`, `CredentialResetPlanV1`, `CredentialResetPlanDigestV1`, `CredentialResetAuthorizationV1`, `CredentialResetOutcomeV1`, `CredentialResetReceiptV1`, `CredentialResetCompletionReceiptV1`, `CredentialProvisioningReceiptV1`, `CredentialRecoveryAuthorizationV1`, `CredentialRecoveryIntentV1`, `CredentialSessionRevocationIntentV1`, `CredentialAuditEntryV1`, `CredentialStorePort`, `SessionRevocationPort`, `RecoveryIntentPort`, `PasswordPolicyPort`, `CredentialAuditPort`, `SecretSource`, `default_secret_source`, `REDACTED`, `CREDENTIAL_LIFECYCLE_SCHEMA_VERSION`, `CredentialLifecycleError` + its subclasses (the single owner of human credential decisions; submodule-only — see "Human credential lifecycle" below) |
| `dotmac_kernel.crud` | `CRUDManager` |
| `dotmac_kernel.session_runtime` | `DatabaseRuntime`, `TenantLookup`, `CANONICAL_TENANT_SETTING`, `RequestCommitError`, `commit_request_session`, `abort_request_session` |
| `dotmac_kernel.request_sessions` | `serve_request_session`, `serve_platform_request_session`, `FUNCTION_STACK_KEY`, `FASTAPI_INNER_STACK_FIRST_MINOR`, `fastapi_minor` — the one web adapter that commits a request session before the response starts and keeps one session per request |
| `dotmac_kernel.request_session_checks` | `check_fastapi_supported`, `check_route_sessions`, `run_save_timing_probe`, `run_probe_blocking`, `SaveTimingProbeError` — start-up refusals and the in-memory probe |
| `dotmac_kernel.database_errors` | `clean_database_error`, `install_database_error_cleaning` |
| `dotmac_kernel.locked_reads` | `UnsavedLockedReadError`, `install_fresh_locked_reads`, `refuse_unsaved_locked_reads` |
| `dotmac_kernel.db` | `runtime`, `get_db`, `get_platform_db`, `platform_session`, `resolver_session`, `tenant_scope`, `tenant_session`, `tenant_session_by_slug`, `set_tenant`, `conflict_savepoint`, `engine`, `platform_engine` |
| `dotmac_kernel.transactions` | `conflict_savepoint` — engine-free SAVEPOINT mechanics for services that receive a caller-owned session; the caller's boundary still owns the outer commit or rollback |
| `dotmac_kernel.delivery` | `DeliveryDeferred` (K-4 hold outcome, no receipt, not charged), `DeliveryError`, `DeliveryOutcomeUnknown` (adapter could not tell whether the provider took the message; never retried), `DeliveryTerminal` (transport verdict: dead-letter now), `latest_receipt_for_dispatch`, `receipts_for_address`, `record_receipt` |
| `dotmac_kernel.delivery_models` | `DELIVERY_ACCEPTED`, `DELIVERY_BOUNCED`, `DELIVERY_COMPLAINT`, `DELIVERY_DELIVERED`, `DELIVERY_FAILED`, `DELIVERY_REJECTED`, `DELIVERY_STATUSES`, `SUPPRESSING_STATUSES`, `CommunicationDelivery` |
| `dotmac_kernel.delivery_providers` | `DeliveryProvider`, `OutboundMessage` (parts `text`/`html`, allowlisted `headers`, `attachments`), `AttachmentRef`, `ALLOWED_HEADERS`, `ALLOWED_ATTACHMENT_CONTENT_TYPES`, `MAX_PART_BYTES`, `FEATURE_HTML`, `FEATURE_ATTACHMENTS`, `ProviderResult`, `Sent`, `Suppressed`, `send` |
| `dotmac_kernel.delivery_relay` | `DispatchRelayTransport` (K-8 transport for `delivery.dispatch.v1`: id-only payload, resolvers, `send`, outcome mapping, projection hooks), `AttachmentResolverRegistry`, `ProjectionHookRegistry`, `install_attachment_resolvers`, `install_projection_hooks`, `active_attachment_resolvers`, `active_projection_hooks`, `AttachmentContext`, `ProjectionContext`, `ResolvedAttachments`, `AUDIT_ACTION_OUTCOME_UNKNOWN`, and the error types |
| `dotmac_kernel.delivery_requeue` | `requeue_dead_dispatch`, `RequeueResult`, `RequeueRefused`, `AUDIT_ACTION_REQUEUED`, `MAX_REASON_LENGTH` (K-5 audited requeue of a dead dispatch) |
| `dotmac_kernel.tenancy` | `bind_single_tenant`, `single_tenant_binding`, `clear_single_tenant_binding`, `resolve_single_tenant`, `bound_single_tenant`, `SingleTenant`, `SingleTenantError` (which tenant, if any, this deployment is bound to) |
| `dotmac_kernel.deps` | `require_tenant`, `require_user_auth`, `require_role`, `require_permission`, `permission_guard`, `authorize_party`, `get_db`, `get_platform_db`, `authenticate_request`, `Depends` |
| `dotmac_kernel.machine_auth` | `MachinePrincipal`, `authenticate_machine`, `require_machine_scope`, `hash_machine_key`, `API_KEY_HEADER`, `MACHINE_KEY_SECRET_NAME`, `MachineKeyUnavailableError` — an `X-Api-Key` principal that is not a person; empty scopes authorize nothing and there is no wildcard, prefix or substring match. `MachinePrincipal.application` names the source application, and a credential with no attribution does not authenticate. A key for a connection may name the application it is for (`MachinePrincipal.named`, `CONNECTION_KEY_APPLICATION`, `PERSON_KEY_APPLICATION`); `KeyRight`, `install_key_rights` and `key_rights` are the rights such a key may carry, as the composed routes declare them |
| `dotmac_kernel.machine_models` | `MachineCredential` |
| `dotmac_kernel.machine_rotation` | `issue_credential`, `begin_rotation`, `complete_rotation`, `cancel_rotation`, `revoke_credential`, `RotationStateError` — the WRITE side, kept out of `machine_auth` so that module stays one SELECT. A rotation is an explicit window: both secrets authenticate until `complete_rotation`, and nothing retires the outgoing one on a timer |
| `dotmac_kernel.source_applications` | `SourceApplicationRegistry`, `declare_application`, `declare_command_application`, `install_source_applications`, `active_source_applications`, `install_host_application`, `active_host_application`, `clear_host_application`, `host_application_or_none`, `validate_source_application`, `SOURCE_APPLICATION_MAX_LENGTH`, `SourceApplicationsNotInstalledError`, `HostApplicationNotInstalledError`, `InvalidSourceApplicationError`, `UndeclaredSourceApplicationError` — which APPLICATION issued a command, presented a credential, or caused an audit row. Open registered strings, never an enum; exact membership, no wildcard entry |
| `dotmac_kernel.external_identity` | `finalize_external_login`, `resolve_external_identity`, `bind_external_identity`, `disable_external_identity_binding`, `record_external_authentication` (DEPRECATED — see "External identity" below), `ResolvedExternalIdentity` |
| `dotmac_kernel.errors` | `register_error_handlers` |
| `dotmac_kernel.exceptions` | `DomainError`, `NotFoundError`, `BadRequestError`, `ConflictError`, `UnauthorizedError`, `ForbiddenError` |
| `dotmac_kernel.features` | `FeatureManifest`, `NavItem`, `load_manifests`, `mount_features` |
| `dotmac_kernel.identity` | `normalize_email`, `person_display_name` |
| `dotmac_kernel.identity_admin` | `GrantFact`, `IdentityAdminRefusal`, `NewPersonValues`, `PartyFact`, `RoleFact`, `create_person`, `create_tenant_role`, `ensure_grant`, `find_party_normalized_email`, `lock_grants`, `lock_parties`, `remove_grants`, `rename_tenant_role`, `revoke_party_sessions`, `set_party_active` (governed identity commands behind prerequisite `identity_admin.v1`; a stateless module declares `ModuleManifest.runtime_requires=("identity_admin.v1",)`) |
| `dotmac_kernel.identity_provisioning` | `BootstrapTenantV1`, `BootstrapRoleV1`, `BootstrapPolicyV1`, `BootstrapProductPort`, `BootstrapProductOperation`, `IdentityProvisioningAssemblyV1`, `BootstrapTenantResultV1`, `install_identity_provisioning`, `bootstrap_tenant`; trusted offline composition on the strictly bound runtime with actual same-Connection role/catalog/policy/canonical/audit verification through physical precommit. Unpublished source; installed qualification pending. |
| `dotmac_kernel.identity_storage` | `NewTenantValues`, `TenantFact`, `create_tenant`, `PartyFact`, `PersonFact`, `RoleFact`, `GrantFact`, `NewPersonValues`, `find_party_exact_email`, `find_party_normalized_email`, `lock_parties`, `lock_person`, `lock_roles`, `lock_grants`, `credential_member_ids`, `create_person`, `provision_missing_roles`, `ensure_grant`, `delete_person`, `remove_grants`, `revoke_party_sessions`; caller-owned storage and locks, observations only; `create_person` returns the actual canonical `Party` row. No authorization or transaction boundary. Unpublished source; installed qualification pending. |
| `dotmac_kernel.licensing` | `ENVELOPE_SCHEMA`, `LICENCE_SCHEMA`, `REVOCATION_SCHEMA`, `KeyStatus`, `LicenceKey`, `LicenceKeyRing`, `LicenceSubject`, `CapabilityGrant`, `LicenceDocument`, `AppliedLicence`, `VerifiedLicence`, `RevocationList`, `LicenceAcknowledgement`, `ReceiverAppliedState`, `APPLIED_STATE_SCHEMA`, `UNKNOWN_DIGEST`, `applied_state_payload`, `parse_applied_state`, `payload_digest`, `verify_licence`, `verify_revocation_list`, `LicenceError` + its subclasses, and the ADR-0007 applied-state envelope: `APPLIED_STATE_ENVELOPE_SCHEMA`, `APPLIED_STATE_DOMAIN`, `DEPLOYMENT_CHALLENGE_DOMAIN`, `DEPLOYMENT_CHALLENGE_SCHEMA`, `DEPLOYMENT_RESPONSE_SCHEMA`, `AppliedStateEnvelope`, `DeploymentSigner`, `DeploymentVerificationKey`, `VerifiedAppliedState`, `DeploymentPossessionChallenge`, `DeploymentPossessionResponse`, `VerifiedDeploymentPossession`, `applied_state_signing_input`, `seal_applied_state`, `verify_applied_state`, `answer_possession_challenge`, `verify_possession` (WS8 signed-licence verification; submodule-only; see "Signed-licence verification" below) |
| `dotmac_kernel.logging` | `setup_logging` |
| `dotmac_kernel.monitoring` | `COMPONENTS`, `LogHandlerRefused`, `MonitoringSettings`, `closed_handler`, `register_check`, `setup_monitoring`, `unregister_check` |
| `dotmac_kernel.monitoring.context` | `bind_context`, `current_context` |
| `dotmac_kernel.monitoring.database` | `SPAN_BUCKETS`, `install_database_metrics`, `instrument_pool`, `uninstall_database_metrics` |
| `dotmac_kernel.monitoring.endpoint` | `LIVE_PATH`, `METRICS_PATH`, `READY_PATH`, `AsyncProbeEndpoint`, `ProbeEndpoint`, `install_routes`, `may_scrape`, `probe_of`, `warn_if_open` |
| `dotmac_kernel.monitoring.events` | `cycle_failed`, `dead_lettered`, `enable_relay_metrics`, `install_relay_metrics`, `oldest_pending`, `parked`, `polled`, `relay_metrics_enabled`, `relay_metrics_installed`, `relay_pass`, `uninstall_relay_metrics` |
| `dotmac_kernel.monitoring.health` | `FAILED`, `OK`, `CheckResult`, `database_check`, `register_check`, `run_check`, `run_checks`, `unregister_check` |
| `dotmac_kernel.monitoring.http` | `RequestMetricsMiddleware` |
| `dotmac_kernel.monitoring.logs` | `ALLOWED_FIELDS`, `LogHandlerRefused`, `RedactingFormatter`, `closed_handler`, `dropped_fields_total`, `dropped_lines_total`, `ensure_logging`, `failed_writes_total`, `install_logging`, `network_code`, `reinstall_logging`, `uninstall_logging` |
| `dotmac_kernel.monitoring.metrics` | `clear_stale_files`, `metric`, `prometheus`, `register_collector`, `render`, `set_build_info`, `set_tenant_label_limit`, `tenant_label_names`, `tenant_label_values`, `unregister_collector` |
| `dotmac_kernel.monitoring.redaction` | `DECLARED_CODES`, `HIDDEN`, `MAX_TEXT`, `REDACTED`, `RELEASE_VALUE`, `TEXT`, `check_field`, `declare_constants`, `fingerprint`, `is_actor_code`, `is_safe_value`, `is_sensitive_name`, `mentions_secret`, `scrub_text` |
| `dotmac_kernel.monitoring.screen` | `MonitoringValue`, `monitoring_checks`, `monitoring_values` |
| `dotmac_kernel.monitoring.settings` | `MonitoringSettings` |
| `dotmac_kernel.monitoring.workers` | `HEADER`, `install_worker_monitoring`, `serve_metrics`, `uninstall_worker_monitoring` |
| `dotmac_kernel.public_probes` | `PublicProbe`, `ReadinessCheck`, `columns_readable` |
| `dotmac_kernel.monitoring.writer` | `DRAIN_SECONDS`, `WAIT_SECONDS`, `drain`, `reset`, `write_line` |
| `dotmac_kernel.messaging` | `CommandEnvelope`, `process_once`, `ProcessOutcome`, `CommandHandler`, `process_once_platform`, `PlatformCommandHandler`, `enqueue_event`, `enqueue_platform_event`, `ClaimedPlatformEvent`, `claim_platform_batch`, `PlatformDeliveryTransport`, `LoggingPlatformTransport`, `OutboxEvent`, `PlatformOutboxEvent`, `OutboxStatus` (see "Outbox/inbox" below) |
| `dotmac_kernel.messaging.envelope` | `CommandEnvelope` |
| `dotmac_kernel.messaging.inbox` | `process_once`, `ProcessOutcome`, `CommandHandler` |
| `dotmac_kernel.messaging.outbox` | `enqueue_event`, `enqueue_platform_event` |
| `dotmac_kernel.child_process` | `ChildProcess`, `Channel`, `ChildError`, `ChildClosed`, `ChildTimeout`, `ChildInterrupted` (a limited child process that ends with its parent) |
| `dotmac_kernel.contributions` | `ExtensionPoint`, `Contribution`, `ContributionRegistry`, `ContributionError`, `EventHandlerSpec`, `install_contributions`, `active_contributions`, `installed_datasets` (what one module hands another at composition) |
| `dotmac_kernel.datasets` | `Dataset`, `Viewer`, `DatasetQuery`, `DatasetPage`, `DatasetReader`, `ColumnType`, `SourceColumn`, `SourceFilter` (what a module declares so its records can be reported; declarations only) |
| `dotmac_kernel.recycle_bin` | `BinMarked` (the deletion marks), `ChildTable`, `follow_condition`, `follow_policy_name`, `RemovalBlocked`, `awaits_removal`, `RecordTypeSpec`, `RecordHandler`, `check_record_types`, `require_hiding`, `deleted_visible` (the bin only), `lock_live`, `mark_deleted`, `remove_record`, `restore_marked`, `any_row_including_deleted`, `marked_rows`, `live_unique_index`, `load`, `SHOW_DELETED`, `HIDE_DELETED`, `RecordTypeError`, `RestoreConflict`, `PersonQuery`, `RecordHit`, `DeletePreview`, `PreviewLine`, `ExportRows` |
| `dotmac_kernel.migrations.recycle_bin` | `add_deletion_marks`, `remove_deletion_marks` (marker columns and the row policy that hides marked rows), `add_follow_policy`, `remove_follow_policy` (child rows follow their record) |
| `dotmac_kernel.messaging.handlers` | `EventHandlerRegistry`, `EventHandler`, `EventHandlerFunction`, `HandlerTransport`, `HandlerFailed`, `EventHandlerRegistrationError`, `EVENT_HANDLERS_PROVIDER_KEY` (an application's outbox consumers) |
| `dotmac_kernel.messaging.relay_process` | `main`, `run_relay`, `purge_completions`, `count_parked`, `check_settings`, `verify_database_roles`, `policy_from`, `load_assembly`, `handlers_of`, `undeclared_handler_types`, `write_status`, `read_status`, `status_is_fresh`, `RelayStartupError`, `EXIT_REFUSED` (the relay process: `python -m dotmac_kernel.messaging.relay_process`) |
| `dotmac_kernel.messaging.platform` | `process_once_platform`, `PlatformCommandHandler` |
| `dotmac_kernel.messaging.relay` | `RelayPolicy` (incl. `max_deferrals`), `ClaimedEvent`, `FailureOutcome`, `DeferralOutcome`, `claim_batch`, `record_success`, `record_failure`, `record_deferral`, `record_dead_letter`, `failure_dead_letters`, `deferral_dead_letters` (WS3 relay behavior; dispatcher-bound session; see "Outbox/inbox" below) |
| `dotmac_kernel.messaging.platform_relay` | `ClaimedPlatformEvent`, `claim_platform_batch`, `record_success`, `record_failure` (platform relay behavior; reuses `relay`'s `RelayPolicy`/`FailureOutcome`/backoff; `platform_outbox_dispatcher`-bound session) |
| `dotmac_kernel.messaging.worker` | `DeliveryTransport`, `DeadLetterAware` (optional transport hook run before the outbox row goes dead), `LoggingTransport`, `run_once`, `run_forever`, `run_once_by_type`, `run_forever_by_type` (WS3 relay polling worker; receives session factories, never builds engines) |
| `dotmac_kernel.messaging.platform_worker` | `PlatformDeliveryTransport`, `LoggingPlatformTransport`, `run_once`, `run_forever` (platform relay worker; dispatcher claims/settles, delivery on a separate `platform_api` session with no tenant context; run via `scripts/run_platform_relay.py`) |
| `dotmac_kernel.messaging.models` | `OutboxEvent`, `PlatformOutboxEvent`, `OutboxStatus` |
| `dotmac_kernel.fingerprints` | `fingerprint_of` (canonical payload digest, no persistence or configured database required — import this rather than `idempotency` when you only need identity) |
| `dotmac_kernel.idempotency` | `execute_once`, `execute_once_platform`, `fingerprint_of` (re-export of `fingerprints`), `purge_expired`, `IdempotentOutcome`, `IdempotencyConflict`, `Operation`, `MAX_KEY_LENGTH`, `MAX_SCOPE_LENGTH` (see "At-most-once execution" below) |
| `dotmac_kernel.idempotency_models` | `IdempotencyRecord`, `PlatformIdempotencyRecord`, `IdempotencyStatus`, `INBOX_SCOPE` |
| `dotmac_kernel.middleware.csrf` | `CSRFMiddleware`, `CSRFTokenSigner`, `CSRFValidationError`, `require_csrf`, `CSRF_COOKIE`, `CSRF_HOST_COOKIE`, `CSRF_HEADER`, `CSRF_FORM_FIELD`, `CSRF_PROTECTED_ATTR` |
| `dotmac_kernel.middleware.observability` | `ObservabilityMiddleware` |
| `dotmac_kernel.middleware.rate_limit` | `RateLimitMiddleware`, `RateLimitStore`, `MemoryStore` |
| `dotmac_kernel.middleware.security_headers` | `SecurityHeadersMiddleware`, `compose_content_security_policy` |
| `dotmac_kernel.middleware.tenant` | `TenantResolverMiddleware` |
| `dotmac_kernel.migrations` | `versions_dir` (the kernel base Alembic revisions, for a consuming assembly's `version_locations`) |
| `dotmac_kernel.migrations.configuration` | `select_migration_database_url`, `set_alembic_database_url` |
| `dotmac_kernel.migrations.revisions` | `report_revisions`, `revision_dependencies`, `moved_dependencies` (an assembly's record of what each of its revisions waits for, and where a binding moved under one) |
| `dotmac_kernel.migrations.start_check` | `run`, `start_refusal`, `starts_a_server`, `EXIT_WRONG_REVISIONS` (an image's entry point: a server starts only on a database at exactly its revisions) |
| `dotmac_kernel.migrations.upgrade_check` | `Question`, `Finding`, `check`, `report`, `applied_revisions`, `refusal_marks`, `coverage_gaps`, `autocommit_revisions`, `lock_room`, `claim_upgrade`, `describe_error`, `failure`, `full_error`, `listing`, `other_logins`, `recorded_revisions`, `refusal`, `write_private` (ask before an upgrade whether a revision would refuse existing rows: read-only, every finding at once, a question that fails is a finding; needs psycopg 3) |
| `dotmac_kernel.migrations.gate` | `run_gate`, `GateReport`, `RevisionRecord`, `scan_location`, `scan_revision_file`, `version_locations_from_ini`, `SCHEMA_QUALIFIED_OPS` (the composed migration gate — see "Database namespaces and migration lineage" below) |
| `dotmac_kernel.migrations.identity_history` | `HistoricalAuditEventV1`, `HistoricalCredentialV1`, `HistoricalJsonbV1`, `HistoricalPersonRoleV1`, `HistoricalPersonV1`, `HistoricalRoleV1`, `HistoricalSessionV1`, `HistoricalTenantDomainV1`, `HistoricalTenantV1`, `IdentityHistoryCohortV1`, `IdentityHistoryCountsV1`, `IdentityHistoryImportOperationV1`, `IdentityHistoryImportReceiptV1`, `IdentityHistoryImportRefused`, `IdentityHistoryManifestV1`, `IdentityHistoryRelationsV1`, `IdentityHistoryRowsV1`, `IdentityHistorySourceV1`, `import_identity_history` — `HistoricalJsonbV1(raw_json: str)` carries source JSONB text through bound PostgreSQL validation/casting without Python numeric parsing; caller-owned PostgreSQL historical identity maintenance, without runtime provisioning or transaction control. Optional `assembly_versions`, `module_registry`, `module_versions` and `prerequisite_bindings` describe the whole trusted installed graph, including disabled stateful modules; explicit bindings must already match the caller Alembic environment, and the importer never installs them. Live exact revision ancestry covers the installed Kernel head without requiring unapplied source successors. Graph checks do not attest genuine replay. **Unpublished source enrollment; installed hosted qualification pending.** |
| `dotmac_kernel.migrations.catalog` | `audit_snapshot`, `audit_live_schemas`, `audited_schemas`, `fetch_snapshot`, `catalog_queries`, `SchemaSnapshot`, `TableFacts`, `PolicyFacts`, `ForeignKeyFacts`, `TENANT_COLUMN`, `DEFAULT_APP_ROLE`, `DEFAULT_PLATFORM_ROLE`, `TABLE_PRIVILEGES` (the post-migration live-catalog contract, both planes — see the same section) |
| `dotmac_kernel.migrations.verify` | `require_prerequisites`, `require_append_only_login`, `require_append_only_login_or_exit`, `AppendOnlyLoginError`, `verify_tenant_scope_catalog`, `verify_module_database_roles`, `verify_party_person_catalog`, `verify_identity_admin`, `verify_outbox_typed_claim`, `require_runtime_prerequisites`, `require_runtime_prerequisites_at_heads`, `verify_tenant_audit_log`, `verify_tenant_settings`, `verify_idempotency_ledger`, `verify_outbox_relay`, `register_verifier`, `registered_verifiers`, `PrerequisiteNotSatisfiedError`, `PrerequisiteVerifierMissingError` (a requiring migration proves its prerequisites against the live catalog before any DDL — see "Logical migration prerequisites" below) |
| `dotmac_kernel.prerequisites` | `PrerequisiteSpec`, `PrerequisiteBinding`, `TENANT_SCOPE_CATALOG_V1`, `MODULE_DATABASE_ROLES_V1`, `PARTY_PERSON_CATALOG_V1`, `TENANT_AUDIT_LOG_V1`, `TENANT_SETTINGS_V1`, `IDEMPOTENCY_LEDGER_V1`, `OUTBOX_RELAY_V1`, `IDENTITY_ADMIN_V1`, `OUTBOX_TYPED_CLAIM_V1`, `KERNEL_PREREQUISITES`, `register_prerequisites`, `registered_prerequisites`, `prerequisite`, `validate_prerequisites`, `validate_prerequisite_name`, `validate_revision_reference`, `install_prerequisite_bindings`, `installed_bindings`, `binding_for`, `binding_map`, `resolve_depends_on`, `PrerequisiteError` + its subclasses (`InvalidPrerequisiteNameError`, `UnknownPrerequisiteError`, `DuplicatePrerequisiteError`, `UnboundPrerequisiteError`, `DuplicateBindingError`, `InvalidRevisionReferenceError`) (ADR-0006 D1 amendment — see "Logical migration prerequisites" below) |
| `dotmac_kernel.models` | `Base`, `TimestampMixin`, `uuid_pk`, `Tenant`, `TenantDomain`, `Party`, `PartyType`, `PartyPerson`, `PartyOrganization`, `Role`, `PartyRole`, `AuthSession`, `UserCredential` |
| `dotmac_kernel.models_platform` | `PlatformAdmin`, `PlatformSession`, `PlatformAuditEvent` |
| `dotmac_kernel.modules` | `ModuleManifest`, `ModuleRegistry`, `ModuleInventoryEntry`, `AnyManifest`, `KERNEL_MODULE_CONTRACT_VERSION`, `SUPPORTED_MODULE_CONTRACT_VERSIONS`, `UNVERSIONED`, `ModuleRegistryError` + its subclasses (`DuplicateModuleError`, `ModuleContractVersionError`, `MissingModuleDependencyError`, `ModuleDependencyCycleError`), `UnknownModuleError` (module manifest + registry; also top-level — see "Module manifest and registry" below) |
| `dotmac_kernel.jobs` | `JobSpec`, `JobOutcome`, `TaskSpec`, `Backoff`, `JobSpecError`, `validate_cron`, `validate_lane`, `resolve_task_handler`, `DEFAULT_LANE`, `TASK_MODES`, `resolve_job_handler`, `handler_package`, `JOB_CONCURRENCY_SINGLE`, `MIN_INTERVAL_SECONDS`, `MAX_ATTEMPTS_CEILING` (background-job declaration carried by `ModuleManifest.jobs`, contract 2 only; declaration and boot validation only, the runner lives in `dotmac-durable-timers`; also top-level `JobSpec`, `JobSpecError`) |
| `dotmac_kernel.surface_selection` | `SurfaceSelection`, `SurfaceSelectionError`, `SELECT_ALL`, `LEGACY_SURFACE` (`ProductAssemblySpec.surface_selection`: which module API routers (per module), web surfaces (per surface) and contract-1 `web_routers` (surface code `legacy`) an assembly serves; fail-closed when set, `None` keeps the pre-selection compatibility mode and becomes fatal in production before the Wave 0 release is tagged; routes added inside a selected module/surface are caught by the assembly's route-inventory snapshot test; named router sets are a known later item; also top-level) |
| `dotmac_kernel.money` | `Money`, `Currency`, `currency`, `ExchangeRate`, `MoneyError`, `CurrencyMismatchError`, `Amountable`, `DEFAULT_ROUNDING` (exact money + FX value objects; also top-level) |
| `dotmac_kernel.namespaces` | `MigrationOwner`, `NamespaceRegistry`, `MIGRATION_OWNER_LEDGER`, `KERNEL_MIGRATION_OWNER`, `ASSEMBLY_MIGRATION_OWNER`, `HOST_MIGRATION_OWNERS`, `MEDIA_OBSERVATIONS_MIGRATION_OWNER`, `HOST_SCHEMA`, `MODULE_SCHEMA_PREFIX`, `RESERVED_SCHEMAS`, `MAX_REVISION_ID_LENGTH`, `MAX_IDENTIFIER_LENGTH`, `MAX_MIGRATION_PREFIX_LENGTH`, `REVISION_SEQUENCE_DIGITS`, `module_schema`, `qualified`, `schema_table_args`, `revision_id`, `revision_id_pattern`, `validate_schema`, `validate_short_code`, `validate_migration_prefix`, `validate_branch_label`, `NamespaceError` + its subclasses (`InvalidSchemaError`, `InvalidMigrationPrefixError`, `InvalidRevisionIdError`, `DuplicateSchemaError`, `DuplicateMigrationPrefixError`, `DuplicateBranchLabelError`, `DuplicateTableOwnerError`, `UnallocatedNamespaceError`, `NamespaceAllocationError`, `HostSchemaClaimError`), `MIGRATION_OWNER_LEDGER_DIGEST`, `MIGRATION_OWNER_LEDGER_DIGEST_DOMAIN`, `LedgerDigestError`, `migration_owner_ledger_digest`, `verify_migration_owner_ledger_digest`, `encode_migration_owner`, `encode_migration_owner_ledger` (ADR-0006 D1; most also top-level — see "Database namespaces and migration lineage" below) |
| `dotmac_kernel.profiles` | `DeploymentProfileSpec`, `DeploymentProfileRegistry`, `ProfileValidationReport`, `DuplicateProfileError`, `UnknownProfileError` (WS1 deployment-profile registry; also top-level) |
| `dotmac_kernel.permissions` | `PermissionSpec`, `PermissionCatalogue`, `DuplicatePermissionError`, `UndeclaredPermissionError`, `install_permissions`, `active_permissions` (permission catalogue; also top-level — see "Manifest declaration catalogues" below) |
| `dotmac_kernel.permission_provisioning` | `PERMISSION_PLAN_SCHEMA_VERSION`, `PermissionDefinition`, `RoleDefinition`, `RoleGrant`, `RoleGrantProfile`, `PermissionState`, `PermissionPlan`, `PermissionPlanDiff`, `PermissionPlanConflict`, `PermissionPlanError` (pure additive provisioning plan; also top-level) |
| `dotmac_kernel.signed_in` | `SignedInPerson`, `PersonSource`, `identify_person`, `person_source`, `sign_in_url`, `ask_before_session`, `READ_METHODS`, `HEADER_AUTHENTICATED_ATTR`, `SIGNED_IN_GUARD_ATTR` (an app's own sign-in behind the kernel guards: `ProductAssemblySpec.person_source`. Empty keeps the kernel's sign-in) |
| `dotmac_kernel.attach` | `attach_modules`, `is_attached_path`, `DEFAULT_PREFIX`, `DEFAULT_CSRF_COOKIE` (module screens mounted under one prefix in an app that builds its own FastAPI) |
| `dotmac_kernel.host_app` | `host_request`, `module_links`, `HOST_SCOPE_KEY`, `MODULES_ATTR` (what an app with attached modules needs from them) |
| `dotmac_kernel.facet_principal` | `FacetPrincipal`, `FacetPrincipalError`, `FacetPrincipalUnavailableError`, `FacetPrincipalPlaneMismatchError`, `facet_principal`, `require_facet_principal` (the principal a browser facet ALREADY authenticated, projected for module-owned surfaces; a projection, never an authenticator — it reads request-scoped state only, refuses an absent principal, and refuses one from a different `BrowserSecurityPlane`. `record_facet_principal` is kernel-internal composition, not an extension point) |
| `dotmac_kernel.planes` | `ModulePlane`, `ModulePlaneSelection`, `ModulePlaneSelectionError`, `install_module_plane_selections`, `installed_module_plane_selections`, `selected_module_planes`, `supported_plane_sets`, `validate_module_plane_selections` (explicit per-module persistence-plane composition; ADR-0028) |
| `dotmac_kernel.platform_auth` | `require_platform_admin`, `require_platform_web_auth`, `platform_auth_router`, `PLATFORM_AUDIENCE`, `PLATFORM_COOKIE`, `PLATFORM_LOGIN_PATH`, `PLATFORM_COOKIE_AUTHENTICATION` |
| `dotmac_kernel.product_manifest` | `PRODUCT_MANIFEST_SCHEMA`, `ProductManifestSnapshot`, `ProductManifestError`, `ProductManifestDigestMismatchError` (canonical release-bound product/capability document; also top-level) |
| `dotmac_kernel.product_database_catalog` | `PRODUCT_DATABASE_CATALOG_SCHEMA`, typed owner/plane/relation/column/type declarations, `ModuleDatabaseCatalogContributionV1`, `HostDatabaseCatalogFragmentV1`, `ProductDatabaseCatalogSnapshot`, and its strict parser/errors (canonical release-bound database structure; also top-level) |
| `dotmac_kernel.database_catalog_comparator` | typed PostgreSQL tables/columns observation, pure module/product comparison, digest-bound verification, and its stable observation/comparator IDs (also top-level) |
| `dotmac_kernel.monitoring.errors` | `SENDER_GROUP`, `install_error_reports`, `scrub_event`, `uninstall_error_reports` |
| `dotmac_kernel.monitoring.outbound` | `enable_outbound_metrics`, `outbound_call`, `record_outbound_call` |
| `dotmac_kernel.monitoring.tracing` | `flush`, `install_tracing`, `uninstall_tracing` |
| `dotmac_kernel.providers` | re-exports the provisioning surface (see below) |
| `dotmac_kernel.providers.provisioning` | `ProvisioningProvider`, `ProvisioningRequest`, `ProvisioningStep`, `PlanResult`, `ApplyResult`, `ObserveResult`, `ProvisioningStatus`, `StepStatus`, `ProvisioningError`, `ProvisioningRetryableError`, `ProvisioningTerminalError`, `ProvisioningPlanError`, `ProvisioningApplyError`, `ProvisioningCancelled` |
| `dotmac_kernel.query` | `apply_pagination`, `escape_like`, `pagination_context` |
| `dotmac_kernel.semantic_encoding` | `encode`, `encode_fields`, `encode_ordered`, `encode_unordered`, `digest_of`, `ABSENT`, `CANONICAL_ALGORITHM`, `CanonicalEncodingError`, `canonical_decimal`, `canonical_instant` (the length-prefixed, self-describing encoding every `cv1:` digest is taken over. `encode_ordered` accepts VALUES and therefore frames a `bytes` value with the same `x` tag as `encode`; already-encoded frame composition is kernel-internal. The ENCODING is the contract: a change to produced bytes changes every digest computed from them, so it moves only with a called-out break) |
| `dotmac_kernel.security` | `hash_password`, `verify_password`, `password_needs_rehash`, `hash_token`, `issue_access_token`, `decode_access_token` |
| `dotmac_kernel.status_vocabulary` | `StatusVocabularySpec`, `StatusState`, `StatusVocabularyRegistry`, `StatusPresentation`, `STATUS_TONES`, `UNKNOWN`, `UNKNOWN_CODE`, `StatusVocabularyError`, `DuplicateStatusVocabularyError`, `UndeclaredStatusVocabularyError`, `UndeclaredStatusError`, `StatusVocabulariesNotInstalledError` (status vocabulary registry; see "Manifest declaration catalogues" below) |
| `dotmac_kernel.setting_domains` | `SettingDomainRegistry`, `SettingDomainsNotInstalledError`, `DuplicateSettingDomainError`, `UndeclaredSettingDomainError`, `install_setting_domains`, `active_setting_domains` |
| `dotmac_kernel.settings_models` | `SettingDomain`, `SettingValueType`, `DomainSetting`, `KERNEL_SETTING_DOMAINS` |
| `dotmac_kernel.settings_resolver` | `SettingSpec`, `register_specs`, `resolve`, `resolve_strict`, `resolve_value`, `StrictSettingResolutionError`, `StrictSettingResolutionReason` |
| `dotmac_kernel.settings_cache` | `MISS`, `install_settings_cache`, `active_settings_cache`, `cached`, `store_resolved`, `invalidate`, `setting_cache_key`, `setting_key_prefix` (scoped read cache for resolved settings; OFF until a store is installed) |
| `dotmac_kernel.settings_crypto` | `ENCRYPTED_PREFIX`, `DEFAULT_KEY_ID`, `KEYRING_ENV_VAR`, `KEY_ENV_VAR`, `KEY_FILE_ENV_VAR`, `EncryptionKey`, `KeyStatus`, `Keyring`, `KeyringError`, `SettingsEncryptionError`, `encrypt_value`, `decrypt_value`, `encrypted_key_id`, `encryption_configured`, `is_encrypted`, `keyring`, `reencrypt_secrets` (at-rest encryption of secret settings, with a rotatable keyring; needs the `settings-crypto` extra) |
| `dotmac_kernel.settings_admin` | `all_specs`, `get_spec`, `resolve_with_source`, `upsert_by_key`, `ensure_by_key`, `validate_spec_value` |
| `dotmac_kernel.templating` | `render`, `compose_templates`, `validate_template_names`, `install_surface_globals`, `install_stylesheets`, `static_dir`, `use_assembly_templates` |
| `dotmac_kernel.testing` | `create_test_engine`, `isolated_session`, `assembly_test_client`, `FakeClock`, `FakeSeeder`, `InMemoryRateLimitStore`, `fake_branding`, `FakeProvisioningProvider`, `check_provisioning_provider_contract`, `FakeLicenceSigner` (see "Testing kit" below) |
| `dotmac_kernel.testing.harness` | `create_test_engine`, `isolated_session`, `assembly_test_client` |
| `dotmac_kernel.testing.fakes` | `FakeClock`, `FakeSeeder`, `InMemoryRateLimitStore`, `fake_branding` |
| `dotmac_kernel.testing.licensing` | `FakeLicenceSigner` (ephemeral in-memory Ed25519 test signer — the ONLY signer in the kernel; needs the `cryptography` dependency at instantiation) |
| `dotmac_kernel.testing.provisioning` | `FakeProvisioningProvider`, `check_provisioning_provider_contract` |
| `dotmac_kernel.testing.route_inventory` | `route_inventory` (sorted `(method, path, name)` of every mounted route, for an assembly's committed snapshot test) |
| `dotmac_kernel.testing.surface_conformance` | `assert_surface_conformance`, `check_surface_conformance`, `ConformanceReport`, `SurfaceConformanceError`, `DEFAULT_PREFIXES` (boots a module's surfaces under `/admin` and `/` facets; kernel permission/machine-scope guard on every route matched by function identity, CSRF on mutations, named-route navigation, no absolute template URLs, template namespace isolation; `public_routes=` for declared entry routes) |
| `dotmac_kernel.web_deps` | `require_web_party`, `require_web_auth`, `require_web_permission`, `TENANT_COOKIE_AUTHENTICATION`, `TenantCookieAuthenticationProvider`, `is_secure_request`, `safe_next_url`, `WebAuthRedirect` |
| `dotmac_kernel.web_surfaces` | The interactive-browser composition contract: `WebFacetMount`, `WebSurfaceContribution`, `WebSurfaceRegistry`, `AuthenticationProfileBinding`, `BrowserAuthenticationProvider`, `BrowserCredentialTransport`, `BrowserSecurityPlane`, `BrowserSessionPolicy`, `InlineScriptHashV1`, `BrowserDocumentPolicyV1`, browser-capability, template/static namespace, navigation, route-reference, declared-page (`WebPage`, `ResolvedWebPage`) and request `SurfaceContext` types, their validation errors, plus `qualified_route_name`, `surface_route_name` and `surface_path` |
| `dotmac_kernel.choice_says` | `ChoiceSays`, `declared_for`, `sentences` (the sentence a module declares for a choice on a page) |
| `dotmac_kernel.declared_names` | `COLUMN`, `DATA`, `ENTRY`, `EVENT`, `FILES`, `KINDS`, `RECORD`, `RIGHT`, `SIGNAL`, `TABLE`, `Names`, `install_names`, `is_kind`, `wrong_names` (the names a module declares, and the check that each exists) |

### Module manifest and registry (`dotmac_kernel.modules`)

The versioned module declaration and the one authority on whether an installed
module set is coherent (module control-plane directive step 2). Pure and
in-memory, like `capabilities` and `profiles`: it **describes installed code**;
it never grants entitlement and it never deploys anything.

- **`ModuleManifest`** (frozen) — `code`, `version`, `contract_version`,
  `dependencies`, `api_routers`, `web_surfaces`, `capabilities`,
  `permissions`, `audit_actions`, `outbox_event_types`, `status_vocabularies`, `claimed_event_types`
  (those of its event types its own consumer claims), `claimed_event_prefixes`
  (whole families it claims, under its own code), `tasks`, `extension_points`,
  `contributions`, `event_handlers`, `feature_flags`, `setting_domains`,
  `short_code`, `migration_prefix`,
  `migration_branch`, `tables`, `platform_tables`, `core`, `enabled_by_default`,
  `seed`. `code`
  is the stable identifier every other authority references (a dependency edge,
  a profile's required/forbidden set, a capability owner). `version` is the module's own release version;
  `contract_version` is the kernel manifest generation it was built against —
  independent facts, and only the latter gates loading.
  Contract generation 2 declares browser UI through `web_surfaces`; generation
  1's absolute `web_routers` / path-based `nav` remains a supported, bounded
  compatibility shape and cannot be mixed with generation 2. When
  `contract_version` is omitted, the manifest infers generation 1 from legacy
  `web_routers`/`nav`; v2 surfaces and headless manifests infer the current
  generation. An explicitly declared generation is never rewritten.

  The legacy browser adapter has no implicit authorization fallback. An
  assembly composing any generation-1 browser router must explicitly declare a
  `staff_admin` facet with both an authentication profile and an admission
  permission. Missing any of those refuses application construction rather
  than silently broadening `/admin` access.
- **`ModuleRegistry(manifests)`** — construction IS validation, fail-closed on
  all four:
  - a duplicate `code` → `DuplicateModuleError`;
  - a `contract_version` outside `SUPPORTED_MODULE_CONTRACT_VERSIONS` →
    `ModuleContractVersionError` (the kernel's own generation is
    `KERNEL_MODULE_CONTRACT_VERSION`; the supported set is a constructor
    keyword, so supporting two generations is a rollout rather than a flag day);
  - a dependency on a code that is not installed →
    `MissingModuleDependencyError`;
  - a dependency cycle → `ModuleDependencyCycleError`, whose message names the
    actual path (`a -> b -> a`).

  All four share the `ModuleRegistryError` base and are `ValueError`s.
  Construction ALSO assigns database namespaces — it builds a
  `NamespaceRegistry` from the manifests plus the kernel's allocation ledger
  (see "Database namespaces and migration lineage" below), so a contested or
  unallocated namespace raises a `NamespaceError` subclass here too. Read it
  back with `namespaces()`.
- **Deterministic startup order** — `startup_order()` is a pure function of
  (declaration order, dependency edges): dependencies first, **declaration order
  as the tiebreak**. Declaration order, not alphabetical, on purpose: an
  assembly's module list is a deliberate mount order (route matching is
  first-match-wins), so adopting the registry must not silently reorder an
  assembly whose modules declare no dependencies. Same manifests in, same order
  out, every boot.
- **Deployment enablement** — `enabled_codes(disabled)` is the single definition
  of enabled (not in `disabled`, and not `enabled_by_default=False`).
  `enabled_order(disabled)` filters the startup order to those and **fails
  closed if an enabled module depends on one that is not enabled** — installed
  is not sufficient; "dependencies satisfied" means the dependency is running.
- **Inventory** — `inventory(disabled)` returns `ModuleInventoryEntry` rows
  (`code`, `version`, `contract_version`, `dependencies`, `core`, `enabled`,
  `db_schema`, `migration_branch`) sorted by code so two deployments'
  inventories are diffable; `inventory_payload(disabled)` is the JSON-safe
  diagnostics document (`kernel_contract_version`, `modules`, `startup_order`,
  `migration_owners`). The kernel supplies
  the CONTRACT, not an endpoint: public `/health` stays liveness-only and
  discloses none of it, and the authenticated platform diagnostics surface is
  the control plane's own step, composing this payload.
- **Lookup** — `codes()`, `is_installed(code)`, `get(code)` (raising
  `UnknownModuleError`).

**Compatibility with `FeatureManifest`.** `FeatureManifest` remains fully
supported and unchanged. The registry accepts either shape — freely mixed in one
assembly — and adapts a feature via `ModuleManifest.from_feature(manifest, *,
version=UNVERSIONED, contract_version=..., dependencies=(), short_code=None,
migration_prefix=None, migration_branch=None, tables=())`, which carries every
field across and invents nothing (`UNVERSIONED` is `"0.0.0"`, a real sortable
version that reads as "not declared yet"; the keywords let an assembly pin a
version or declare edges for a package it has not migrated). In the other
direction, `ModuleManifest` exposes read-only `name`/`routers` properties
aliasing `code`/`api_routers`, so `mount_features`,
`install_surface_globals`, and `CapabilityCatalogue.from_manifests` take a
module manifest without a call-site change. `AnyManifest` is the union type used
in those signatures.

**Deliberately not declared yet.** The directive's manifest sketch also lists
`settings`, `feature_flags`, `entity_types`, and `health_checks`. Those belong to
later program steps, and the same directive requires CI to fail when "a
declaration has no consumer" — each field lands with the registry code that
derives behavior from it, as `permissions` and `audit_actions` did in step 3
(below).

### Migration database configuration (`dotmac_kernel.migrations.configuration`)

An assembly loads its own migration URL and may explicitly supply a fallback
URL to `select_migration_database_url`. A present nonblank migration URL wins
unchanged; a supplied blank value raises `ValueError` even when a fallback is
available. Only `None` permits a supplied nonblank fallback; absent or blank
fallback material also raises. Refusals never quote URL material.
`set_alembic_database_url(config, database_url=selected_url)` escapes percent
signs at `set_main_option`; Alembic reads the original URL back for online and
offline use. This module imports no settings or ORM and constructs no database
runtime. It does not authorize the selected database role or choose a product's
fallback policy. Products retain their database planes, prerequisites, engine,
session and runtime transaction owners.

### Database namespaces and migration lineage (`dotmac_kernel.namespaces`, `dotmac_kernel.migrations.gate`, `dotmac_kernel.migrations.catalog`)

ADR-0006 **D1**. One immutable Postgres schema and one immutable migration
lineage identity per **stateful** module; a **stateless** module declares none.

**Schema assignment.** A stateful module declares a `short_code` on its
manifest; its schema is the derived, read-only `ModuleManifest.db_schema`,
always `mod_<short_code>` and always built through `module_schema()`. It is
never inferred from `code`, `name`, or any brand string, and there is no
settable schema attribute to re-point at runtime. `public` (`HOST_SCHEMA`)
stays the **compatibility** namespace of the kernel and the one host assembly
and is not available to installable modules — claiming it raises
`HostSchemaClaimError`.

**Full qualification.** Module models, migrations, foreign keys, policies,
functions and raw SQL name their schema explicitly; nothing may rely on
`search_path`, which is connection state anything can change. `qualified()`
builds `schema.table`; `schema_table_args(schema)` is the `__table_args__`
fragment that binds a SQLAlchemy model to a module schema.

**Migration identity.** Each owner receives an immutable, globally unique short
`prefix` and `branch_label`. Revision ids are `<prefix>_<sequence>_<slug>`,
built by `revision_id()`, which **raises rather than truncating** past
`MAX_REVISION_ID_LENGTH` — Alembic declares `alembic_version.version_num` as
`String(32)`, so an over-long id fails at `alembic upgrade` against a real
database, not at authoring time. Each module lineage has its own base and
branch label; cross-lineage ordering uses `depends_on`, never `down_revision`.

**Where immutability is enforced.** `MIGRATION_OWNER_LEDGER` is the checked-in,
kernel-shipped allocation record — the kernel is the shared dependency, so this
is the one table where "globally unique across Dotmac repos" can be true.
`NamespaceRegistry.from_manifests` validates the entire ledger even when an
allocated owner is not installed, then refuses a stateful module absent from it
(`UnallocatedNamespaceError`) or differing from it in schema, prefix or branch
label (`NamespaceAllocationError`). Changing a row is therefore a visible
kernel diff plus a release.

**Allocated module namespaces**, as of `0.1.0a88`. Each row is permanent: a
namespace that moves is a data-loss event, so an entry is never repointed and a
retired prefix is never reused.

| Module | Schema | Prefix | Branch label |
|---|---|---|---|
| `template_studio` | `mod_tstudio` | `ts` | `template_studio` |
| `learning` | `mod_learning` | `lr` | `learning` |
| `money_flows` | `mod_mflows` | `mf` | `money_flows` |
| `staff_loans` | `mod_sloans` | `sl` | `staff_loans` |
| `leave` | `mod_leave` | `lv` | `leave` |
| `leases` | `mod_leases` | `le` | `leases` |
| `attendance` | `mod_attend` | `atn` | `attendance` |
| `hr_lifecycle` | `mod_hrlife` | `hl` | `hr_lifecycle` |
| `performance` | `mod_perf` | `pf` | `performance` |
| `recruitment` | `mod_recruit` | `rt` | `recruitment` |
| `employee_relations` | `mod_emprel` | `er` | `employee_relations` |
| `calendar` | `mod_calendar` | `cd` | `calendar` |
| `fleet` | `mod_fleet` | `fl` | `fleet` |
| `help_centre` | `mod_helpctr` | `hc` | `help_centre` |
| `webhooks` | `mod_webhooks` | `wh` | `webhooks` |
| `notifications` | `mod_notify` | `nf` | `notifications` |
| `reporting` | `mod_reporting` | `rp` | `reporting` |
| `custom_fields` | `mod_custfld` | `cf` | `custom_fields` |
| `ticketing` | `mod_tkt` | `tk` | `ticketing` |
| `release_catalog` | `mod_rel` | `rl` | `release_catalog` |
| `entitlement_allocation` | `mod_ealloc` | `ea` | `entitlement_allocation` |
| `application_directory` | `mod_appdir` | `ad` | `application_directory` |
| `files` | `mod_files` | `fi` | `files` |
| `imports` | `mod_imports` | `im` | `imports` |
| `integration` | `mod_intg` | `ig` | `integration` |
| `approvals` | `mod_approvals` | `ap` | `approvals` |
| `numbering` | `mod_numbering` | `nu` | `numbering` |
| `people` | `mod_people` | `pe` | `people` |
| `campaigns` | `mod_campaigns` | `ca` | `campaigns` |
| `durable_timers` | `mod_timers` | `dt` | `durable_timers` |
| `commercial_agreements` | `mod_agreements` | `cg` | `commercial_agreements` |
| `licensing` | `mod_licensing` | `li` | `licensing` |
| `deployment_control` | `mod_deploy` | `dc` | `deployment_control` |
| `brand_profiles` | `mod_brand` | `bp` | `brand_profiles` |
| `media_observations` | `mod_mediaobs` | `mo` | `media_observations` |
| `content` | `mod_content` | `ct` | `content` |
| `publishing` | `mod_publishing` | `pb` | `publishing` |
| `sites` | `mod_sites` | `si` | `sites` |
| `inventory` | `mod_inventory` | `iv` | `inventory` |
| `assets` | `mod_assets` | `as` | `assets` |
| `ipam` | `mod_ipam` | `ip` | `ipam` |
| `network_inventory` | `mod_netinv` | `ni` | `network_inventory` |
| `network_observability` | `mod_netobs` | `no` | `network_observability` |
| `network_topology` | `mod_nettop` | `nt` | `network_topology` |
| `network_assurance` | `mod_netassure` | `na` | `network_assurance` |
| `network_control` | `mod_netctrl` | `nc` | `network_control` |
| `fiber_plant` | `mod_fiber` | `fp` | `fiber_plant` |
| `network_access` | `mod_netaccess` | `nac` | `network_access` |
| `pon_access` | `mod_pon` | `pn` | `pon_access` |
| `positioning` | `mod_pos` | `po` | `positioning` |
| `referrals` | `mod_referrals` | `rf` | `referrals` |
| `reseller_management` | `mod_reseller` | `rm` | `reseller_management` |
| `accounting` | `mod_accounting` | `ac` | `accounting` |
| `analytics` | `mod_analytics` | `ay` | `analytics` |
| `banking` | `mod_banking` | `bk` | `banking` |
| `documents` | `mod_documents` | `do` | `documents` |
| `expenses` | `mod_expenses` | `ex` | `expenses` |
| `finance` | `mod_finance` | `fn` | `finance` |
| `inbox` | `mod_inbox` | `ib` | `inbox` |
| `party` | `mod_party` | `pt` | `party` |
| `payables` | `mod_payables` | `pa` | `payables` |
| `payroll` | `mod_payroll` | `py` | `payroll` |
| `procurement` | `mod_procurement` | `pc` | `procurement` |
| `projects` | `mod_projects` | `pj` | `projects` |
| `records` | `mod_records` | `re` | `records` |
| `surveys` | `mod_surveys` | `sv` | `surveys` |
| `tax` | `mod_tax` | `tx` | `tax` |
| `work_orders` | `mod_workorders` | `wo` | `work_orders` |
| `web_analytics` | `mod_webanalytics` | `wa` | `web_analytics` |
| `fulfillment` | `mod_fulfillment` | `fu` | `fulfillment` |
| `sales` | `mod_sales` | `sa` | `sales` |
| `support_access` | `mod_supportaccess` | `sup` | `support_access` |
| `service_access_policy` | `mod_serviceaccess` | `sap` | `service_access_policy` |
| `forms` | `mod_forms` | `fm` | `forms` |
| `workflow_runtime` | `mod_workflow` | `wr` | `workflow_runtime` |
| `platform_health` | `mod_health` | `ph` | `platform_health` |
| `remote_access` | `mod_remoteaccess` | `ra` | `remote_access` |
| `compliance_reporting` | `mod_compliance` | `cr` | `compliance_reporting` |
| `ai_operations` | `mod_aiops` | `ao` | `ai_operations` |
| `billing` | `mod_billing` | `bi` | `billing` |
| `collections` | `mod_coll` | `cl` | `collections` |
| `orders` | `mod_orders` | `or` | `orders` |
| `subscriptions` | `mod_subscriptions` | `su` | `subscriptions` |
| `customers` | `mod_customers` | `cu` | `customers` |
| `service_catalog` | `mod_svc_cat` | `sc` | `service_catalog` |
| `qualification` | `mod_qual` | `qu` | `qualification` |
| `services` | `mod_services` | `se` | `services` |
| `usage` | `mod_usage` | `us` | `usage` |
| `usage_rating` | `mod_usage_rate` | `ur` | `usage_rating` |
| `inbox_operations` | `mod_inbox_ops` | `io` | `inbox_operations` |
| `workforce` | `mod_workforce` | `wf` | `workforce` |
| `fx_policy` | `mod_fx_policy` | `fx` | `fx_policy` |
| `service_orders` | `mod_serviceorders` | `so` | `service_orders` |
| `payments` | `mod_payments` | `pm` | `payments` |
| `service_changes` | `mod_servicechanges` | `sch` | `service_changes` |
| `operational_escalations` | `mod_escalations` | `oe` | `operational_escalations` |
| `domains` | `mod_domains` | `dn` | `domains` |
| `hosting` | `mod_hosting` | `hs` | `hosting` |

Adding a row is an allocation, not a facility — it adds no kernel behaviour and
nothing consumes it but the module it names. That distinction is what makes an
allocation compatible with ADR-0017's moratorium; see ADR-0021 §7.

**`NamespaceRegistry`** is construction-is-validation and rejects a duplicate
schema claim (`DuplicateSchemaError`), migration prefix
(`DuplicateMigrationPrefixError`), branch label (`DuplicateBranchLabelError`)
or table (`DuplicateTableOwnerError`). `ModuleRegistry` builds one during its
own construction and exposes it via `namespaces()`.

**The composed CI gate** (`dotmac_kernel.migrations.gate.run_gate`) is the
build-time enforcement: it loads every selected version location — resolved
from the deployment's own Alembic config via `version_locations_from_ini()` —
and rejects duplicate revisions, unregistered or mismatched prefixes,
duplicate/foreign branch labels, duplicate schema claims and duplicate table
ownership, plus lineage-root, `down_revision`-crossing, id-length and
`schema=` qualification faults. The scanner follows local `upgrade()` helpers,
understands typed Alembic metadata and D1 schema constants, checks inline and
imperative foreign keys, and rejects schema-qualified writes aimed at another
owner. It is a pure **AST** scan: nothing is imported and no database is
touched, so it runs in the same cheap CI step as lint and fails **before an
image can be built**. Locations are attributed to owners through the lineage
root's branch label, which is also what makes an `alembic_version` row
explainable (`GateReport.attribution`).

### Logical migration prerequisites (`dotmac_kernel.prerequisites`, `dotmac_kernel.migrations.verify`)

`TENANT_AUDIT_LOG_V1` names the existing tenant audit storage contract, separately
from platform audit. Its verifier checks the current 18 columns, historical
nullability, defaults, keys/indexes, forced tenant RLS and effective append-only
online privileges. The reference assembly binds it to `0029_audit_history_shape`;
provider stamps alone are insufficient. The verifier accepts the canonical Kernel
0001 or the schema-qualified 0037 tenant helper body and scalar-UUID, PL/pgSQL,
STABLE, SECURITY INVOKER, no-function-local-configuration posture
(`outbox_relay.v1`, bound at 0037, additionally requires the 0037 body). Alternate helper implementations need
separate provider qualification; marker words alone cannot establish isolation.
Verification reads catalogs without changing caller tenant settings or owning
transaction outcomes. The writer's action registry and explicit
trusted actor/source admission remain separate runtime contracts. This source
addition introduces no audit DDL. Existing consumers convert only after a
sufficient Kernel is published and installed qualification proves their floors.

A module lineage that needs another lineage's *effects* declares those effects,
not a revision. ADR-0006 D1 originally said cross-lineage ordering used
`depends_on`; the 2026-08-13 amendment replaced that, because a physical edge is
a claim about a deployment the module has never seen. `dotmac-files` naming
`0001_initial_tenant_schema` was true in the reference assembly and false in ERP,
which hosts `public.tenants` in its own lineage and can never run kernel `0001`.

Three declaration points, one per role:

- a module declares `ModuleManifest.requires` — the effects it needs;
- the supplying lineage declares `MigrationOwner.provides`;
- the **assembly** declares `PrerequisiteBinding`s mapping effect → revision, and
  installs them from its Alembic `env.py` via `install_prerequisite_bindings()`.
  The kernel ships no binding: only the assembly knows which of its revisions
  supplies an effect.

The requiring migration then calls `resolve_depends_on(REQUIRES)` at module
scope, which returns a real `depends_on` tuple — **Alembic orders exactly as it
always did**; only the author of the edge changed — and
`require_prerequisites(op.get_bind(), REQUIRES)` at the top of `upgrade()`, which
proves the effects against the live catalog before any DDL. A **stamped** or
aliased provider fails there, because stamping writes no columns.

The vocabulary is an open **registry, never an enum** (ADR-0008): the kernel
ships `tenant_scope_catalog.v1`, `module_database_roles.v1`,
`party_person_catalog.v1`, `idempotency_ledger.v1`, `outbox_relay.v1` and
`platform_audit_log.v1`; a product adds its own with
`register_prerequisites()`, and `register_verifier()` for the proof — an effect
that cannot be proven must not be silently assumed. A changed contract is a new
`.vN`, never a redefinition, because every existing binding was accepted against
the old one.

The last two are RUNTIME effects, and they read differently from the first two:
nothing in a requiring lineage's DDL touches the at-most-once ledger or the
outbox relay, so an undeclared consumer migrates cleanly and fails on its first
guarded call or first claim. Each names BOTH planes in one spec, because the
kernel publishes both entry points from one module — a consumer cannot take the
tenant half without linking code that references the platform table.
`outbox_relay.v1` also verifies PRIVILEGE, not only shape: the claim is
cross-tenant by design, so it is reachable only through `SECURITY DEFINER`
functions owned by `app_admin` with `search_path = pg_catalog, pg_temp` (pg_temp last; the empty path was the
contract before kernel 0037 and is now refused), executable by the
dispatcher role and not by `PUBLIC`, and that role holds no table or column
privilege on either relay table.

**Plane intent is not provider availability (ADR-0028, since a61).** A module
with independently installable planes declares common `requires`,
`tenant_requires`, `platform_requires`, and its `supported_plane_sets`. The
assembly selects one set with `ProductAssemblySpec.module_planes`; omission is
an error for a selectable module. Its migration uses
`resolve_depends_on(common, module=..., tenant=..., platform=...)` and
`selected_module_planes(module)`. Every requirement of the selected planes is
mandatory. This distinction is load-bearing where a platform-only product
physically composes kernel 0001 and therefore truthfully has a tenant catalogue:
the binding supplies the effect, but cannot opt tenant tables into that product.
Alembic graph commands skip `env.py`; alongside `DOTMAC_MIGRATION_BINDINGS`, set
`DOTMAC_MODULE_PLANE_SELECTIONS=module.path:ATTRIBUTE` to point at the same typed
selection sequence that `ProductAssemblySpec` receives. The composed gate also
refuses a selectable lineage whose reachable `upgrade()` path does not consume
its own selection.

**The post-migration live-catalog gate**
(`dotmac_kernel.migrations.catalog.audit_live_schemas`) applies the kernel's
RLS/grant contract across every registered module schema after migrations run.
It is deliberately split into parameterised SQL builders (`catalog_queries()`;
`:schema` is always a bind parameter) and a pure decision function
(`audit_snapshot(SchemaSnapshot)`), so the contract is exercisable from
synthetic snapshots without Postgres.

**Two planes, two contracts (ADR-0023, since `0.1.0a53`).** The rules above are
the TENANT contract, and they are what a module schema gets by default. A module
that genuinely operates in both security contexts declares its control-plane
tables in `ModuleManifest.platform_tables`, surfaced by
`NamespaceRegistry.declared_platform_tables(schema)`; `declared_tables(schema)`
remains the full ownership set across BOTH planes. A declared platform table
must have no `tenant_id`, no RLS at all (not even ENABLEd-with-no-policy, which
denies every row while reading as protected), and no privilege held by the
tenant application role across **all seven** table privileges or their
column-level forms — on that plane the REVOKE is the isolation, so it is checked
as strictly as a policy is on the other side. It must also be reachable by
`DEFAULT_PLATFORM_ROLE`: the role needs schema `USAGE` and at least one of
`SELECT`, `INSERT`, `UPDATE` or `DELETE` on each platform table. Holding only
`REFERENCES`, `TRIGGER` or `TRUNCATE` does not make an ordinary row-access path
usable; declared-and-unusable is a violation too. No foreign key **whose source
table is in the audited schema** may cross the two planes —
a product-owned link table in another schema is outside this gate's reach and is
unmonitored rather than exempt. The classification is declared, never inferred
from a missing
`tenant_id`: a tenant table that merely forgot its column would otherwise
reclassify itself and lose isolation silently. **Additive** — a module declaring
no `platform_tables` is audited exactly as before.

**Two grandfathered lineages.** `kernel` and `assembly` predate D1; their
revision ids are already recorded in live `alembic_version` rows, so
`MigrationOwner.legacy_revision_pattern` keeps their original format and
exempts them from the strict id and `schema=` rules. Their tables legitimately
live in `public`. Every installable module gets the strict rules.

### Manifest declaration catalogues

Siblings of `dotmac_kernel.capabilities.CapabilityCatalogue` and
`dotmac_kernel.flags.FlagCatalogue` — same shape, same fail-closed posture, same
invariant: **a code is declared by exactly one module's manifest and may never be
invented anywhere else.** Pure and in-memory; no engine, no I/O.

**ADR-0008 makes this the standard.** A kernel-level vocabulary whose members
belong to modules is declared on manifests and validated by a registry — never
enumerated by the kernel as an enum or a fixed list, and never pinned by a CHECK
constraint on the backing column. A new vocabulary ships its declaration and
real consumer together; an inert manifest field is not a compatibility surface.

- **`PermissionSpec(code, description="", default_roles=("admin",))`** — one
  permission a module owns. `default_roles` is the code-declared default binding
  (the role slugs whose holders satisfy it), the same relationship a
  `SettingSpec.default` has to a `domain_settings` row; it must be non-empty.
- **`PermissionCatalogue.from_manifests(manifests)`** — construction IS
  validation: a code declared by two modules raises `DuplicatePermissionError`.
  `require(code)` returns the declared spec or raises
  `UndeclaredPermissionError`; `is_declared`/`spec`/`owner`/`codes` read it.
- **`PermissionPlan.from_manifests(manifests, profiles, roles)`** — compiles those
  module-owned definitions separately from the assembly's `RoleDefinition`s
  and versioned product-role baselines. Profiles may reference only declared
  roles and permissions, two profiles may not own the same baseline grant, and
  a permission with no baseline role is valid. The normalized document has a
  schema-versioned SHA-256 digest. `diff(PermissionState(...))` returns only
  permission, explicitly authorized role, and grant inserts. Existing
  descriptions, operator grants, unknown permissions, roles, and links are
  preserved; implicit missing roles and inactive desired state are conflicts.
  There is deliberately no reactivation, update, revoke, rename, or delete.
- **`AuditActionRegistry.from_manifests(manifests)`** — the same, for the
  free-text-no-longer `audit_events.action` vocabulary:
  `DuplicateAuditActionError` on two owners, `require(action)` raising
  `UndeclaredAuditActionError`, plus `is_declared`/`owner`/`actions`.
- **`OutboxEventTypeRegistry.from_manifests(manifests)`** — the same for durable
  routing codes. The consuming module declares the code; producers call
  `require(event_type)` before enqueueing so a typo cannot create an event no
  installed consumer owns. The outbox column remains plain text.
- **`SettingDomainRegistry.from_manifests(manifests)`** — the same again, for
  `domain_settings.domain`: `DuplicateSettingDomainError`, `require(domain)`
  returning a `SettingDomain` or raising `UndeclaredSettingDomainError`, plus
  `is_declared`/`owner`/`domains`. **`SettingDomain` is an open `str` subclass,
  not an enum** — a kernel cannot enumerate its consumers' domains (this repo
  declares five; `dotmac_erp` runs twenty-one), so the column is a plain
  `String(120)` and correctness comes from the write boundary. Kernel-owned
  domains are bound as class attributes (`SettingDomain.branding`); a product
  constructs its own (`SettingDomain("payroll")`).
- **`provisioning_participants`** — a bare-code declaration carried on both
  manifest shapes and consumed by
  `dotmac_fulfillment.participants.ParticipantRegistry`; the kernel never owns
  a provider or participant list.
- **`charge_models` / `obligation_sources`** — independent bare-code
  declarations carried on both manifest shapes and consumed by
  `dotmac_subscriptions.vocabulary.SubscriptionVocabularyRegistry`; the kernel
  never owns a charge model or business-source list.
- **Process-active install.** `install_permissions` / `install_audit_actions` /
  `install_outbox_event_types` / `install_setting_domains` set the process-active
  catalogue and registries; `active_permissions` / `active_audit_actions` /
  `active_outbox_event_types` / `active_setting_domains` read
  them. `create_app` installs all of them from the INSTALLED module set before
  mounting anything. Permissions default to EMPTY so an uninstalled
  authorization catalogue denies safely. Audit actions, outbox event types and setting domains
  distinguish NOT INSTALLED (`AuditActionsNotInstalledError` /
  `OutboxEventTypesNotInstalledError` / `SettingDomainsNotInstalledError`) from INSTALLED-EMPTY (every write is
  undeclared) — an uninstalled write-path registry would otherwise reject writes
  inside the caller's transaction and turn a wiring mistake into a failed
  business operation. A consumer that builds an app by hand (a test mounting a
  router on a bare `FastAPI()`) must install them itself, exactly as it must call
  `install_surface_globals`.

`ProductAssemblySpec.role_definitions` and `role_grant_profiles` carry the
assembly-owned role vocabulary and profiles.
`create_app` compiles the installed manifests and those profiles, exposes the
read-only result as `app.state.permission_plan`, and uses it for mounted-route
declaredness validation. It performs no permission provisioning write. During
the compatibility window, `authorize_party` continues to decide requests from
`PermissionSpec.default_roles`; adding or omitting profiles therefore does not
change authorization behavior by itself.

**The consumers, which is why the fields exist at all:**

- `dotmac_kernel.deps.require_permission(code)` is the route guard. It resolves
  the declared spec at request time and requires the actor to hold one of its
  `default_roles`, 403 otherwise — a strict generalisation of `require_role`,
  which remains supported and is the raw role check underneath. The returned
  dependency carries the code, and `create_app` walks every MOUNTED route and
  raises `UndeclaredPermissionError` at boot if any references a code the
  catalogue does not declare.
- `dotmac_kernel.deps.authorize_party(db, *, tenant, party, code)` is that same
  decision with the authentication removed: an already-established party, a
  declared code, a bool. It is what `require_permission` is built from, and the
  seam for a consumer whose actors do not arrive by bearer header. It raises
  `UndeclaredPermissionError` rather than returning `False`, because "the
  question is not real" and "asked and refused" must not collapse into one
  answer.
- `dotmac_kernel.deps.permission_guard(code, *, authenticated_party, denied)`
  builds a route dependency over `authorize_party` for any authentication.
  `authenticated_party` is a dependency returning a `Party` — the kernel never
  learns which cookie or header proved it — and `denied` turns a refusal into
  the surface's own response. Guards built here are stamped with the code, so an
  assembly's own guard keeps the boot-time declaration check rather than trading
  it away for a runtime 500.

  **`denied` must not redirect to login.** It runs only after
  `authenticated_party` has succeeded, so the actor is already signed in;
  sending them to login is advice they cannot act on and loops once the login
  page finds a valid session. Unauthenticated is the other seam's job. A portal
  that wants a branded refusal renders a 403 — still a refusal.

  **This is the supported way for an assembly with its own session cookie to
  authorize.** Re-implementing the role query locally is not: a private copy is
  the one that will not receive the next fix to the tenant scoping or the join.
- `dotmac_kernel.audit.write_audit_event` and `write_platform_audit_event`
  validate `action` against the active registry **before** adding anything to
  the session, so a rejected write leaves no partial state. Platform actions
  are owned by the installable control-plane modules that call the writer and
  are declared through their `ModuleManifest.audit_actions` entries.
- `dotmac_durable_timers.schedule_timer` validates its output routing code
  against `active_outbox_event_types()` before it takes a lock or adds rows.
  Timer mechanics therefore remain provider-neutral while the consuming
  module remains the sole owner of whether an event type exists.

#### Route page declarations and status vocabularies (unreleased)

- `WebSurfaceContribution.pages` declares `WebPage(route_name, title)` for a
  surface's GET routes. A `WebNavItem` with `label=None` derives its label from
  the page, and a nav item may not carry its own label for a route that has a
  page (one name, declared once). Registration refuses a page naming a missing
  or non-GET route, two pages for one route, a label-less nav item with no page,
  and two pages in one facet with the same title or message id. The runtime
  sets `SurfaceContext.page` from the matched route and `render()` injects it as
  `page_title`; a route that also passes `page_title` for a declared page is
  refused with `ValueError`. Breadcrumb parents and icons are not yet declared.
- `ModuleManifest.status_vocabularies` declares `StatusVocabularySpec` (states
  with a label and one of five tones, plus an optional `absent` state). The
  tone set is closed (`STATUS_TONES`, backed by the `--dmui-status-*` tokens)
  and is not a declaration registry. `create_app` builds the registry on
  `app.state.status_vocabulary_registry`; the `status_of(vocabulary, value)`
  template global resolves a stored value. An undeclared value raises
  `UndeclaredStatusError`, a non-`str` value (a plain `Enum`) raises
  `TypeError`, `None` maps to the vocabulary's `absent` state when it declares
  one and otherwise to the kernel-owned neutral `unknown` state, and the stored
  string `"unknown"` always maps to that same `unknown` state, which no module
  may redeclare.
- `check_surface_conformance(..., template_dirs=...)` accepts extra template
  roots (for example `dotmac_ui.template_dir()`) so a surface template may
  reference a component namespace the assembly composes.

#### Audit actor and time contract

The tenant audit actor is the canonical `(actor_type, actor_id)` pair.
`actor_party_id` is optional accountability enrichment and `actor_label` is a
write-time display snapshot; neither replaces the pair. `ACTOR_TYPES` is the
closed, kernel-owned semantic set `system`, `user`, `service`, and `api_key`.
It is deliberately not a module declaration registry: modules own audit action
codes, while the kernel owns how an actor identity is interpreted. The backing
column remains a plain string so a future versioned kernel addition does not
require PostgreSQL enum surgery in every product database.

`resolve_audit_actor` and `write_audit_event` enforce these meanings:

- `system` may omit an identifier when no component or job can be named;
- `user`, `service`, and `api_key` require a non-empty stable identifier;
- `api_key` stores a key ID, never the credential or token;
- `actor_type` is always explicit; every non-system kind also supplies an
  explicit `actor_id`;
- `actor_party_id` never substitutes for either member of the canonical pair —
  it remains optional accountability enrichment; and
- omitting the kind, or omitting a required identifier, raises
  `MissingAuditActorError` instead of fabricating a `system` or `user` actor.

`occurred_at` is domain time. The database supplies `now()` for an ordinary new
event, while a caller supplies an earlier or later value for a reconstruction or
delayed observation. `created_at` is separate server-assigned persistence time
and is not accepted by the writer. Historical unknowns remain NULL.

No actor column in the converging tenant `audit_events` contract gains a foreign
key, so the forensic row survives actor deletion. `platform_audit_events` is a
separate, pre-existing control-plane authority and is not converged by this
release.

### Composing an app: `ProductAssemblySpec` + `create_app`

A product assembly declares itself as a frozen `dotmac_kernel.assembly.ProductAssemblySpec`
(`name`, `modules`, `module_planes`, `setting_defaults`, `branding`, `providers`, `tenancy`,
`platform_surface_enabled`, `web_enabled`, `startup_checks`, `startup_hooks`,
`ui_contract_version`, `web_facets`, `authentication_profiles`,
`browser_capabilities`, `browser_document_policies`, `security_policy`, `disabled_modules`, `assembly_template_dir`,
`assembly_static_dir`, `packaged_static_dirs`, `packaged_template_dirs`,
`stylesheets`, `assembly_migrations`)
and calls `dotmac_kernel.create_app(spec) -> FastAPI` (also reachable as
`from dotmac_kernel import create_app`; it is lazily loaded so `import dotmac_kernel`
stays DB-free). `create_app` wires logging, module-registry validation, the lifespan
(config validation + module seeds), the middleware stack, error handlers, `/health`, the
platform-auth surface, the static mount, and module mounting.
`assembly_template_dir`/`assembly_static_dir` layer the
assembly's own templates/static OVER the kernel's (first-match-wins, via `use_assembly_templates`
and `LayeredStaticFiles`).

`platform_surface_enabled` is independent of `web_enabled`: the former decides
whether the online kernel platform authentication/control-plane routes exist at
all, while the latter decides whether HTML/static surfaces are mounted. The new
contract-v2 platform UI contribution uses the assembly's `platform_admin` facet
when declared. During the migration window, an assembly without one receives a
bounded kernel compatibility facet wired to the existing platform-admin cookie
provider, preserving the formerly direct platform UI without inferring tenant
authorization. Product configuration checks and initialization belong in
`startup_checks` / `startup_hooks`, not in a wrapper that mutates kernel settings
before `create_app`; checks warn in development and fail startup in production,
then sync or async hooks run in declaration order inside the lifespan and any
exception fails startup.

`security_policy=ProductSecurityPolicy(...)` supplies product-owned CSP, COOP,
and CORP defaults to the one kernel-owned security-header middleware. An
operator's `CONTENT_SECURITY_POLICY` value wins over the product CSP only after
validation against the computed strict baseline. Policy values must be single,
Latin-1 HTTP header values, retain every baseline directive, and may only remove
sources; partial policies, new directives, new sources and CR/LF injection fail
application construction. The raw seam is refused entirely if an enabled
surface uses a browser capability with typed `BrowserSecurityRequirement`s.
Only active capability providers contribute those requirements; unused
providers cannot widen CSP, and modules cannot contribute directives or origins.

**Reviewed document scripts.** `browser_document_policies` is an
assembly-owned tuple of `BrowserDocumentPolicyV1(facet, route, inline_scripts)`.
Its `WebRouteRef` must resolve to one authenticated, bounded GET document route;
entry, login/logout, public, unknown, duplicate and path/custom-converter
bindings are refused. Each `InlineScriptHashV1(sha256)` contains the canonical
base64 encoding of exactly 32 SHA-256 digest bytes. The adopter pins reviewed
script bytes in source; this API neither downloads assets nor hashes arbitrary
upstream responses. Empty declarations preserve the existing behavior, and
API-only composition ignores the declarations. Active declarations require the
Kernel security-header writer; disabling it in favor of an external proxy is
refused for this opt-in.

The source gate admits only **FastAPI 0.140.13 and Starlette 1.10.0**, the
actual Academy framework pair. Hosted CI owns qualification of this exact runtime pair. Active
declarations under another or malformed runtime pair refuse construction. The
Kernel's broader dependency range remains supported without this opt-in. Expanding the
feature's qualified runtime requires hosted lifecycle evidence; version-mocked
refusal canaries do not establish that evidence.

The security owner first computes the existing validated global policy `B`.
An opted-in policy requires its `script-src` to be exactly `'self'`; it cannot
reopen an operator's `'none'` decision. Only the bound, authenticated GET's
successful `text/html` response receives a policy with that directive replaced
by the reviewed hashes. Every other directive, including stricter product image
sources, remains unchanged. There are no raw per-route policies, path-prefix
selection, nonce injection, `unsafe-inline`, `unsafe-eval`, wildcard origins,
or changes to frame, worker or WebSocket policy. Authorization and provider
asset ownership remain with the existing owners.

Selection uses the composition's private binding and the exact request scope
after authentication/admission, with the existing facet principal checked against
the bound facet and security plane. An independent first request-scope dependency
encloses the covered request/response boundary; missing or misplaced guards refuse
construction. Missing, spoofed or replayed context, pre-start dependency/endpoint
errors, redirects, other status codes and other response types retain `B`. Existing
downstream CSP fields are preserved and intersected with `B` on a conflict;
they are never stripped to enable a grant. Only byte-identical copies of the
selected policy may be collapsed. Unhandled errors produced outside the
middleware retain their existing framework behavior; this feature does not
claim to add headers after a response has started.

Authentication and admission decisions must be complete before the provider
returns or yields its principal. Cleanup failures after response start cannot
retract already-sent headers and must not produce another response start. Kernel
request sessions commit before the response starts on supported FastAPI versions
(see "Request sessions"); other request-scoped cleanup may still run later. The
hosted compatibility lane captures actual ASGI messages on the installed target
pair; mocked version refusals are separate unit tests.

The disjoint hosted `console-document-policy` job runs the actual-framework
suite in `tests/compatibility`; ordinary unit tests cover metadata refusal and
inactive behavior under the reference lock. A mutation-tested architecture
canary keeps the isolated hash-locked install, full suite selector, execution
evidence and build dependency connected. No skipped test is accepted as
compatibility evidence.

This contract description is not publication or adoption evidence.
Consumer asset pinning, installed-artifact admission and genuine terminal
rendering/WebSocket/input acceptance remain separate gates.

**Presentation-package composition (0.1.0a13).** `packaged_static_dirs` and
`stylesheets` are the two slots an assembly fills to adopt an installed
presentation package — a `dotmac-ui` release, a packaged theme.
`packaged_static_dirs` layers those packages' static directories *under* the
assembly's own and *over* the kernel's, so their assets are reachable;
`stylesheets` adds their compiled CSS URLs to every page's `<head>` (after the
kernel's own links, in declaration order — later wins on equal specificity),
carried in the request-scoped `SurfaceContext`. `install_stylesheets` is the
contract-1 direct-consumer fallback. Both are ignored in API-only mode
(`web_enabled=False`).

The kernel deliberately does not know what fills them. ADR-0006 § 2's corrected
dependency graph has the assembly independently importing the kernel, modules
and presentation packages; `dotmac-ui` imports none of them. These are therefore
anonymous slots: the kernel never imports, names, or resolves a presentation
package (import-linter contract "Kernel must not import the UI package"), and
`stylesheets` takes URLs rather than paths because the assembly owns the mapping
from a package's static directory to a URL.

**Capability enforcement (0.1.0a13).** `require_capability(code)` is the
tenant-entitlement guard; `require_permission(code)` remains the actor guard.
They are different questions and compose on the same route. A capability is
declared as a `CapabilitySpec` on the owning module's manifest — a bare string
is still accepted and means `default_granted=True`. `install_capabilities` /
`active_capabilities` mirror the permission seam, `create_app` installs the
catalogue from the INSTALLED module set, and a mounted route referencing an
undeclared code fails the boot. `provision_tenant` applies
`default_granted_codes()` in the transaction that creates the tenant, so a new
tenant is usable without an operator granting each capability by hand.

**Packaged templates.** Contract-1 `packaged_template_dirs` retains the anonymous
legacy precedence: assembly directory, presentation-package directories, then
kernel. Contract-2 surfaces instead declare `TemplatePackage(namespace, root)`.
The namespace loader resolves before every anonymous layer, so an assembly file
cannot silently shadow module-owned template bytes. No extension-slot override
surface is published yet; absence fails closed. `compose_templates` is the one
loader authority and `create_app` calls it unconditionally, so an empty
composition resets to kernel-only and a second app cannot inherit the previous
loader.

`spec.modules` accepts `ModuleManifest`s and/or `FeatureManifest`s. `create_app`
validates them into a `ModuleRegistry` **before mounting anything** — an
incoherent set raises a `ModuleRegistryError` at boot rather than surfacing as a
mystery 500 — then drives surface globals, mounting, and seeds from that one
deterministic order. The validated registry and its inventory are published on
`app.state.module_registry` / `app.state.module_inventory` for a product's own
health/diagnostics surface.

### Settings: two distinct surfaces

- **Read / declare (general API):** `settings_resolver.{resolve, resolve_strict,
  resolve_value, register_specs, SettingSpec, StrictSettingResolutionError,
  StrictSettingResolutionReason}` + `settings_models.{SettingDomain,
  SettingValueType}`. Any feature reads a value or declares a spec through these.
- **Admin / registry (narrow API):** `dotmac_kernel.settings_admin` — the
  write-path and registry-introspection helpers (`upsert_by_key`, `ensure_by_key`,
  `resolve_with_source`, `validate_spec_value`, `all_specs`, `get_spec`). Import
  these **only** when implementing a settings-admin surface. They are defined in
  `settings_resolver` (so features can reach them without importing another
  feature) but are re-exported here to keep the write path from being mistaken
  for general API.

`resolve_strict(db, spec, *, scope: SettingScope) -> T` is the general read for
decisions that require a fresh validated value. The spec must match the current
registered declaration; the registered declaration, scope kinds and profile
defaults remain authoritative. It shares the normal scope chain and `inherits`
policy, and validates through the same type codec, allowed set, range and
validator. The first active row wins: an invalid or null winner raises instead
of selecting a less-specific row or default. With no active row, the installed
profile default wins over the spec fallback; that candidate must also be usable
and non-null. False, zero and empty strings remain valid when their spec allows
them.

This API bypasses cache reads and writes and selects database columns rather
than ORM identity-map values. It runs under `no_autoflush`, preserves pending
edits and sees explicitly flushed writes. It never opens a session, commits,
rolls back or reads the environment. Freshness is bounded by the caller's
transaction isolation; it does not promise a globally linearized flag flip.
Database, decryption, registry and validation failures refuse with
`StrictSettingResolutionError`. Its fields are `domain`, `key`, `scope_kind`
and a `StrictSettingResolutionReason` enum; no values, scope IDs, SQL parameters
or underlying exception text/chain are exposed. Existing `resolve`,
`resolve_value`, `resolve_with_source` and `resolve_many` retain their cache and
degrade-to-default behavior. The strict API is exported from the supported
`settings_resolver` submodule; no top-level import is required.

### Provisioning provider (`dotmac_kernel.providers.provisioning`)

The one provider seam pulled into the kernel alpha ahead of the general
workstream-5 provider fill (ruling C6): a **product-neutral** provisioning
contract the vendor control plane consumes so it never defines a local
replacement. There are **no cloud, deployment, or fleet specifics** here — only
the shape of the conversation. It is a contract, not a runner
(contracts-not-implementations, same posture as `RateLimitStore`); concrete
providers and fakes live outside the kernel. The canonical import is the
submodule (`from dotmac_kernel.providers.provisioning import
ProvisioningProvider`); `dotmac_kernel.providers` re-exports the same names.

- **Protocol** — `ProvisioningProvider` (`typing.Protocol`, `runtime_checkable`)
  with five methods, all keyed on opaque identifiers:
  - `plan(request: ProvisioningRequest) -> PlanResult` — read-only; diff the
    opaque desired-state `spec` and return ordered steps + a stable `plan_hash`.
  - `apply(request: ProvisioningRequest) -> ApplyResult` — execute the plan;
    idempotent by `operation_id`; may return a partial result.
  - `observe(operation_id: str) -> ObserveResult` — read-only status snapshot.
  - `cancel(operation_id: str) -> ObserveResult` — cooperative cancellation.
  - `compensate(operation_id: str, reason: str) -> CompensationResult` — ask
    the participant to reverse a settled effect; it may refuse, report that the
    effect is not reversible, or require manual work.
- **Input** — `ProvisioningRequest(participant_code, scope, intent_id, spec,
  operation_id=None)`: a manifest-owned open participant code, explicit
  `TenantScope`/`PlatformScope`, opaque intent id, opaque product-neutral
  desired-state `spec` (`Mapping[str, object]`, never interpreted by the
  kernel), and the optional idempotency/resume key.
- **Result types (frozen)** — `PlanResult` (`intent_id`, `plan_hash`, `steps`),
  `ApplyResult` (`intent_id`, `operation_id`, `plan_hash`, `status`, `steps`),
  `ObserveResult` (`intent_id`, `operation_id`, `status`, `steps`, `plan_hash`).
  Steps are `ProvisioningStep(step_id, status, detail)`. `ProvisioningStatus`
  (`PENDING`/`IN_PROGRESS`/`PARTIAL`/`SUCCEEDED`/`FAILED`/`CANCELLED`) and
  `StepStatus` are the status vocabularies. Convenience properties:
  `PlanResult.is_noop`; `ApplyResult.{is_terminal, is_partial, succeeded,
  outstanding_steps}`; `ObserveResult.{is_terminal, outstanding_steps}`;
  `ProvisioningStep.is_settled`.
- **Asynchronous result** — `ProvisioningOutcomeEnvelope` is the typed push
  counterpart to `observe`: it repeats participant, scope, intent and operation
  identity, carries a timezone-aware occurrence time, and classifies the fact
  as succeeded, retryable, reconciliation-required or terminal. A transport
  adapter translates the wire message; it never writes a consumer's tables.
- **Compensation result** — `CompensationResult` carries the same observed
  snapshot plus a disposition of succeeded, refused, not-supported or
  manual-required. Compensation is an explicit participant decision, never a
  guessed inverse operation.
- **Error hierarchy (stable API)** — `ProvisioningError` base with a
  machine-readable `retryable` class attribute (unknown errors fail closed as
  terminal). `ProvisioningRetryableError` (`retryable = True`) means the same
  `operation_id` may be retried/resumed; `ProvisioningTerminalError`
  (`retryable = False`) will not succeed on retry, with `ProvisioningPlanError`
  (invalid spec) and `ProvisioningApplyError` (terminal mid-apply failure) as
  its subclasses; `ProvisioningCancelled` is the cooperative-cancel outcome
  raised by an in-flight `apply`.

**Semantics encoded in the types:** *cancellation* is cooperative
(`cancel()` signals, the operation settles to `CANCELLED`, `apply` may raise
`ProvisioningCancelled`); *retry vs terminal* is the error hierarchy +
`retryable`; *idempotency* is `operation_id` (re-`apply` with a seen id is a
no-op returning the prior `ApplyResult`; a provider derives a stable id from
`(intent_id, plan_hash)` when omitted); *partial results* are the explicit
`PARTIAL` status + per-step breakdown that `observe` / re-`apply` reconcile via
`outstanding_steps`. A concrete `FakeProvisioningProvider` + a parametrized
contract suite are **not** here — they live in `dotmac_kernel.testing`
(see "Testing kit" below).

### Testing kit (`dotmac_kernel.testing`)

The kernel's **supported test kit** — a consumer assembly builds its unit tests
on this instead of hand-rolling a harness. It is public API under this
document's SemVer policy (its HTTP helper needs the `testing` extra:
`pip install dotmac-kernel[testing]`, which adds `httpx`; the engine/session and
fakes work without it). The package re-exports everything from three submodules:

- **`harness`** — the in-memory-SQLite + savepoint-isolation wiring:
  - `create_test_engine(*, tables=...) -> Engine` — a fresh in-memory SQLite
    engine with the selected `Base.metadata` tables created. The **assembly
    must import its own feature models first** so `Base.metadata` is populated;
    a large shared test process should pass its exact table slice so unrelated
    independently installable packages do not consume SQLite's ten schema
    attachments. Omitting `tables` retains the all-imported-tables behavior.
    SQLite has no RLS, so this is for service-logic/unit tests; tenancy is
    proven separately on Postgres.
  - `isolated_session(engine)` — a context-managed session wrapped in an outer
    transaction + restarting SAVEPOINT, so a test rolls back even if service
    code commits.
  - `assembly_test_client(app, *, session)` — a context-managed `TestClient` for
    a `create_app`-built app with `get_db`/`get_platform_db` overridden onto the
    isolated session; overrides are removed on exit. (Needs the `testing` extra.)
- **`fakes`** — deterministic fakes for the seams that exist today (no fakes for
  protocols that do not yet exist): `FakeClock` (advanceable `now()`),
  `FakeSeeder` (a recording/failing `FeatureManifest.seed` hook),
  `InMemoryRateLimitStore` (the shipped `MemoryStore`, re-exported under a
  test-facing name so tests use the SAME store the kernel ships), and
  `fake_branding(**overrides)` (a fixed brand dict).
- **`provisioning`** — `FakeProvisioningProvider` (a deterministic, in-memory
  `ProvisioningProvider` with failure injection, call recording, and
  partial/resume behavior) and `check_provisioning_provider_contract(factory)`,
  the reusable assertion suite a consumer runs against THEIR provider factory to
  prove it honors the protocol's determinism / idempotency / partial-resume /
  cancellation semantics.
- **`licensing`** — `FakeLicenceSigner`: signs licence payloads /
  revocation lists with an **ephemeral, per-instance, in-memory Ed25519 key**
  (the only private key anywhere in the kernel — never persisted, never a real
  issuer key), so vendor-plane and product tests can build valid and
  deliberately-broken envelopes for `dotmac_kernel.licensing` without key
  custody. Instantiation needs the `cryptography` package (the `testing` extra
  now includes it, as does `licensing`).

### Outbox/inbox + idempotent commands (`dotmac_kernel.messaging`)

The kernel primitive for exactly-once command processing and atomic event
emission (WS3). Submodule-only (like `deps`): the write helpers pull in the DB
transaction authority, so `messaging` is NOT re-exported at the DB-free top
level — import it directly (`from dotmac_kernel.messaging import ...`).

- **Idempotent command** — `CommandEnvelope(command_id, command_type, tenant_id,
  payload, actor_party_id=None, correlation_id=None, issued_at=None)` (frozen)
  wraps a command whose `command_id` is its per-tenant idempotency key.
  `process_once(db, envelope, handler) -> ProcessOutcome` runs `handler` (a
  `CommandHandler`, `Callable[[Session, CommandEnvelope], Mapping | None]`) AT
  MOST ONCE per `(tenant_id, command_id)`: the first delivery runs it and records
  the result in the shared idempotency ledger; a later delivery replays that
  result without re-running. `ProcessOutcome(command_id, status, result)` exposes
  `was_duplicate`. Since 0.1.0a33 this is a thin adapter over
  `dotmac_kernel.idempotency` (`scope="inbox"`), not a separate mechanism —
  same signature, same guarantees.
- **Transactional outbox** — `enqueue_event(db, *, tenant_id, event_type,
  payload=None, correlation_id=None) -> OutboxEvent` inserts a `pending` event in
  the CALLER's transaction, so the event persists iff that transaction commits
  (atomic with the state change). A relay (WS3 slice 2) drains pending events
  out-of-band — the named reconciler for the side effect.
- **Platform-scoped idempotent command** — the platform-level counterpart for a
  platform actor operating on platform-level resources (no tenant context, so no
  envelope). `process_once_platform(db, *, command_id, command_type, handler,
  correlation_id=None) -> ProcessOutcome` runs `handler` (a
  `PlatformCommandHandler`, `Callable[[Session], Mapping | None]`) AT MOST ONCE
  per `command_id` ALONE (globally unique, not per-tenant); a later delivery
  replays the result. Also a thin adapter over `dotmac_kernel.idempotency` since
  0.1.0a33.
- **Persisted state** — `OutboxEvent` (tenant-scoped, RLS-protected, kernel
  migration `0008`); `PlatformOutboxEvent` (a PLATFORM catalog table — no
  `tenant_id`, no RLS, grants-not-RLS, kernel migration `0012`); `OutboxStatus`
  (`PENDING`/`CLAIMED`/`SENT`/`FAILED`/`DEAD`). The idempotency ledger moved to
  `dotmac_kernel.idempotency_models` in 0.1.0a33 — see below.

Transaction-authority contract: `process_once` / `process_once_platform` /
`enqueue_event` RECEIVE a `Session` and only `add`/`flush` — they never construct
a session or `commit`/`rollback`; the request (or a `platform_session`) boundary
owns that.

#### Known gap: no retry limit on the unfiltered and platform claims

Only `claim_outbox_batch_by_type` charges an attempt when it takes over an
expired lease (kernel 0038). `claim_outbox_batch` and
`claim_platform_outbox_batch` do not, so an event that kills its worker there is
delivered again without limit. They are left unchanged on purpose: their callers
lease whole batches, and charging a reclaim would also charge rows that were
leased but never started.

| Claim | Still used by |
|---|---|
| `claim_outbox_batch` | `messaging.worker.run_once` / `run_forever` (including `delivery_relay.DispatchRelayTransport` when run alone); an application's own relay that calls the function directly |
| `claim_platform_outbox_batch` | `messaging.platform_worker` (`scripts/run_platform_relay.py`); an application's own platform relay |

#### What `relay_process` needs from an application

- **Database.** The kernel migration chain, through `0038_outbox_relay_process`.
  The process refuses to start until the typed claim charges a reclaimed lease,
  the dispatcher may execute it and `app_user` can read `public.tenants`.
- **Assembly.** `--assembly` needs a `ProductAssemblySpec` that `create_app`
  accepts, with `api_documentation` (and a `surface_selection` under
  `ENVIRONMENT=production`), and at least one handler: a module's
  `event_handlers` or an `EventHandlerRegistry` in its providers.
- **Claimed types.** A module that consumes one of its event types with its own
  claimer declares it in `ModuleManifest.claimed_event_types` (or a family in
  `claimed_event_prefixes`); a handler for
  that type is refused at start, and it is not counted as parked. Two modules
  cannot declare one event type.
- **One claimer.** Never run it beside a relay that uses the unfiltered claim:
  that one would lease this relay's events.

`DATABASE_URL` must be an `app_user`-like login, never the application's own:
the process refuses a login that owns a table or schema, directly or through
membership, or is a member of `app_admin` or `outbox_dispatcher`.

#### Residuals at the attempt limit

- A handler with `manages_transaction=True` may see `dead_letter` after it has
  committed, or while it is in a second transaction. It must check its own state.
- The durable-timers runner uses the relay default of 8 attempts and records no
  completion. A job may declare up to 100 attempts, but 8 expired leases on one
  event dead-letter it without looking; a completed job then gets a false audit
  row and alert, with its next generation already armed.

#### Platform events are not delivered by `relay_process`

`relay_process` delivers the tenant outbox only. Platform delivery would need:

- a type-filtered platform claim that charges a reclaimed lease, and a count of
  unhandled platform events, both `SECURITY DEFINER`, each with a new EXECUTE
  grant to `platform_outbox_dispatcher` (a policy change);
- handlers without a tenant, run on a `platform_api` session, with completion
  recorded by `execute_once_platform` and purged from the platform ledger;
- a platform handler registry, and the same attempt limit in
  `messaging.platform_worker`.

Emitters of platform events that therefore have no handler-registry delivery:
approvals (including its database withdrawal trigger), billing and collections
(platform plane), commercial-agreements, deployment-control, licensing,
durable-timers (platform plane) and the kernel's platform-scope
`settings.changed`. An application that needs them supplies its own transport to
`platform_worker`. `scripts/run_platform_relay.py` still uses
`LoggingPlatformTransport`: it marks events `sent` without any effect.

### At-most-once execution (ADR-0014)

`dotmac_kernel.idempotency` is the ONE owner of "has this been done" — the
ledger, the engine, the conflict rule and the retention sweep. `messaging`'s
`process_once`/`process_once_platform` are adapters over it. Submodule-only, for
the same reason as `messaging`.

- **Run once** — `execute_once(db, *, tenant_id, scope, key, operation,
  operation_name=None, fingerprint=None, correlation_id=None, expires_at=None)
  -> IdempotentOutcome` runs `operation` (an `Operation`,
  `Callable[[Session], Mapping | None]`) AT MOST ONCE per
  `(tenant_id, scope, key)`. `execute_once_platform(db, *, scope, key, ...)` is
  the tenant-free peer. `IdempotentOutcome(scope, key, result, replayed)`.
- **`scope`** names the OPERATION FAMILY, never an HTTP route — the same logical
  operation reached through a second surface must land in the same ledger. An
  open string, not an enum (ADR-0008's registry principle).
- **`fingerprint`** — `fingerprint_of(payload)` gives a stable SHA256 (sorted
  keys, compact separators, `model_dump` honoured, `str` fallback). It is
  DEFINED in `dotmac_kernel.fingerprints` and re-exported here; a caller that
  wants only the digest should import it from there and not pull in this
  module's ORM models. A key reused
  with a DIFFERENT fingerprint raises `IdempotencyConflict` (a `ConflictError` →
  409). `None` on either side means the caller asserts the key alone identifies
  the request, and the call replays.
- **No reservation** — the effect and the ledger row commit in the SAME
  transaction. A crashed attempt leaves NO row, so the retry re-drives; there is
  no "in progress" state, no lease, and no stuck-placeholder recovery to run.
- **Retention is yours** — `expires_at` is nullable and the kernel sets NO
  default TTL. `purge_expired(db, *, now=None, scope=None, platform=False)`
  deletes only rows that carry an expiry, and never commits.
- **Not for non-transactional effects** — if the effect is an external call that
  cannot join the transaction, use the outbox instead (ADR-0014 § 7).
- **Header** — `dotmac_kernel.deps.idempotency_key` reads `Idempotency-Key` and
  enforces its length. Optional: which routes REQUIRE a key is the product's
  call.
- **Persisted state** — `IdempotencyRecord` (tenant-scoped, RLS-protected) and
  `PlatformIdempotencyRecord` (PLATFORM catalog, grants-not-RLS), kernel
  migration `0018`; `IdempotencyStatus` (`EXECUTED`/`FAILED`).

Transaction-authority contract: RECEIVES a `Session`, only `add`/`flush`.

### Capability catalogue + deployment profiles (WS1)

Two pure, in-memory code contracts (no database, no fleet state). They
**describe**; they never **grant** or **deploy**.

- **Capability catalogue** (`dotmac_kernel.capabilities`) — a module declares its
  capability codes on `FeatureManifest.capabilities` (e.g. `"inventory.use"`).
  `CapabilityCatalogue.from_manifests(...)` builds the catalogue; construction
  fails closed on a duplicate code (one owning module per code).
  `is_declared`/`require`/`owner`/`codes` answer "is this code real, and whose is
  it?". **Boundary:** the catalogue *describes supported capabilities* — it does
  NOT grant entitlement. A capability code may only be *referenced* by a grant or
  a profile; it may never be **invented** outside a manifest. Applied entitlement
  is data-plane-owned; commercial allocation is vendor-control-plane-owned.
- **Deployment-profile registry** (`dotmac_kernel.profiles`) —
  `DeploymentProfileSpec` is a frozen, **versioned** declaration over independent
  axes (required/forbidden module codes; one provider name per seam;
  locale/currency/legal/residency). `(code, version)` is the stable identifier
  consumers pin to; a profile's effective set changes only via an explicit
  version bump. `DeploymentProfileRegistry` enforces unique `code`, answers
  `is_valid_code`, and `validate(...)` runs a **deterministic, fail-closed** check
  (sorted errors) that a required module is enabled, no forbidden module is
  installed, and every named provider resolves — returning a
  `ProfileValidationReport` with a human-readable `render()`. **Boundary:** a
  profile *describes desired composition + constraints*; it is NOT a fleet
  deployment and NOT an update authority, and feature code must never branch on a
  profile string.

Stable identifiers (capability codes; `(profile code, version)`), deterministic
resolution, and the version rule above are part of the public contract and are
covered by consumer tests.

### Signed-licence verification (WS8, `dotmac_kernel.licensing`)

The kernel slice of signed/versioned licence delivery (design brief:
`docs/superpowers/reviews/2026-08-01-ws8-signed-licence-design.md`). The kernel
**verifies only** — issuance and private-key custody are vendor-control-plane
concerns; a product data plane verifies a delivered envelope, projects the
verified capabilities into its OWN local WS2 grants (`grant_entitlement`), and
acknowledges the applied `(licence_id, licence_version, digest)`.

- **Envelope** — DSSE-style `dotmac-licence-envelope/1`: signatures over the
  exact payload **bytes** (no canonical-JSON step); the payload is parsed only
  after a signature verifies; `payload_digest` (sha256 of those bytes) is the
  identity used by replay protection and acknowledgement. Ed25519 only.
- **Keyring** — `LicenceKey`/`LicenceKeyRing` with `KeyStatus`
  `active`/`retired`/`revoked` rotation semantics (`retired` still verifies —
  rotation overlap; `revoked` never does; unknown keys fail closed; duplicate
  `key_id` fails ring construction).
- **`verify_licence(envelope, *, keyring, now, expected_deployment_id,
  require_binding, applied, revoked_licence_ids)`** — fail-closed, offline,
  deterministic (the clock is always injected). Check order is contractual:
  envelope shape → signature → payload parse → licence revocation → deployment
  binding → validity (`valid`/`in_grace`; absent `expires_at` = perpetual) →
  replay/rollback against the receiver's `AppliedLicence` record (stale
  version rejected; same version+digest is an idempotent `reapplied`; same
  version, different digest is a hard conflict). Returns `VerifiedLicence`;
  raises a `LicenceError` subclass whose NAME is the stable rejection reason.
- **`verify_revocation_list`** — signed `dotmac-licence-revocation/1` over the
  same envelope mechanics, with monotonic `list_version` (a stale list cannot
  un-revoke; equal version is an idempotent re-import).
- **`LicenceAcknowledgement`** — the shared cross-plane ack value object
  (`applied`/`rejected` + reason); its transport is vendor/product-owned.
- **`ReceiverAppliedState`** (+ `applied_state_payload` / `parse_applied_state`,
  schema `dotmac-licence-applied-state/1`, sentinel `UNKNOWN_DIGEST`) — what a
  deployment reports about the licence state it is running: deployment ref,
  licence id/version/digest, keyring generation, applied revocation-list
  version (`None` = none imported, which is deliberately distinct from
  version 0), an `observed_at` timestamp, and a `report_id` idempotency key.
  Every field is a CLAIM — authentication and proof happen at the vendor
  plane, which verifies who sent the report and matches the digest against
  what it issued; nothing is trusted on the report's own say-so.
  `status="applied"` requires a real committed identity (version >= 1, real
  digest); `status="rejected"` requires a `reason` and remains representable
  when the envelope never validated (version 0, `UNKNOWN_DIGEST`). This is
  the channel that lets a vendor measure keyring-uptake and
  revocation-application lag, which it cannot infer from its own publishing.
  Validation is strict, fail-closed, and identical for direct construction
  and parsing; unknown fields are ignored so a newer receiver cannot break an
  older vendor.
- **Applied-state envelope (ADR-0007)** — `AppliedStateEnvelope`
  (`seal_applied_state` / `verify_applied_state`, schema
  `dotmac-applied-state-envelope/1`) is how a deployment PROVES which report
  is its own, so the claims above stop being taken on the report's own say-so.
  The signature covers `APPLIED_STATE_DOMAIN ‖ len(key_id) ‖ key_id ‖
  len(payload) ‖ payload` (`applied_state_signing_input`, pinned as a
  conformance vector): the domain separator stops a signature made for any
  other purpose being replayed as a report, and `key_id` is signed because it
  is what resolves to an identity — leaving it out lets the same public key
  registered under two ids attribute a captured report to either. The envelope
  carries the exact signed BYTES, never a re-serialisation.
  `verify_applied_state` resolves `key_id` through the
  `DeploymentVerificationKey`s the caller considers usable right now (status,
  windows and revocation are the registry's decisions, not the kernel's) and
  returns `VerifiedAppliedState`, whose `deployment_ref` is the PROVEN
  identity; the report's own `deployment_ref` stays separately readable via
  `claim_matches_proof` so a contradiction can be quarantined rather than
  resolved in the caller's favour.
- **Possession proof (ADR-0007 §2)** — `DeploymentPossessionChallenge` /
  `DeploymentPossessionResponse` (schemas `dotmac-deployment-challenge/1` and
  `dotmac-deployment-possession-response/1`, under their own domain separator)
  are how a registered key moves `pending → active`. The challenge binds
  `challenge_id`, `key_id`, `deployment_ref`, a >=16-byte nonce and a
  timezone-aware `expires_at` into its signing input; the response carries
  ONLY `challenge_id`, `key_id` and the signature, and `from_wire` REJECTS a
  response that echoes the nonce, deployment or expiry — the issuer's stored
  challenge is authoritative for those. `answer_possession_challenge` signs
  one (receiver side); `verify_possession` checks structural bindings, then
  identifier match, then expiry, then the signature, and returns
  `VerifiedDeploymentPossession`. Consuming the single-use challenge and
  activating the key are the vendor's to do, atomically — the kernel proves
  possession and retires nothing.
- **`DeploymentSigner` owns both halves of the identity** — `key_id` AND
  `deployment_ref`. `seal_applied_state` and `answer_possession_challenge`
  both verify both BEFORE calling `sign`: a deployment never signs a statement
  about another deployment, and because these signatures are portable evidence
  a third party can check, the refusal has to precede the signature rather
  than discard it afterwards.
- **Dependency** — Ed25519 needs `cryptography`, installed via the
  `licensing` extra (`pip install dotmac-kernel[licensing]`). The module
  imports it lazily: types/parsing/digests work without it, and signature
  verification without it raises `VerificationUnavailableError` (fail closed).
  Submodule-only by design (like `messaging`) — nothing licensing-related is
  re-exported at the top level.
- **Boundaries** — no signing API (the testing kit's `FakeLicenceSigner` is an
  ephemeral in-memory test key, never a real issuer key), no storage/tables,
  no delivery transport, no entitlement writes, no interpretation of the
  document's `constraints`.

### External identity: the login path is the locked one (`dotmac_kernel.external_identity`)

Two entry points answer the same question and only one may end in a session.

| Call | What it is | Ends in a session? |
|---|---|---|
| `resolve_external_identity(db, *, tenant, provider_binding, issuer, subject)` | a READ — no lock, no write | **No.** Everything it returns was true when it looked. |
| `finalize_external_login(db, *, tenant, provider_binding, issuer, subject)` | the LOGIN path — locks the binding, re-checks under the lock, stamps `last_authenticated_at` | **Yes**, and only this one. |

Both return `ResolvedExternalIdentity | None` with identical parameters, so
moving a caller from the first to the second is one identifier.

- **The contract `finalize_external_login` adds** (kernel `0.1.0a64`) is that
  the decision and the write that depends on it are one locked step. It takes
  the binding `SELECT … FOR UPDATE`, re-checks `is_active` and the party's own
  state (`is_active`, `party_type == person`) while holding the lock, stamps,
  and returns — so the caller adds its session in the SAME transaction, with
  the row still held. The disable path's `UPDATE` needs that same lock, so a
  concurrent disable cannot land between the decision and the session.
- **`None` is every refusal**, deliberately: a typed error per reason would let
  a caller distinguish "no such subject" from "disabled binding", which is a
  subject-enumeration oracle handed to whoever can drive a login.
- **The commit is yours** (hard rule 8 — `dotmac_kernel.db` owns transactions),
  and that is load-bearing: your commit releases the lock, so the session you
  mint and the stamp made for you become visible together or not at all.
- **DEPRECATED: `record_external_authentication`.** It stamps a decision the
  caller already made — the second half of the racy pair this release exists to
  retire. Retained only for a step-up ceremony that mints no session; removed in
  the next minor unless such a consumer is named in its docstring. Never use it
  to complete a login.
- **Selective session revocation was delivered in a67.** Disable includes all
  sessions from that exact binding, including expired rows, preserving earlier
  revocation timestamps and provenance. The source-only 2026-10-19 amendment
  below extracts its persistence owner and adds explicit account/exact selectors;
  it does not change disable into account-wide logout.

### Human credential lifecycle (`dotmac_kernel.credential_lifecycle`)

One owner for what a product does to a HUMAN password credential. Not machine
credentials (`machine_auth`), not federated identity (`external_identity`,
`dotmac-auth-oidc`), and not device or service credentials.

**Reach for it when** your application stores a password for a person and
currently calls `hash_password` / `verify_password` directly from more than one
place — or from one place that is about to become two.

#### The three properties that are the point

1. **Provisioning cannot accept password material.** `provision(subject, *,
   reason_code, correlation_ref)` has no parameter a secret could arrive
   through, and `CredentialProvisioningReceiptV1` has no field one could leave
   through. The engine generates material from an injectable cryptographic
   source, hashes it, sets reset-required, persists through YOUR adapter in
   YOUR transaction, and emits a recovery intent. The generated value reaches
   no return type, log, exception, `repr`, receipt or audit row. Your subject
   reaches a usable credential through your recovery channel — which is why a
   leak has nowhere to come from.

2. **Verification returns a verdict, not a boolean.**

   | Verdict | What the adapter must do |
   |---|---|
   | `accepted` | issue a session |
   | `reset_required` | the password was CORRECT; refuse the session and route to reset |
   | `invalid` | wrong password, or no such credential — indistinguishable on purpose |
   | `locked` | refuse; the credential is locked |
   | `disabled` | refuse; the credential is not active |

   The engine never issues a session and never returns an HTTP status. It also
   always performs a verification — against throwaway material when no
   credential exists — and reads lifecycle state only after the password
   matches, so neither the verdict nor the timing tells an attacker whether an
   account exists.

   `replacement_hash` is a REQUEST to rewrite a legacy hash after a successful
   verification. The engine holds the raw material only there, so it is the only
   place the upgrade can be computed; the write is yours.

3. **A cohort force reset is planned, approved and applied as three steps.**
   `plan_force_reset(...)` returns a canonical `CredentialResetPlanV1` whose
   `digest` is a typed `CredentialResetPlanDigestV1` — owned by this module,
   NOT interchangeable with any other Dotmac plan digest.
   `CredentialResetAuthorizationV1` is separate and carries no `approved_by`;
   `approval_decision_ref` points at your approval record, which owns the actor.
   `apply_force_reset` recalculates the digest, checks the policy identity and
   expiry, locks and version-checks EVERY target before mutating any of them,
   and returns an append-only secret-free receipt that doubles as the
   idempotency record.

   **This is product security authority.** `dotmac-deployment-control` owns
   fleet deployment intent and must not authorize an account mutation.

#### Complete current account reset (unpublished; qualification pending)

`CredentialLifecycle.complete_account_reset(authorization, secret, *, account)`
adds the existing product operation that sets one chosen password on every
current credential of a principal. `CredentialAccountRecoveryAuthorizationV1`
names a `CredentialAccountRef` (application, principal kind, and an opaque
principal reference bound to tenant plus principal), a genuine recovery/proof
reference, and its proven/expiry timestamps. It cannot select a credential
subset. Expiry is refused strictly before the captured current time; equality
is admitted. Product callers retain their existing preliminary password check
before spending a recovery token. The owner then validates the installed
`PasswordPolicyPort` against each actual named subject before hashing once.

The additive `CredentialAccountResetPort` must consume the actual principal
proof exactly once, lock the principal and its complete current membership,
validate tenant/principal/credential relationships, clear failure/lockout state
for each named member, and synchronously revoke all principal sessions. It
returns `CredentialAccountSessionRevocationCompletionV1`, a completed effect
reference, time and non-negative session count; an outbox intent is insufficient.
Fresh `CredentialStorePort` locks independently check each member and version,
including BIGINT overflow refusal before hashing/writes. Each explicit store
write uses the same hash, advances that member's own version by one, and sets
`reset_required=False`; the adapter must CAS from new version minus one.
Per-credential audit entries and `CredentialAccountResetCompletionReceiptV1`
contain references, versions, time and revocation facts, never material. Any
failure requires caller rollback of proof and all effects; port exceptions are
masked. The five existing constructor ports and earlier entry points are
unchanged. No password generation, provisioning intent, session issuance,
transaction management or product adapter is added by this method.

This source surface still requires its real Academy proof/store/account-policy
adapter and hosted transaction/CAS/rollback qualification. Current adoption
`lifecycle_version=0` records bookkeeping, not a historical password count.
Initial credential creation, invitations and CLI setup remain separate proof
and intent gaps; this method makes no complete owner-adoption claim.

#### What you supply

Five ports, all typed, all yours. `CredentialStorePort` (rows, locking and
writes in the caller's transaction), `SessionRevocationPort` and
`RecoveryIntentPort` (durable outbox intents, each returning the intent or
reference it recorded — returning nothing is a refusal, not a warning),
`PasswordPolicyPort` (the kernel ships none), and `CredentialAuditPort`.

Application, principal kind, principal reference, credential reference, reason
code, approval policy code and approval decision reference are opaque strings.
The engine stores, sorts and returns them and never parses, splits, case-folds
or branches on one — `reseller_user`, `subscriber`, `system_user` and every ERP
principal are your words, not the kernel's.

#### What it does not do

No transaction of its own (hard rule 8 — "all targets atomically or none" is a
property of YOUR boundary), no session issuance, no HTTP, no email or SMS, no
secret store, no network of any kind, and no default password policy.

### Outbound message parts (`dotmac_kernel.delivery_providers`)

`OutboundMessage.body` is the legacy name for the `text` part and is typed
`str | None`. Construction normalises `body` and `text` to one value, so after
construction both are equal (both `None` for an html-only message).

`dataclasses.replace(m, body="new")` on a message whose `text` is set raises
`ValueError` (`body` and `text` now differ). Replace both —
`replace(m, body="new", text="new")` — or construct a new message. The same
applies to `replace(m, text=...)` alone: `body` still holds the old value.

Providers declare what they honour: `message_features` (`FEATURE_HTML`,
`FEATURE_ATTACHMENTS`) and `message_headers` (names from `ALLOWED_HEADERS`).
`send` refuses with `DeliveryError` a message needing anything undeclared, and a
malformed declaration (`None`, a bare string) is also a `DeliveryError`. The
attachment resolver rules (K-8) are in the module docstring.

### `TENANCY=single` refuses an unreadable database (unreleased)

`resolve_single_tenant` and the app factory refuse when the tenant table cannot
be read, and the factory no longer starts unchecked: a process that started
without the binding would stay unbound for its whole life. In production the
startup fails and the server process exits non-zero, so a restart policy
retries it; elsewhere it is a warning.

Affected on upgrade: Academy (`dotmac_academy_app`). During a database outage a
starting web process now exits and waits for a restart instead of serving, and
the fake tenants in its `tests/test_tenancy_binding.py` need an `id`.

## Internal modules and names (do not import)

- `dotmac_kernel._transactions` — private implementation behind the public
  transaction surface. Consumers never import it directly.
- `dotmac_kernel.display` — consumed only within the kernel (by `templating` /
  `web_deps`). Display formatting reaches templates through the registered Jinja
  filters, not a consumer import.
- `dotmac_kernel.route_metadata` / `dotmac_kernel.web_runtime` — internal
  stamping and mounting mechanics for the public `web_surfaces` declarations.
  Consumers declare surfaces and call `create_app`; they do not mount or stamp
  a parallel graph.
- The `settings_resolver` **write helpers** are private *as `settings_resolver`
  names* — reach them via `settings_admin` (above).
- Import-time singletons (`templating.templates` the Jinja environment,
  `logging.request_id_var` / `JsonLogFormatter`) are internal. Use the behavior
  (`render`, `install_surface_globals`, `setup_logging`); never construct a
  second Jinja environment or reach the singletons directly.
- Every underscore-prefixed name in any module is private.

## Dependency floors — and what they do and do not promise

The kernel declares `fastapi>=0.111,<0.141,!=0.118.*,!=0.119.*,!=0.120.*`, `pydantic>=2.7.4,<3.0`,
`pydantic-settings>=2.2,<3.0`, `python>=3.11,<3.14`, and (optional, via the
`licensing` extra) `cryptography>=42` — every Ed25519 API the kernel uses
predates 42, and the floor probe SIGNS AND VERIFIES a licence and a revocation
list on 42.0.8, dotmac_sub's exact production pin. That is the extent of the
claim: the kernel's own full licensing test suite runs on the current
cryptography in this repo's CI, not at the floor.

**Extras are split by consumer need.** `[testing]` pulls only `httpx` (the
TestClient stack); the ordinary fakes/harness/provisioning kit never touches
cryptography, so a product consuming the test kit does not inherit the
licensing crypto stack. `[licensing]` pulls `cryptography` and is also what
`FakeLicenceSigner` needs — install `[testing,licensing]` to use the fake
signer.

**Scope of the claim.** The floor is proven for exactly the union of the two
adopting products' kernel allowlists, and nothing wider:

| Module | Exercised at the floor by |
|---|---|
| `assembly` | constructing a `ProductAssemblySpec` |
| `capabilities` | building a catalogue and requiring a declared code |
| `features` | building a `FeatureManifest` |
| `modules` | building a dependency graph, asserting the order, serializing the inventory, and proving a missing dependency fails closed |
| `money` | exact addition and an `ExchangeRate` conversion |
| `profiles` | building a spec + registry and reading provider selections |
| `providers.provisioning` | the protocol, `FakeProvisioningProvider`, and the reusable contract suite |
| `licensing` | signing AND verifying a licence and a revocation list, plus an applied-state round-trip |
| `testing` | engine, isolated session, and the fakes — with no `DATABASE_URL` |

Everything else in this document — including `db`, `deps`, `app_factory`,
`platform_auth`, the middleware stack, `crud`, `templating`, `branding`,
`settings_admin`, `messaging` and `audit` — is NOT covered by the floor
proof. Those are exercised by this repo's full CI on current versions, and
both products' architecture guards forbid importing them anyway. An assembly
that mounts `create_app` should track a current FastAPI rather than sit at the
floor. The clean wheel-consumer gate pins FastAPI 0.140.13 and boots the full
factory at the supported ceiling. It also mounts guarded routers and proves
FastAPI 0.140's lazy included-router representation cannot hide either
permission or capability codes from the boot-time declaration walker.

**Why it is a floor and not a preference.** Products adopting the kernel
selectively (`dotmac_sub`, `dotmac_erp`) pin fastapi 0.111.0 / pydantic 2.7.4.
A `^0.115` floor excluded them from consuming *contracts* that never touch
FastAPI at all, which is a packaging accident rather than a compatibility fact.

**How the claim is kept honest.** The required `kernel-floors` CI job runs on
BOTH 3.11 and 3.12. It builds the wheel, installs it with `[testing,licensing]`
into a clean virtualenv with all four floors pinned EXACTLY — failing if the
resolver moves past any of them, which would make the check vacuous — then
CONSTRUCTS, not merely imports, the union of the two products' kernel
allowlists (`assembly`, `capabilities`, `features`, `licensing`, `modules`,
`money` incl. `ExchangeRate`, `profiles`, `providers.provisioning` incl. the
fake and the reusable contract suite, and `testing`), with no `DATABASE_URL`
present. The
licensing leg SIGNS and VERIFIES a licence and a revocation list rather than
merely building keys, because a crypto backend only fails when it is used.

Lowering a floor without that job would convert a clean resolve-time failure
into a runtime one for exactly the consumers the lowering is meant to serve.
Writing the probe immediately caught four API misuses in it — which is the
level of coverage the claim needs to be worth anything.

## Canonical financial encoding correction — 2026-10-14

`semantic_encoding.canonical_decimal` and the Money branch of `encode` must
depend on the supplied exact value, not the caller's decimal context. The
previous `normalize()` and `scaleb().to_integral_value()` operations could round
distinct amounts to the same frame, change frames with precision or rounding,
set caller flags, or fail under ambient traps. The correction uses exact text
and coefficient/exponent handling, including valid clamped Money construction.

Correct exact `cv1` bytes and the frozen corpus are preserved. Previously
rounded outputs change and previously trapped inputs can succeed. This is an
observable compatibility correction, not a claim that every historical digest
is unchanged. Published predecessors are immutable; their artifacts and
verification records are not edited or reissued.

Before adopting this correction for persisted identities, the consumer must
establish its actual input/context history and authoritative persisted values.
An ambiguous old digest cannot prove which formerly colliding value was
intended. Do not automatically rehash records, accept the old digest as an
equivalent fallback, or infer a correction from it. Any affected persisted
identity requires the consumer owner's reviewed reconciliation. No such
production audit, migration, or reconciliation is claimed by this source fix.
See the dated amendment in
[`semantic-encoder-sources.md`](../../docs/inventories/semantic-encoder-sources.md).
Hosted regression canaries are required before acceptance; local static checks
are not runtime evidence. No release is established by this amendment.

## Versioning & deprecation policy

`dotmac-kernel` follows **Semantic Versioning** for its public surface:

- **MAJOR** — a breaking change to any public name (removal, signature change,
  behavior change a caller can observe), or removing a module from
  `SUPPORTED_MODULES`.
- **MINOR** — additive: new public names/modules, new optional parameters.
- **PATCH** — bug fixes with no public-surface change.

**Pre-1.0 (`0.x`, incl. the current alphas):** the surface is still settling;
a `0.MINOR` bump may carry breaking changes, each called out in the kernel
`CHANGELOG`. The public surface and this document are nonetheless authoritative
for what is *intended* to be stable.

**Deprecation:** once past `1.0`, a public name is removed only after at least
one MINOR release in which it is documented as deprecated (in `CHANGELOG` and,
where practical, a `DeprecationWarning`) with a stated replacement.

**Private surface:** carries no guarantee at any version. Reaching into a
private name or module is unsupported and the governance test blocks the
reference assembly from doing so.

## Tenant audit history storage — 2026-10-17

The proposed successor to published `0.1.0a105` includes additive revision
`0029_audit_history_shape`. `AuditEvent.created_at` becomes `datetime | None`
and the tenant table permits SQL NULL for genuinely unknown historical
persistence time. `entity_type` widens from 120 to 160 characters. Existing
row values, defaults, tenant RLS and grants are preserved; platform audit
storage is a separate contract and is unchanged.

`write_audit_event` still supplies no caller-controlled persistence timestamp:
new events receive the server default and retain existing action and actor
validation. A future owner-controlled historical handoff must insert explicit
SQL NULL where the source is unknown; assigning Python `None` to an ORM
object with a server default can select that default instead. Do not substitute
occurrence time or migration time for historical persistence time.

Consumers reading imported historical records must handle nullable persistence
time. The reference assembly's retention-bounded audit page/count continue to
exclude records without a known persistence time; no new historical browsing
or import API is introduced here. The eventual adopter must qualify its own
reader and transfer contract before switching writers. Downgrade refuses
unknown timestamps or entity names longer than 120 rather than inventing,
truncating or deleting evidence. This source inventory establishes neither
publication nor identity/lineage adoption.

## Authorized supplied-password assignment — unpublished source, 2026-10-18

The same `CredentialLifecycle` adds `assign_authorized_password(command, secret)`.
Existing methods, recovery provisioning's secret-free signature, five existing
ports and old audit entry remain unchanged. Three optional constructor fields
append AFTER `clock`: `assignment_authority`, `assignment_store`,
`assignment_audit`; only the new operation requires them and installed `policy`.
No version is allocated; published `0.1.0a106` remains immutable.

The additive public surface is `CredentialCreateAbsentV1`,
`CredentialReplaceSelectedV1`, their closed `CredentialAssignmentCommandV1`
union, `CredentialAssignmentAuthorityEvidenceV1`,
`CredentialAssignmentAuditEntryV1`, `CredentialAssignmentReceiptV1`,
`CredentialAssignmentAuthorityPort`, `CredentialAssignmentStorePort`,
`CredentialAssignmentAuditPort` and `CredentialAssignmentError`.

Commands bind opaque target/tenant/purpose/reason/correlation and an exact,
non-empty sorted role tuple; duplicates refuse. Replacement binds exact prior
subject and nonnegative signed-64-bit version, sharing application, principal
kind and credential ID with the target; prior Party may differ. Product ports
resolve actual tenant semantics without parsing principal references. Creation
accepts the store's actual valid initial version; replacement requires expected
version plus one and refuses overflow. No fallback overwrite occurs.

Installed authority alone issues evidence for the exact command. The engine
passes that EXACT instance to current audit and receipt. Public evidence is not
intrinsic authority: the SAME bound product authority/audit adapter must verify
private actual Session/root/command/actor context, reject copies/stale/cross-root
state, validate outcome, derive the real `user`/`service`/`api_key`/`system` actor,
flush an actual current audit row and return its non-empty ID. The audit entry
has exactly command, authority, previous version (None for creation), new version
and aware occurrence time. Its fixed action is `credential.password.assigned`;
it carries no snapshots or hashes. The actual product assembly must declare
that consumed action; the generic registry is unchanged.

Assignment invokes the installed product password policy once and hashes once,
persists explicit `reset_required=False`, checks actual returned target/hash/
version/state, then audits and returns a material-free receipt. Kernel supplies
no strength, role or runtime-policy defaults. There is no generated intermediate,
recovery intent, failure clear, unlock, session revocation or alias fanout.
All port/policy/hash/store/audit errors become a generic material-masked
`CredentialAssignmentError` with suppressed exception display context. The
CALLER's root/public savepoint MUST roll back ALL account and credential effects
before translating failures into responses. The engine creates no transaction.

Source and mocked-port unit canaries do not qualify product authorization,
real tenant/grant/session/Party locks, writer participation or transaction
rollback. Hosted public-catalog verification, existing owner regressions, genuine
Postgres/product/actual-role/concurrency/material/atomic-audit tests, independent
review, installed future artifact, release and adoption remain owed. Source tests
were written, not run locally. Preserve populated recovery of NEW assignment
state, versions and current audits; no production activation is claimed.


### Purpose-bound invitation claim — unpublished source, 2026-10-18

`CredentialCreateAbsentFromProofV1` extends the existing closed assignment
command union in `dotmac_kernel.credential_lifecycle`. It is submodule-only,
like the existing credential lifecycle API; no eager top-level export is added.
Its six fields are `target_subject`, `tenant_ref`, `purpose_ref`, `proof_ref`,
`reason_code` and `correlation_ref`. It carries no password, asserted actor,
role list, or timestamp. The existing `CredentialCreateAbsentV1` still requires
nonempty intended roles; selected replacement and recovery contracts are unchanged.
The matching use is Academy's existing invitation acceptance: a valid invitation
can be accepted after role removal, including by a credentialless roleless user.
Creating a credential at invitation issuance would change that behavior.

The command is not authorization. The installed product authority must prove the
actual tenant, subject and purpose from the genuine single-use invitation, under
the caller transaction and common principal-first locking protocol. Token proof
identity binds `proof_ref` to the returned `authority_evidence_ref`; a token UUID
is proof/correlation, never an invented actor identity. A valid bearer may establish
the actual target user for this limited claim; target identity alone proves nothing.
Product-private operation context must bind the same Session/root transaction and
exact command, validate the genuine token digest, kind, unused state and expiry
with a clock sampled after lock waits, and consume the token before returning
authority. Expiry equality remains valid, preserving the existing invitation rule.
Credential creation must refuse ANY credential for the account, not merely a
collision at a newly generated credential UUID. Whole-operation rollback must
retain token usability when creation or audit fails, including when a caller
catches the error and commits its outer transaction. Sibling invitation consumption
belongs in that same product boundary; private authority context must be cleared.

The same `assign_authorized_password` engine performs one installed policy check,
one hash, one create, persisted-state validation, bound audit and a material-free
receipt. Product defaults remain composable Settings/environment policy. This
claim adds no implicit role, session, status change or eligibility requirement;
Academy's suspended/inactive invitation behavior must be preserved. No recovery
`provision` material argument, arbitrary hasher waiver or second owner is admitted.

The two-file v2 owner capsule is independently source-reviewed, not installed or
runtime-qualified. Its manifest SHA-256 is
`d44818094b60bcccfbce0171e282134d1b55233fd8402b08679c3c39113448db`.
All 25 earlier assignment tests retain their exact ASTs. New tests are authored,
not executed; a portable fake rollback test is not PostgreSQL atomicity evidence.
Hosted type/tests, genuine Academy locking/concurrency/token/audit/root recovery,
installed public-catalog verification and a separately authorized successor
release remain required. Published Kernel 106 and the frozen caller baseline are
unchanged. No invitation writer retirement or Academy activation is claimed.


### Authenticated account password change — unpublished source, 2026-10-18

The matching Academy self-service password-change path now has a distinct
`CredentialLifecycle.change_authenticated_account_password` source operation
in the SAME stateless credential owner. It is submodule-only. The closed
`CredentialAuthenticatedAccountPasswordChangeV1` carries the account reference,
reason code and correlation reference; passwords are separate operation arguments,
never command, receipt or audit fields. Its method-scoped
`CredentialAuthenticatedAccountPasswordChangePort` preserves constructor and old
recovery, verification, assignment and positional API compatibility.

This is deliberately separate from selected-credential assignment and recovery.
Academy's actual route compares the first unordered credential, then confirmation,
then its existing eight-character minimum. Failure changes no aliases, counters,
locks, sessions or tokens. A valid existing self-session permits a matching old
password even when the selected credential is locked, inactive or reset-required.
Public login verification is unchanged; it may rehash the old password and is not
used for this purpose. Recovery proof is not fabricated from a cookie. Repeating
selected assignment would hash once per alias and cannot preserve this behavior.

The new operation compares only the actual selected fresh hash without rehashing,
then runs a request-bound confirmation-first policy followed by the product's
Settings-backed purpose policy. Academy's existing minimum is 8, with its default
owned only by product Settings/environment and separately configurable from
creation and reset. Closed material-free refusal codes are
`current_password_invalid`, `confirmation_mismatch` and `policy_rejected`;
unexpected failures are masked rather than reflected as policy messages.
Empty locked membership with no verification subject truthfully yields the
current-password refusal; inconsistent subject/membership bindings fail closed.

Product authority proves the genuine user, exact cookie session, tenant and
principal under common Party/subtype/profile/session/complete-credential locks.
Public DTOs and equal or copied evidence are not proof: the adapter binds the
exact issued evidence to its private Session/root and command, then revalidates
that authority and full fresh membership after blocking acquisition. Membership
reads are mutation-free. Alias normalization occurs only after old-password,
confirmation and policy validation. The store shares that same private context,
updates exactly one named member with its expected version CAS to the next
version, and performs no hidden fanout. The owner computes ONE new hash for the
entire cohort and validates each persisted member, explicitly clears reset state,
and clears every failure counter and lock while preserving IDs and unrelated
aliases, eligibility, status and grants.

Success revokes every nonrevoked session, including expired sessions, and consumes
every unused password-reset token, including expired tokens. Already revoked
sessions, used reset proofs and other token kinds remain unchanged. The operation
records actual bound material-free user audit under `credential.password.changed`,
with member versions and completed revocation/invalidation evidence. Product
assembly must enroll this action and verify actual persisted effects; receipt DTOs
alone are not database proof. A deliberately revoked current session is not
required to remain unrevoked at audit time. Private context is cleared on all exits.

The caller owns one public operation savepoint and the root transaction. Failure
must roll back ALL operation effects. Expected product responses are translated
only after proving recovery to the same active root; if recovery cannot be proved,
root rollback is required. No owner or adapter commits a caller transaction, and
no refusal falls back to a legacy primitive.

Owner v2 manifest SHA-256:
`a4e0d3acc79d86a42540aec319632e40bb71aded36679cba62eb556e9e4dc0f7`.
Independent source review closed all three port-contract clarifications; executable
AST and all 17 authored portable tests are unchanged from v1. Existing owner
methods and constructor retain their exact ASTs. Tests have not run; portable
fake stores do not prove PostgreSQL atomicity or concurrency. Real Academy
cookie authority, token canonical references, complete migrated fixtures,
per-member CAS, natural lock races, audit containment, hosted type/tests and
installed public-catalog/artifact verification remain required. Canonical CAS,
locked authority revalidation, explicit reset bookkeeping and current audit are
added requirements, not a claim of identical concurrent failure behavior. No
release allocation, published-106 mutation, product activation or frozen caller
retirement follows from source preparation.


## Canonical identity storage split — 2026-10-19, source only

`dotmac_kernel.identity_storage` is the public engine-free storage module. Its
PartyFact, PersonFact, RoleFact and GrantFact are detached observations, never
capabilities or proof of locks. Callers supply the Session, tenant, explicit
values, required lock order and business decisions, and own commit/rollback.
The public functions are find_party_exact_email, find_party_normalized_email,
lock_parties, lock_person, lock_roles, lock_grants, credential_member_ids,
create_person, provision_missing_roles, ensure_grant, delete_person, remove_grants
and revoke_party_sessions (the last two are the source-only amendment below).
NewPersonValues contains only canonical Party/PartyPerson fields; Academy keeps
its existing product DTO and explicitly projects it into Kernel values.

Queries, tenant predicates, UUID/order/locking/populate_existing behavior,
collision propagation and two canonical creation flushes are retained
from the pinned Academy helper. create_person returns the actual canonical
same-Session Party row as a strong reference; this return grants no authority.
Academy projects PartyFact after its third flush, preserving final observed row
values even when a real profile-flush listener changes a Party field, without
adding any query. Academy appends its unchanged profile constructor
and third flush, retaining arbitrary valid product status and detached prefs.
Role names/custom rows survive additive provisioning. Required explicit None
inputs to ensure_grant omit UUID/timestamp constructor keywords and preserve ORM
and server defaults. delete_person keeps its bound-person rowcount check and
finally cleanup. Credential membership reads all IDs without alias/status/policy
filtering or credential material; CredentialLifecycle remains the credential
writer. The module imports no engine, product, Settings or bootstrap authority.

This prepares source only. Hosted PostgreSQL canaries are authored, NOT RUN.
No version, dependency floor, release, installed qualification, product adoption
or writer retirement is claimed. Starter's existing reference tenant writer is
not changed or retired. The split creates no Tenant primitive, registry or new
bootstrap API. Existing Academy helper callers retain their signatures and facts.


## Offline bootstrap source contract — 2026-10-19

`dotmac_kernel.identity_provisioning` adds BootstrapTenantV1, BootstrapRoleV1,
BootstrapPolicyV1, BootstrapProductPort/BootstrapProductOperation,
IdentityProvisioningAssemblyV1, BootstrapTenantResultV1,
install_identity_provisioning and bootstrap_tenant. It is supported submodule
API only. Installation requires the identical strictly bound runtime; identity
idempotence permits the same assembly object only and replacement refuses.
The command contains slug/name/email only; password is a separate call argument.
No caller actor, role flags, adapter, hash or generic authorization boolean exists.
`identity_storage` adds explicit NewTenantValues/TenantFact/create_tenant only;
all old generic definitions remain unchanged. Existing owner DTOs, hashing,
recovery APIs and strict runtime provenance/savepoint/cancellation semantics are
preserved. Authorization checks actual paired DB identities and catalog effects;
precommit reads use Connection Core while Session PREPARED. No local or hosted
runtime qualification has run. Future version remains UNALLOCATED/UNRELEASED;
106 is immutable and does not qualify these APIs.


### 2026-10-19 source amendment: historical identity comparison

The future, UNALLOCATED/UNRELEASED Kernel V4 source adds
`dotmac_kernel.migrations.identity_history.verify_identity_history(connection,
rows, expected, operation, receipt, *, assembly_versions=None,
module_registry=None, module_versions=None, prerequisite_bindings=()) -> None`.
Academy's historical importer is the matching consumer. It compares all eight
original source families against all nine populated canonical targets and the
exact current import audit cohort. It reuses the importer's projections and
catalog predicates, with a separate catalog-only preflight; ordinary import
still requires empty targets. No writes, audit append, transaction control,
material output, public capture DTO or adoption authority is introduced.

JSONB raw text compares inside PostgreSQL without Python numeric decoding;
ordinary JSON uses the existing serializer. Both current audit times must equal
the same root's `transaction_timestamp()`. All target keys and values, including
outside-tenant extras, are checked. Catalog verification has the importer's
existing bounded scope: reflected FK endpoint/delete checks are not a full
constraint-name/update/match/deferrability/RI fingerprint. A004's exact incoming
retained FK/RI and parent-key proof remains separate.

This paired source has authored hosted canaries, not executed qualification.
The partial capsule requires the genuine full pinned migration baseline and
installed owner composition. Published106 does not supply this future API.
Fresh genesis, a004/a005, commit/runtime custody, Integration/ERP evidence and
forward recovery remain pending; no whole-product adoption is claimed.


### 2026-10-19 current-main integration provenance correction

Academy composed313 is a prepared canonical helper, not evidence of a
production-used canonical implementation. Reuse of its reviewed existing-owner
mechanics is distinct from production references: Sub lifecycle at
`7b5a7220a90a3c86b4afd339a1e3950dbcfddf2b`, ERP audit at
`01b1d6758ea2d5926eaf68f4bf40e3a67a15f2e8`, and Academy's actual supplied-password
and bootstrap behavior at `a5ffe6316e97bf33e17ef9c1f00788796f5e5a5a`.
The explicit negative inventory and source path/hash seals in Kernel
`EXTRACTION.toml` identify ERP Person/PersonRole and Sub
SubscriberRole/SystemUserRole as nonqualifying canonical Party implementations.
Canonical storage, protected provenance and historical comparison are new
contracts after that inventory; no new business policy follows from absence.
The package remains `historical-mixed`. Prior dated sections are historical
source records; this correction governs the prepared current-main composition.

`verify_identity_history` compares all nine target values and key extents using
the importer's existing bounded catalog predicates. It adds no audit or writes
and holds no transaction authority; it is not an exhaustive RI fingerprint or
adoption authority. Academy's private original-snapshot association and a003/V5
checks remain required. No writer is retired: Starter reference tenant
constructors and ERP/Sub writers remain unretired, with source parity references
and existing hash-call debt unchanged. All changes are source-only; no installed,
hosted, release, Academy factory or pair-adoption qualification is claimed.


### Historical correction — 2026-10-19

The tenant audit history paragraph records the earlier proposal. Revision
`0029_audit_history_shape` was subsequently published in Kernel `0.1.0a106`.
This unallocated development source adds `0030_credential_tenant_key` and the
separately described identity owner changes. `0.1.0a106+dev` is neither
publication nor successor numeric allocation. Source inspection does not
qualify hosted execution, installed artifacts, product adoption or release.


## Identity revocation and common-Party serialization — 2026-10-19 source only

Exactly two storage APIs are added:

- `remove_grants(db, *, tenant_id, party_id, expected: tuple[GrantFact, ...])`
  validates the full exact four-field cohort before deleting it and returns the
  actually removed facts in UUID order. Empty is no DML; drift refuses generically.
- `revoke_party_sessions(db, *, tenant_id, party_id, session_ids, revoked_at)`
  requires both final arguments. Explicit `None` selects all scoped sessions;
  tuple selects exact membership and empty selects none. It returns only IDs
  transitioned from NULL, sorted. Expired and external-derived sessions count;
  prior revocations, token hashes, expiry, provenance and row IDs are preserved.
  Updated metadata uses the supplied aware operation timestamp, suppressing the
  model's implicit onupdate clock. No storage clock or reason policy is added.

Both require clean `Session.new/dirty/deleted` before any IO and an already
active caller root/public conflict SAVEPOINT, physically materialized by its
owner. They use detached Core columns/DML, no ORM population/refresh/flush,
factory, transaction creation, commit, rollback, audit or authority. The caller
already holds its immediate actor/target Party union sorted, then subordinate
locks and the complete current session cohort before any acting-session lock.
Facts and selectors grant neither permission nor evidence of locks.

All binding write/finalize/stamp APIs and reference login/logout establish
local guarded operation SAVEPOINTs before IO. Their entry passive check refuses
ALL pending state without changing histories; before_flush rejects every pending
ORM flush because these owners use immediate Core writes. Query/materialization,
callback and release checks preserve the exact root and failed latch. Unexpected
callback work rolls back the operation; direct root completion and callback work
outside recoverable boundaries are fatal protocol violations, never successful
policy refusals. Only known clean affected ORM attributes are refreshed. Guards
are enforcement for reviewed application hooks, not a sandbox for arbitrary
in-process direct SQL/DBAPI transactions. Reference auth keeps its bounded guard
locally to respect the assembly's public-only Kernel import boundary.

Binding writers discover exact owner without a child lock, take Party then
binding, and recheck ownership after waits. Fresh detached different-owner bind
collision preserves the exact advisory error before an irrelevant Party lock.
Disable prelocks its whole binding-session cohort sorted and delegates to the
single private `_identity_persistence` DML owner. Finalization retains Party and
binding through the caller's provenance-bearing session INSERT/root completion.
Login takes Party before credential/session issuance. Logout retains its exact
proved-session/no-op behavior and calls the public exact selector.

Same-root reentry, later lower-UUID children and successive different-Party calls
remain callable. A retained common Party serializes participating roots; each
operation knows its immediate Party set, not unknowable future children. The
existing sorted `lock_parties` helper may prelock a caller-known union. There is
no new closure capability, widening refusal, fresh-root restriction, mutex,
implicit restart or deadlock retry-as-success. Unknown future arbitrary-order
multi-Party roots and nonparticipating/fleet/raw writers are not certified.

Source census at immutable c89 found 22 named binding write call sites, all
Starter tests, zero inspected production callers. Reference auth logout is the
actual immediate public revocation consumer. Four Academy revocation writers
remain pending in their dependent capsule; no global one-writer retirement is
claimed. There is no installable-module caller of either new primitive; exact
empty sets are frozen in `tests/architecture/kernel_facilities.py`, with no
invented storage prerequisite or broadened OUT_OF_SCOPE exemption.

Hosted pending/callback/cancel, composition, exact selection/privacy, actual
PostgreSQL Party-blocking and old canary qualification is authored, NOT RUN.
The same-Party binder race now asserts the exact advisory refusal without an
IntegrityError; distinct-Party same-subject arbitration retains real SQLSTATE
23505/exact constraint evidence and synchronizes actual final service reads.
Actual Academy command authority/profile/self-effect/original33 qualification,
installed pair, all source review, OIDC activation, release and adoption remain
open. No version or operational authority follows from this source amendment.

The immediate Core phases also compare the actual Connection RootTransaction
and NestedTransaction identities. Scoped physical completion/savepoint event
checks permit only the public helper's exact RELEASE/ROLLBACK phases. If an API
custody violation damages those handles, completion is refused and the actual
root owner must roll back; it is never classified as business success. On an
ordinary recovered operation failure, only already-clean known affected ORM
attributes are expired without IO, so Core effects cannot survive as stale
cached proof. Unrelated caller state is never expired or refreshed. An exact
failed-SAVEPOINT latch prevents a caller catching a post-DML primitive exception
from releasing partial effects; rollback clears that scope, retaining earlier
root work. Hosted tests also require a subsequent ordinary SAVEPOINT to release
after recoverable failures, ruling out a falsely healthy but poisoned root.

## Resource API kit and idempotent import — source only (ADR-0079)

Two supported modules are added in the unallocated `0.1.0a108+dev` source (listed in the `0.1.0a109` inventory).
`dotmac_kernel.resource_api` exports `ResourceDeclaration`, `ResourceScopes`,
`changes_page`, `summarize`, `encode_cursor`/`decode_cursor`, `Tombstone`,
`ChangeItem`, `ChangesPage`, `ResourceSummary`, `InvalidCursorError`,
`require_read` and the page/horizon constants. `dotmac_kernel.source_import`
exports `import_record`, `ImportResult`, `ImportVerdict`, `ImportRefused`,
`ImportBlocked`, `content_digest` and `import_scope`. Scopes are exact (a
declaration containing `*` is refused), the cursor is opaque and resource-bound,
and the import ledger reuses `idempotency_records` with scope
`import:<source>:<type>`; no table, migration or route is added. Source
inspection does not qualify hosted execution, publication or adoption.

Amended for review: the horizon is computed in the database and capped at the
oldest open PostgreSQL transaction; a reader that cannot see other roles'
sessions refuses unless the declaration chooses `unseen_sessions="horizon_only"`.
`ResourceDeclaration` requires `stamped_by_trigger=True` (use
`stamping_trigger_ddl`, verify with `stamping_trigger_installed`). `import_record`
takes an advisory lock per (tenant, scope, reference), stores only a flat id
map, and accepts an optional `current_version` callback.

Amended 2026-12-24 (migration `0053_settle_save_mark`): on PostgreSQL the
horizon is capped at the oldest unfinished save of a stamped row, by any login,
read through `public.dotmac_oldest_unfinished_save()`. `unseen_sessions` now
only applies off PostgreSQL. A table whose stamping trigger does not mark its
saves is refused.

## Audit coordinate canary — 2026-11-09, source only

`dotmac_kernel.audit` gains `AUDIT_FORBIDDEN_DETAIL_KEYS`,
`AUDIT_DETAILS_MAX_DEPTH`, `AuditDetailsCoordinateError` (a `ValueError`) and
`refuse_coordinate_details`. `write_audit_event` and
`write_platform_audit_event` (and the private connection writer, which shares
`_current_audit_event_values`) call it after the action-vocabulary check and
before anything touches the session, so a refused write leaves no partial state.

**Known gap: the offline history import is NOT covered.** `identity_history.py`
inserts historical audit `details` directly and does not pass through the
canary, so a coordinate-like key in imported history is not refused. This change
does not alter that module. A coordinate-key census of the source data is
required before any history import runs, pending Michael's ruling on whether the
import must route through the canary.

The forbidden key list is exactly `lat`, `lng`, `lon`, `latitude`, `longitude`,
`coordinates`, `geo`, `point`, compared case-insensitively and in full: `latency`
and `geometry_version` are not refused, and values are never inspected. Mappings,
lists, tuples and sets are walked; nesting deeper than
`AUDIT_DETAILS_MAX_DEPTH` (32) is refused because an uninspected subtree is where
a coordinate would hide. The error carries `key_paths` and never a value.

Adopter note: a product that records a position inside audit details now raises
at the write. Record the opaque reference of the position (owned by the module
that holds it) instead. Extending the key list is a contract change. The Starter
census (every `app/` and `packages/*/src` audit write, by AST) found no producer.
Source only: no version is allocated and no product adoption is qualified.


## Anonymous-route rate limit — 2026-11-09, source only

New settings (all env-driven): `ANONYMOUS_RATE_LIMIT_ROUTES` (comma-separated
route templates as declared on the router, each optionally `METHOD /template`;
empty default = feature off), `ANONYMOUS_RATE_LIMIT_REQUESTS` (10),
`ANONYMOUS_RATE_LIMIT_WINDOW_SECONDS` (60), `ANONYMOUS_RATE_LIMIT_STORE`
(`postgres` default, or `memory`). Counted per tenant, client address and route,
in addition to the unchanged global limiter.

**Client address.** The trusted-proxy address from `RequestEvidenceContextV1`
(`X-Forwarded-For` / `X-Real-IP` honoured only from a peer inside the declared
`TrustedProxyPolicy`); the transport peer when the assembly declares no
`request_evidence`. The limit keys an IPv6 client by its /64. With anonymous
rules declared and no `request_evidence`, `create_app` raises
`AnonymousRateLimitConfigurationError` in production (every caller would share
the proxy's bucket) and warns elsewhere.
The global limiter still keys on the transport peer (unchanged).

**Store.** `PostgresRateLimitStore` counts in `public.rate_limit_buckets`
(migration `0031_rate_limit_buckets`, platform-catalog posture: no RLS, granted to
`platform_api`/`app_admin`, revoked from `app_user`; only a SHA-256 of the key is
stored: an HMAC-SHA256 under `ANONYMOUS_RATE_LIMIT_KEY_SECRET`, which production
requires (>= 32 bytes, distinct from the JWT, session and CSRF secrets; resolved
by name through `Settings`, rotating it resets open windows). It counts through
`DatabaseRuntime.bounded_platform_session`: a dedicated pool (4 connections, no
overflow, 0.5 s checkout timeout, 500 ms statement timeout) built from the
platform engine's URL, so `PLATFORM_DATABASE_URL` must be set and TLS must be
expressed in the DSN. Pool or statement timeouts answer 503. The global limiter
runs before it, and a key already over budget is refused from an in-process
cache without a database round trip. Fixed windows: up to 2x the budget across a window boundary.

**Adopter upgrade note.** (1) Upgrading changes nothing until routes are
declared. (2) Apply migration 0031 to every database before declaring routes;
until then a declared route answers 503 (fail closed), not unlimited.
(3) Production refuses `ANONYMOUS_RATE_LIMIT_STORE=memory` when routes are
declared, raising `AnonymousRateLimitStoreError` from `create_app` and reporting
it from `validate_settings`; a custom store must declare `shared = True`.
(4) Declare `request_evidence` with the trusted proxies so the key is the real
client; production refuses to build the app without it. (4a) Every declared rule
must equal a route template the application serves (include and mount prefixes
included); production refuses to start otherwise, other environments warn. (5) The reference deployment declares no routes yet; enabling its login
routes is a deploy-configuration step. Source only: no version allocated, no
adoption qualified; PostgreSQL grants and migration are covered by hosted CI.


## Client address derivation — 2026-11-09, source only (behaviour change)

`TrustedProxyPolicy.client_address` (and so `RequestEvidence.client_address`)
changed from "leftmost `X-Forwarded-For` entry" to "first untrusted hop walking
from the right". A proxy appends to the header, so everything left of its own
entry is client-supplied; the old rule let any caller choose the address the
audit trail, structured logs and the anonymous rate limit recorded for them. The
new rule returns the nearest address a trusted proxy actually observed, requires
it to be a bare IP address (no port, brackets, zone id or empty entry; IPv4-mapped
IPv6 is reported as IPv4), and falls back to the transport peer for an
unreadable chain or one made only of trusted hops. Repeated `X-Forwarded-For`
lines are now one comma-joined chain. CSRF does not read the client address.
Adopter note: a product that relied on the leftmost entry to see through a
multi-proxy chain must list every proxy in its `TrustedProxyPolicy`; an
unlisted proxy is now the reported client. `X-Real-IP` remains the fallback only
when no `X-Forwarded-For` is present.

"""Integration's `ModuleManifest`.

The four D1 fields must match this module's row in
`dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER` (`INTEGRATION_MIGRATION_OWNER`)
exactly, or `NamespaceRegistry.from_manifests` refuses the composition at boot.

## Two planes (ADR-0023)

A connection belongs either to the platform or to one organisation. An
application (ERP, Sub) uses the organisation side, under row security; the
tables without the ``tenant_`` prefix stay revoked from its login. Both planes
are installed together. Destinations, the sending of received records, event
subscriptions, shadow evidence and outbound repair are platform-plane only.

## Why `core=False`

A deployment with no external integrations is a real deployment. Being
non-core makes "is this deployment integrating with anything" a question with
an answer rather than a formality.
"""

from __future__ import annotations

from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import Backoff, JobSpec, RunFailed, TaskSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    PLATFORM_AUDIT_LOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_integration import channel_road as _channel_road  # noqa: F401
from dotmac_integration import other_work as _other_work  # noqa: F401
from dotmac_integration import outward as _outward  # noqa: F401
from dotmac_integration import record_kinds as _record_kinds
from dotmac_integration import (
    record_telling,
    silent_reads,
    telling_address,
    telling_work,
)
from dotmac_integration.brought import MAX_BYTES as _CONTENT_LIMIT  # noqa: F401
from dotmac_integration.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_integration.checks import (
    PER_PERSON_PER_HOUR as _CHECK_LIMIT,  # noqa: F401
)
from dotmac_integration.checks import (
    SOURCE_EXTENSION_POINT,
)
from dotmac_integration.connections import applications
from dotmac_integration.copying import EXTENSION_POINT as _PUBLISHED_EXTENSION_POINT
from dotmac_integration.declared import CONTRACTS_POINT, install_declared
from dotmac_integration.definitions import RESOURCES, TELL_CHANGE, TELL_READ
from dotmac_integration.equipment import SEND_GATE_EXTENSION_POINT
from dotmac_integration.flows import (
    CALLBACK_EXTENSION_POINT,
    FILE_TAKERS_EXTENSION_POINT,
    FLOW_EXTENSION_POINT,
    FLOW_POINT,
    FLOW_SCOPE,
    FileNotHere,
)
from dotmac_integration.fx_policy_partner import fetch_rates
from dotmac_integration.handshake import SCOPE as _HANDSHAKE_SCOPE
from dotmac_integration.health import AFTER_RESTORE, CONNECTIONS, TITLE, WAITING
from dotmac_integration.mapping import OWNERS_POINT, MappingOwner
from dotmac_integration.models import PLATFORM_TABLES
from dotmac_integration.outcome_told import OUTCOMES_POINT
from dotmac_integration.outside import Rising
from dotmac_integration.own_uses import HOLDS_CONNECTIONS
from dotmac_integration.patience import GIVE_UP_HOURS as _GIVE_UP_HOURS  # noqa: F401
from dotmac_integration.poll_schedule import POLL_SCHEDULE_PLATFORM_TABLES
from dotmac_integration.provisioning import PROVISION_PLATFORM_TABLES
from dotmac_integration.reads import ADVERTS_FLOW, ADVERTS_POINT
from dotmac_integration.received_clearing import ERASE_RECEIVED_AFTER  # noqa: F401
from dotmac_integration.retention import RETENTION_PLATFORM_TABLES
from dotmac_integration.shadow import SHADOW_PLATFORM_TABLES
from dotmac_integration.staff_workspace_partner import tile_source
from dotmac_integration.task_args import (
    CheckArgs,
    FileArgs,
    PollArgs,
    ProvisionArgs,
    ReceiveArgs,
    SendArgs,
)
from dotmac_integration.uses import USES_EXTENSION_POINT
from dotmac_integration.visitors import VISITOR_EXTENSION_POINT

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "integration.delivery.replayed": "Delivery sent again",
        "integration.receipt.replayed": "Receipt processed again",
        "integration.leases.released": "Locks released",
        "integration.ingress_endpoint.minted": "Receiving address created",
        "integration.ingress_endpoint.rotated": "Receiving address replaced",
        "integration.ingress_endpoint.revoked": "Receiving address withdrawn",
        "integration.held_call.expired": "Held call expired",
        "integration.flow.paused": "List paused",
        "integration.flow.resumed": "List resumed",
        "integration.flow.read_again": "List read again from the start",
        "integration.source.confirmed": "Restored application confirmed",
        "integration.source.compared": "Restored application compared",
        "integration.record_link.corrected": "Record link corrected",
        "integration.record_link.imported": "Record links taken in",
        "integration.retention.evidence.purged": "Evidence removed",
        "integration.retention.payloads.redacted": "Contents removed",
        "integration.retention.hold.placed": "Hold placed",
        "integration.retention.hold.released": "Hold released",
        "integration.delivery.reconciled": "Delivery outcome settled",
        "integration.delivery.not_sent": "Delivery marked not sent",
        "integration.installation.quarantined": "Connection stopped",
        "integration.installation.quarantine_released": "Connection released",
        "integration.connector_secret.set": "Connection secret set",
        "integration.connection.created": "Connection added",
        "integration.connection.changed": "Connection changed",
        "integration.connection.paused": "Connection paused",
        "integration.connection.retired": "Connection retired",
        "integration.connection.tested": "Connection tested",
        "integration.flow.changed": "Flow settings changed",
        "integration.value_check.asked": "Value check asked",
        "integration.other_work.searched": "Job of another application searched",
        "integration.other_work.answered": "Job search answered",
        "other_work": "Job search",
        "integration.value_check.confirmed": "Differing answer confirmed",
        "value_check": "Value check",
        "delivery_attempt": "Delivery",
        "inbox_receipt": "Receipt",
        "held_call": "Held call",
        "polling_checkpoint": "List",
        "record_link": "Record link",
        "capability_binding": "Connection link",
        "connector_installation": "Connection",
    }
)

module = module_manifest(
    *RESOURCES,
    # A connection that fails far more than usual raises the ordinary alarm,
    # where something raises alarms.
    works_with=(
        "publishing",
        "network_observability",
        "workflow_runtime",
        "fx_policy",
        "staff_workspace",
        "template_studio",
    ),
    contributions=(
        Contribution(NOTICE_DECLARATIONS_POINT, silent_reads.NOTICE),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in silent_reads.TEXTS),
        Contribution(WORK_POINT, silent_reads.WAITING),
        Contribution("integration.connection_uses", HOLDS_CONNECTIONS),
        Contribution(
            "integration.capability_contracts", Partner("integration", (_ASKED_FOR, {}))
        ),
        Contribution(FLOW_POINT, ADVERTS_FLOW),
        Contribution(NOTICE_DECLARATIONS_POINT, telling_address.NOTICE),
        Contribution(MESSAGE_TEXTS_POINT, telling_address.TEXT),
        Contribution(MESSAGE_TEXTS_POINT, telling_address.SCREEN_TEXT),
        Contribution(WORK_POINT, telling_work.UNCONFIRMED),
        Contribution(
            "staff_workspace.other_applications",
            Partner("integration", applications),
        ),
        # The connected supplier of map backgrounds.
        Contribution(
            "staff_workspace.tile_source", Partner("integration", tile_source)
        ),
        # The connected source of exchange rates.
        Contribution("fx_policy.rate_feed", Partner("integration", fetch_rates)),
        Contribution(
            "network_observability.troubles", Partner("integration", Rising())
        ),
        # Records are heard where the automations hear them.
        Contribution(
            "workflow_runtime.record_happened",
            Partner("integration", record_telling.Hearing()),
        ),
    ),
    code="integration",
    version="0.1.0a23",
    core=False,
    # The connection test (and the engine) run on the task runner.
    dependencies=("durable_timers",),
    setting_domains=("integration",),
    settings_pages=(
        SettingsPageSpec(
            code="integration.general",
            title=LocalizedText("integration.page_general", "Connections"),
            group="integrations",
            order=10,
            fields=(
                SettingsField(
                    "integration",
                    "flow.give_up_hours",
                    "number",
                    section="copying",
                ),
                SettingsField(
                    "integration",
                    "held_call.keep_hours",
                    "number",
                    section="messages",
                ),
                SettingsField(
                    "integration",
                    "message.erase_after_days",
                    "number",
                    shown="common",
                    section="messages",
                ),
                SettingsField(
                    "integration",
                    "content.clear_after_days",
                    "number",
                    section="messages",
                ),
                SettingsField(
                    "integration",
                    "received.erase_after_days",
                    "number",
                    section="messages",
                ),
                SettingsField(
                    "integration",
                    "other_work.ticket_shared",
                    "switch",
                    shown="common",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.ticket_tells",
                    "choice",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.task_shared",
                    "switch",
                    shown="common",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.task_tells",
                    "choice",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.visit_shared",
                    "switch",
                    shown="common",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.visit_tells",
                    "choice",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.closed_days",
                    "number",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.per_person_per_hour",
                    "number",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.per_company_per_day",
                    "number",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "other_work.per_key_per_hour",
                    "number",
                    section="jobs",
                ),
                SettingsField(
                    "integration",
                    "value_check.consent_required",
                    "switch",
                    shown="common",
                    section="checks",
                ),
                SettingsField(
                    "integration",
                    "value_check.per_person_per_hour",
                    "number",
                    section="checks",
                ),
                SettingsField(
                    "integration",
                    "value_check.keep_person_identifiers_days",
                    "number",
                    section="checks",
                ),
                SettingsField(
                    "integration",
                    "value_check.check_all",
                    "switch",
                    section="checks",
                ),
                SettingsField(
                    "integration",
                    "value_check.check_all_per_minute",
                    "number",
                    section="checks",
                ),
                SettingsField(
                    "integration",
                    "outside.alarm_count",
                    "number",
                    section="outside",
                ),
                SettingsField(
                    "integration",
                    "outside.alarm_window_minutes",
                    "number",
                    section="outside",
                ),
                SettingsField(
                    "integration",
                    "outside.keep_days",
                    "number",
                    section="outside",
                ),
                SettingsField(
                    "integration",
                    "reads.silent_after_hours",
                    "number",
                    section="outside",
                ),
                SettingsField(
                    "integration",
                    "records.stop_after_failures",
                    "number",
                    section="outside",
                ),
                SettingsField(
                    "integration",
                    "records.schedule_look_back_minutes",
                    "number",
                    section="outside",
                ),
                SettingsField(
                    "integration",
                    "content.max_bytes",
                    "number",
                    section="content",
                ),
                SettingsField(
                    "integration",
                    "copy.compare_nightly",
                    "switch",
                    shown="common",
                    section="copying",
                ),
                SettingsField(
                    "integration",
                    "copy.compare_hour",
                    "number",
                    section="copying",
                ),
            ),
            sections=(
                SettingsSection(
                    "messages",
                    LocalizedText("integration.section_messages", "Messages"),
                ),
                SettingsSection(
                    "jobs",
                    LocalizedText("integration.section_jobs", "Job search"),
                ),
                SettingsSection(
                    "checks", LocalizedText("integration.section_checks", "Checks")
                ),
                SettingsSection(
                    "copying", LocalizedText("integration.section_copying", "Copying")
                ),
                SettingsSection(
                    "outside",
                    LocalizedText("integration.section_outside", "Failures outside"),
                ),
                SettingsSection(
                    "content",
                    LocalizedText("integration.section_content", "Device exports"),
                ),
            ),
            search=("connection", "message", "check"),
            read="integration.connections.read",
            manage="integration.connections.manage",
        ),
    ),
    settings_groups=(
        SettingsGroup(
            "integrations",
            LocalizedText("integration.group_integrations", "Integrations"),
            order=85,
        ),
    ),
    jobs=(
        JobSpec(
            code="held_call_clearing",
            handler="dotmac_integration.jobs:clear_held_calls",
            plane="platform",
            interval_seconds=60,
            mode="own_session",
            pausable=False,
            hard_limit_seconds=300,
            switchable=False,
            max_interval_seconds=86_400,
            description="Check, apply or expire incoming calls held for the worker.",
        ),
        JobSpec(
            code="organisation_held_call_clearing",
            handler="dotmac_integration.jobs:clear_organisation_held_calls",
            plane="tenant",
            interval_seconds=60,
            mode="own_session",
            pausable=False,
            hard_limit_seconds=300,
            switchable=False,
            max_interval_seconds=86_400,
            description="The same for one organisation's held calls.",
        ),
        JobSpec(
            code="engine_tick",
            handler="dotmac_integration.tasks:tick",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            min_interval_seconds=5,
            hard_limit_seconds=300,
            switchable=False,
            max_interval_seconds=86_400,
            description="Queue what is due and apply what waits.",
        ),
    ),
    # A queued message of the app: handed to the sending connection.
    event_handlers=(
        EventHandlerSpec(
            event_type="delivery.dispatch.v1",
            name="integration.messages",
            handler="dotmac_integration.messages:hand_over",
            dead_letter="dotmac_integration.messages:gave_up",
        ),
    ),
    tasks=(
        TaskSpec(
            code="receive",
            handler="dotmac_integration.tasks:receive_callbacks",
            args_model=ReceiveArgs,
            mode="own_session",
            lane="outside",
            concurrency_key="intg.receive",
            safe_to_repeat=True,  # events are recorded and applied once
            description="Check and apply the incoming calls that wait.",
        ),
        TaskSpec(
            code="poll",
            reaches_outside=True,
            handler="dotmac_integration.tasks:poll",
            args_model=PollArgs,
            mode="own_session",
            lane="outside_poll",
            concurrency_key="intg.poll:{checkpoint_id}",
            safe_to_repeat=True,
            description="Read one page of one list.",
        ),
        TaskSpec(
            code="send",
            reaches_outside=True,
            handler="dotmac_integration.tasks:send",
            args_model=SendArgs,
            mode="own_session",
            lane="outside",
            concurrency_key="intg.send:{slot}",
            # The delivery row is claimed once; a repeat finds it taken.
            safe_to_repeat=True,
            description="One attempt of one delivery.",
        ),
        TaskSpec(
            code="value_check",
            reaches_outside=True,
            handler="dotmac_integration.tasks:value_check",
            args_model=CheckArgs,
            mode="own_session",
            lane="outside",
            concurrency_key="intg.check:{slot}",
            safe_to_repeat=True,  # an answered check is not asked again
            description="Ask a provider one question about a value.",
        ),
        TaskSpec(
            code="provision",
            reaches_outside=True,
            handler="dotmac_integration.tasks:provision",
            args_model=ProvisionArgs,
            mode="own_session",
            lane="outside",
            concurrency_key="intg.provision:{operation_id}",
            safe_to_repeat=True,
            description="One unit of one provisioning operation.",
        ),
        TaskSpec(
            code="feed_file",
            reaches_outside=True,
            handler="dotmac_integration.app_feed_file:feed_file",
            args_model=FileArgs,
            mode="own_session",
            lane="outside",
            concurrency_key="intg.file:{connection_id}:{file_id}",
            safe_to_repeat=True,  # a file is taken once by its other id
            retry_on=(FileNotHere,),
            max_attempts=20,
            backoff=Backoff(first_seconds=60, factor=3, max_seconds=21_600),
            on_failed="feed_file_gave_up",
            description="Fetch one file of a record of another application.",
        ),
        TaskSpec(
            code="feed_file_gave_up",
            handler="dotmac_integration.app_feed_file:feed_file_gave_up",
            args_model=RunFailed,
            mode="own_session",
            safe_to_repeat=True,
            retry_on=(Exception,),
            max_attempts=20,
            cancel="owner",
            description="Say on the record that a file never arrived.",
        ),
    ),
    links=(
        LinkRef(
            "dotmac_integration.publishing_link:module", ("integration", "publishing")
        ),
    ),
    extension_points=(
        FLOW_EXTENSION_POINT,
        FILE_TAKERS_EXTENSION_POINT,
        CALLBACK_EXTENSION_POINT,
        VISITOR_EXTENSION_POINT,
        SOURCE_EXTENSION_POINT,
        # what may be sent outside is chosen on the form and shown on the
        # subscription it makes
        ExtensionPoint(
            record_telling.TOLD_POINT,
            Partner,
            asks=(),
            shown="asker:integration.record_subscription",
        ),
        # one record kept by whoever keeps adverts; with nobody the flow refuses
        ExtensionPoint(
            ADVERTS_POINT,
            Partner,
            asks=(Ask("target", when="job", writes=True, shown="nothing"),),
        ),
        # a fault of the owner's is undone alone: the outcome is still recorded
        ExtensionPoint(
            OUTCOMES_POINT,
            Partner,
            asks=(
                Ask(
                    "told",
                    when="save",
                    writes=True,
                    fails="leave_out",
                    instead=None,
                    shown="nothing",
                ),
            ),
        ),
        # read when somebody ties one record: entries are data, nothing shown
        ExtensionPoint(
            OWNERS_POINT,
            MappingOwner,
            key="kind",
            asks=(),
            shown="nothing",
            names={"right": "right"},
        ),
        _PUBLISHED_EXTENSION_POINT,
        # Declarations, installed at every program's start. No page lists
        # them. A capability's name on a connection or a failure is that row's
        # own, under that row's right.
        ExtensionPoint(
            CONTRACTS_POINT,
            Partner,
            on_install=install_declared,
            installed_too=True,
            asks=(),
            shown="nothing",
        ),
        SEND_GATE_EXTENSION_POINT,
        USES_EXTENSION_POINT,
    ),
    # ── D1 database identity ────────────────────────────────────────────────
    short_code="intg",
    migration_prefix="ig",
    migration_branch="integration",
    # An organisation's connections and their passwords, under row security.
    # Literal: the stdlib-only catalogue generator must be able to read this
    # plane without importing SQLAlchemy or constructing the manifest.
    tables=(
        "tenant_connector_installations",
        "tenant_connector_config_revisions",
        "tenant_capability_bindings",
        "tenant_connector_secrets",
        "tenant_inbox_receipts",
        "tenant_delivery_attempts",
        "tenant_polling_checkpoints",
        "tenant_polling_attempt_failures",
        "tenant_held_calls",
        "tenant_provision_operations",
        "tenant_provision_step_attempts",
        "tenant_provision_step_secrets",
        "tenant_receipt_legal_holds",
        "tenant_delivery_legal_holds",
        "tenant_record_links",
        "tenant_value_checks",
        "tenant_brought_content",
        "tenant_outside_faults",
        "tenant_applied_records",
        "tenant_source_marks",
        "tenant_record_sends",
    ),
    health_sections=(CONNECTIONS, WAITING, AFTER_RESTORE),
    # COMPOSED from the areas that own the tables, not one hand-maintained
    # list. `models.PLATFORM_TABLES` is the control-plane and execution
    # machinery; `retention.RETENTION_PLATFORM_TABLES` is the legal-hold
    # ledger. Declaring each beside the code that owns it keeps the declaration
    # honest — and keeps two concurrent slices from editing one tuple.
    platform_tables=(
        PLATFORM_TABLES
        + RETENTION_PLATFORM_TABLES
        + SHADOW_PLATFORM_TABLES
        + POLL_SCHEDULE_PLATFORM_TABLES
        + PROVISION_PLATFORM_TABLES
        + ("connector_secrets", "held_calls")
    ),
    # ── Logical database prerequisites ──────────────────────────────────────
    # THREE effects this module needs that none of its own migrations create.
    #
    # `module_database_roles.v1` is the older of the two and the one that was
    # never declared at all. `ig_0001` grants `platform_api`/`app_admin` and
    # revokes `app_user` across every table it makes — on the platform plane the
    # privilege boundary IS the isolation (ADR-0023) — and a module may not
    # create a role. That dependency has been expressed since `0.1.0a1` as the
    # frozen literal `depends_on = ("0001_initial_tenant_schema",)` in `ig_0001`
    # itself, which is exactly what ADR-0006 D1's amendment forbids: an edge
    # true only in the assembly that wrote it. Declaring the EFFECT here is the
    # half that is portable, statically enforced (the composed gate refuses an
    # assembly that binds no provider) and, unlike the literal, correct about
    # what is needed — the roles, not the tenant catalogue, which no `mod_intg`
    # table references. See `docs/adr/0006-…` and
    # `tests/architecture/test_integration_frozen_depends_on.py` for why the
    # literal itself cannot be retired in this version.
    #
    # `idempotency_ledger.v1` is the effect this module needs that none of its
    # own migrations create.
    # `run_effect_once` delegates at-most-once to the kernel (hard rule 21,
    # ADR-0014), so `public.platform_idempotency_records` is written at REQUEST
    # time and nothing in `ig_0001`..`ig_0006` touches it. Undeclared — every
    # release up to and including `0.1.0a2` — an adopter that runs its own
    # lineage and never ran the kernel's passes every gate this module has,
    # migrates cleanly, and dies on `UndefinedTable` at the first guarded
    # effect. A runtime dependency is still a dependency; it just has no DDL to
    # betray it. Same defect as `dotmac-numbering` 0.1.0a1, found by the ERP
    # adoption dossier and named by kernel a66.
    #
    # COMMON, not `platform_requires`: `supported_plane_sets` is unset, so both
    # planes are installed together and there is no selection under which the
    # requirement could lapse. A plane list would need `module=`, which reads
    # `selected_module_planes`, which no atomic module may have
    # (`validate_module_plane_selections` refuses a selection when only one
    # plane set is supported).
    # `write_platform_audit_event` is the third: repair and retention commands
    # write `public.platform_audit_events` at request time. Kernel a68 names
    # that append-only effect, and `ig_0008` verifies it after the a66 ledger
    # effect already verified by `ig_0007`.
    requires=(
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        PLATFORM_AUDIT_LOG_V1.name,
        APP_KEY_GUARD_V1.name,
        # The holding time of a held call is a setting.
        TENANT_SETTINGS_V1.name,
        # An organisation's rows belong to it, and so does their trail.
        TENANT_SCOPE_CATALOG_V1.name,
        TENANT_AUDIT_LOG_V1.name,
    ),
    # ── Declared audit actions ──────────────────────────────────────────────
    # The FIXED set this module writes, declared rather than left as string
    # literals scattered through `operations`. ADR-0008's rule applied to an
    # audit vocabulary: a code with no declaration cannot be reviewed or
    # deprecated, and `write_audit_event` refusing an undeclared action is what
    # makes the declaration load-bearing rather than documentation.
    #
    # Every one of these has a real caller in `dotmac_integration.operations`
    # or `dotmac_integration.lifecycle`; a declared action with no writer is
    # dead vocabulary that reads as a working trail.
    #
    # The three `ingress_endpoint.*` codes are the security-relevant ones: an
    # ingress endpoint key is a BEARER credential, so who minted, rotated or
    # revoked one — and when — is the trail an incident actually reads. The
    # KEY is never in the event; see `lifecycle._endpoint_audit`.
    words=(*_AUDIT_WORDS, TITLE),
    audit_actions=(
        "integration.delivery.replayed",
        "integration.receipt.replayed",
        "integration.leases.released",
        "integration.ingress_endpoint.minted",
        "integration.ingress_endpoint.rotated",
        "integration.ingress_endpoint.revoked",
        "integration.held_call.expired",
        "integration.flow.paused",
        "integration.flow.resumed",
        "integration.flow.read_again",
        "integration.source.confirmed",
        "integration.source.compared",
        "integration.record_link.corrected",
        "integration.record_link.imported",
        # Retention. A sweep that destroys content leaves a record of what it
        # destroyed and under whose retention period; a hold leaves a record of
        # who forbade it. None of these details carries a payload or a
        # `provider_event_id` — see `retention.py`.
        "integration.retention.evidence.purged",
        "integration.retention.payloads.redacted",
        "integration.retention.hold.placed",
        "integration.retention.hold.released",
        # Ambiguous-outcome reconciliation, written by
        # `dotmac_integration.outbound_repair`. ONE code for all three provider
        # verdicts, with the verdict in the event's details: landed, not landed
        # and unknown are one operation whose answer differed, not three
        # operations. Splitting them would turn "how many commands were
        # reconciled" into a query over a vocabulary.
        #
        # Requeueing has no code of its own here on purpose — `operations`
        # already writes `integration.delivery.replayed` and stays the single
        # writer of that fact whether an operator or a reconciler asked for it.
        "integration.delivery.reconciled",
        # The system closing a delivery that never left.
        "integration.delivery.not_sent",
        # Containment. Quarantine stops an installation consuming the outbound
        # queue and answering ingress, so both directions are on the trail: who
        # stopped trusting it, and who decided it could come back. See
        # `lifecycle.QUARANTINE_AUDIT_ACTIONS`.
        "integration.installation.quarantined",
        "integration.installation.quarantine_released",
        # A connection's stored secret was set or replaced; the name only.
        "integration.connector_secret.set",
        # The connection page and its worker test: who and what, never a password.
        "integration.connection.created",
        "integration.connection.changed",
        "integration.connection.paused",
        "integration.connection.retired",
        "integration.connection.tested",
        "integration.flow.changed",
        # A check of a value: who asked about which record's field, and who
        # took a differing answer as right. Never the value.
        "integration.value_check.asked",
        "integration.value_check.confirmed",
        # A search for a job of another application: who, which connection,
        # the outcome and the count. Never the words or a title.
        "integration.other_work.searched",
        "integration.other_work.answered",
    ),
    # What modules declare to travel, and the level its settings are held at.
    scope_kinds=(FLOW_SCOPE, _HANDSHAKE_SCOPE),
    # ── One permission, checked by the function it guards ───────────────────
    # `mapping.correct` and `mapping.import_links` ask it of the person
    # (`correct` also takes the right of the kind's owner, `OWNERS_POINT`). The
    # operations HTTP surface is still the assembly's; the codes for it land
    # with the guards that reference them. No capabilities.
    permissions=(
        *_record_kinds.RIGHTS,
        *(
            # No role holds these until an administrator gives them.
            PermissionSpec(
                code=code, description=said, default_roles=(code,), sensitive=True
            )
            for code, said in (
                (TELL_READ, "See what is told to outside addresses."),
                (TELL_CHANGE, "Tell outside addresses about records."),
            )
        ),
        PermissionSpec(
            "integration.other_work.find",
            "Search jobs of another application to name one on a record.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "integration.mapping.correct",
            "Correct which record belongs to which in another app.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            "integration.connections.read",
            "See connections to other apps and what travels over them.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "integration.connections.manage",
            "Add, change, test and pause connections and their flows.",
            default_roles=("admin",),
            sensitive=True,
        ),
    ),
)

__all__ = ["module"]

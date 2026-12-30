"""``inbox_operations`` with its queue pages, giving inbox its assignment.

Compose this ``module`` with ``dotmac_inbox.screens.manifest``.
"""

from __future__ import annotations

from dotmac_kernel.contributions import Ask, Contribution, ExtensionPoint, Partner
from dotmac_kernel.dataset_query import QueryFilter, computed
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ActionField, FilterSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import RecordButton, RelationSpec
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_template_studio import (
    NOTICE_POINT,
)

import dotmac_inbox_operations.screens.definitions  # noqa: F401  (the words)
from dotmac_inbox_operations import channel_choice
from dotmac_inbox_operations.contracts import PresenceState
from dotmac_inbox_operations.manifest import module as core
from dotmac_inbox_operations.models import (
    ConversationAssignment,
    InboxAgentPresence,
    InboxEscalationRequest,
    InboxQueue,
    InboxQueueMember,
    InboxRoutingRule,
    InboxTransferRequest,
)
from dotmac_inbox_operations.screens import ends, members, work
from dotmac_inbox_operations.screens.assignment import _Assignment, install
from dotmac_inbox_operations.screens.points import HEADS_POINT, TEAM_POINT
from dotmac_inbox_operations.screens.timers import (
    HANDED_BACK,
    HANDED_BACK_TEXT,
    OFFLINE_GRACE,
    REPLY_DUE,
    REPLY_DUE_TEXT,
    SPECS,
)

_RULE_ASK = (
    ActionField(
        "queue",
        T("inbox.rule.queue", "Team queue"),
        "select",
        True,
        lambda ctx: _Assignment().queues(ctx),
    ),
    ActionField(
        "channel",
        T("inbox.rule.channel", "Channel"),
        "select",
        True,
        lambda ctx: tuple(channel_choice.offered(ctx.db, ctx.tenant_id).items()),
    ),
)
_STATE = ActionField(
    "to_state",
    T("inbox.availability.state", "I am"),
    "select",
    True,
    tuple(
        (one.value, T(f"inbox.availability.{one.name.lower()}", one.name.title()))
        for one in PresenceState
    ),
)
_WAITING = T("inbox.settings.waiting", "Waiting")
_WHY = ActionField("why", T("inbox.handover.why", "Why"), "text", True)

QUEUES = resource(InboxQueue, check=ends.queue)
_WHO = tuple(
    ActionField(name, label, "select", False, options)
    for name, label, options in (
        ("person", T("inbox.member.person", "Person"), members.people),
        ("role", T("inbox.member.role", "Role"), members.roles),
        ("department", T("inbox.member.department", "Department"), members.departments),
        (
            "team",
            T("inbox.member.team", "Team (only those named here may claim)"),
            members.teams,
        ),
    )
)
MEMBERS = resource(
    InboxQueueMember,
    create=members.add,
    changes=False,
    ask=(_RULE_ASK[0], *_WHO),
    refusals=(members.ONE_OF, members.ALREADY),
    filter_words=(
        FilterSpec(
            "queue_id",
            T("inbox.rule.queue", "Team queue"),
            common=False,
            record="queue",
        ),
    ),
    actions=(
        action(
            "remove",
            T("inbox.member.remove", "Remove"),
            "inbox_operations.queue.manage",
            members.remove,
            confirm=T(
                "inbox.member.remove.effect",
                "A queue that names nobody is open to everybody with the right.",
            ),
            refusals=(members.ONE_OF,),
        ),
    ),
)
RULES = resource(
    InboxRoutingRule,
    create=work.create_rule,
    ask=_RULE_ASK,
    refusals=(work.REFUSED,),
    computed=(computed("connection", "Connection", work.rule_connection),),
)
AVAILABILITY = resource(
    InboxAgentPresence,
    create=work.set_own_presence,
    changes=False,
    ask=(_STATE,),
    refusals=(work.REFUSED,),
    actions=(
        action(
            "sign_off",
            T("inbox.availability.sign_off", "Sign off"),
            "inbox_operations.presence.self",
            work.sign_off,
            confirm=T(
                "inbox.availability.sign_off.effect",
                "Nothing more is given to them; what they hold is given back.",
            ),
            refusals=(work.REFUSED,),
        ),
    ),
    sees_all="inbox_operations.presence.manage",
    own=lambda viewer: InboxAgentPresence.agent_reference == str(viewer.person_id),
)
TRANSFERS = resource(
    InboxTransferRequest,
    create=work.ask_transfer,
    changes=False,
    ask=(
        ActionField(
            "conversation",
            T("inbox.handover.conversation", "Conversation"),
            "record",
            True,
            record="conversation",
        ),
        ActionField(
            "to",
            T("inbox.handover.to", "To"),
            "select",
            True,
            lambda ctx: _Assignment().people(ctx),
        ),
        _WHY,
    ),
    refusals=(work.REFUSED,),
    actions=tuple(
        action(
            code,
            label,
            "inbox_operations.conversation.transfer",
            command,
            ask=asks,
            confirm=effect,
            refusals=(work.REFUSED,),
        )
        for code, label, command, asks, effect in (
            (
                "accept",
                T("inbox.handover.accept", "Take it over"),
                work.accept,
                (),
                T("inbox.handover.accept.effect", "The conversation is yours."),
            ),
            (
                "decline",
                T("inbox.handover.decline", "Refuse"),
                work.decline,
                (_WHY,),
                T("inbox.handover.decline.effect", "It stays where it is."),
            ),
            (
                "cancel",
                T("inbox.handover.cancel", "Withdraw"),
                work.cancel,
                (_WHY,),
                T("inbox.handover.cancel.effect", "It stays where it is."),
            ),
        )
    ),
)
_CONVERSATION = ActionField(
    "conversation",
    T("inbox.handover.conversation", "Conversation"),
    "record",
    True,
    record="conversation",
)
#: The filter the conversation page's buttons prefill.
_OF_CONVERSATION = FilterSpec(
    "conversation",
    T("inbox.handover.conversation", "Conversation"),
    common=False,
    record="conversation",
)
_NAMED = QueryFilter("conversation", "equals", ("conversation_reference",))
HELD = resource(
    ConversationAssignment,
    create=work.claim,
    changes=False,
    ask=(_CONVERSATION,),
    filter_words=(_OF_CONVERSATION,),
    saved_filters=(_NAMED,),
    refusals=(work.REFUSED,),
)
ESCALATIONS = resource(
    InboxEscalationRequest,
    create=work.escalate,
    changes=False,
    filter_words=(_OF_CONVERSATION,),
    saved_filters=(_NAMED,),
    ask=(
        _CONVERSATION,
        ActionField(
            "to",
            T("inbox.escalate.to", "Ask"),
            "select",
            True,
            lambda ctx: _Assignment().people(ctx),
        ),
        ActionField(
            "urgency",
            T("inbox.escalate.severity", "How urgent"),
            "select",
            True,
            tuple(
                (code, T(f"inbox.escalate.severity.{code}", label))
                for code, label in (
                    ("normal", "Normal"),
                    ("high", "High"),
                    ("urgent", "Urgent"),
                )
            ),
        ),
        _WHY,
    ),
    refusals=(work.REFUSED,),
)
_PAGES = (QUEUES, MEMBERS, RULES, AVAILABILITY, TRANSFERS, HELD, ESCALATIONS)

#: On the conversation's own page. Signing off is a person's own availability
#: row, not the conversation's: that button opens it.
_BUTTONS = (
    RecordButton(
        "claim",
        T("inbox.conversation.claim", "Claim"),
        of="conversation",
        list_code=HELD.kind.declared.spec.code,  # type: ignore[attr-defined]
        action="create",
        filter="conversation",
        when=work.unheld,
        position=1,
    ),
    RecordButton(
        "ask_for_help",
        T("inbox.conversation.ask_for_help", "Ask for help"),
        of="conversation",
        list_code=ESCALATIONS.kind.declared.spec.code,  # type: ignore[attr-defined]
        action="create",
        filter="conversation",
        position=2,
    ),
    RecordButton(
        "sign_off",
        T("inbox.availability.sign_off", "Sign off"),
        of="conversation",
        route="inbox_operations_presence_list",
        permission="inbox_operations.presence.self",
        position=3,
    ),
)

#: What the conversation's page lists of this module.
_RELATIONS = tuple(
    RelationSpec(
        key=key,
        label=T(f"inbox_operations.relation.{key}", label),
        of="conversation",
        list_code=to.kind.declared.spec.code,  # type: ignore[attr-defined]
        filter="conversation",
    )
    for key, label, to in (
        ("held", "Who has held it", HELD),
        ("help", "Requests for help", ESCALATIONS),
    )
) + (
    RelationSpec(
        key="members",
        label=T("inbox_operations.relation.members", "Members"),
        of="queue",
        list_code=MEMBERS.kind.declared.spec.code,  # type: ignore[attr-defined]
        filter="queue_id",
    ),
)

module = module_manifest(
    *_PAGES,
    code=core.code,
    version=core.version,
    core=core.core,
    short_code=core.short_code,
    migration_prefix=core.migration_prefix,
    migration_branch=core.migration_branch,
    tables=core.tables,
    platform_tables=core.platform_tables,
    requires=core.requires,
    links=(
        # a team a queue names is not switched off under it
        *core.links,
        # a queue may name a department, where People is there
        LinkRef(
            "dotmac_inbox_operations.department_link:module",
            ("inbox_operations", "people", "inbox"),
        ),
    ),
    dependencies=("inbox", "template_studio"),
    works_with=("people",),
    extension_points=(
        *core.extension_points,
        ExtensionPoint(
            TEAM_POINT,
            Partner,
            asks=(
                Ask("choices", when="save"),
                Ask("members", when="save", shown="nothing"),
            ),
        ),
        ExtensionPoint(
            HEADS_POINT,
            Partner,
            asks=(Ask("head", when="save", shown="nothing"),),
        ),
    ),
    record_buttons=_BUTTONS,
    relations=_RELATIONS,
    contributions=(
        Contribution(NOTICE_POINT, REPLY_DUE),
        Contribution(MESSAGE_TEXTS_POINT, REPLY_DUE_TEXT),
        Contribution(NOTICE_POINT, HANDED_BACK),
        Contribution(MESSAGE_TEXTS_POINT, HANDED_BACK_TEXT),
        Contribution(NOTICE_POINT, work.ESCALATED),
        Contribution(
            MESSAGE_TEXTS_POINT,
            MessageText(
                work.ESCALATED.code,
                "Help is asked for on a conversation",
                "Help is asked for on a conversation ({severity}).",
                "screen",
            ),
        ),
    ),
    setting_domains=("inbox_operations",),
    settings_groups=(SettingsGroup("inbox_operations", _WAITING, order=59),),
    settings_pages=(
        SettingsPageSpec(
            code="inbox_operations.waiting",
            title=_WAITING,
            group="inbox_operations",
            fields=tuple(
                SettingsField("inbox_operations", spec.key, widget, section="waiting")
                for spec, widget in zip(
                    (*SPECS, OFFLINE_GRACE),
                    ("number", "number", "number", "switch", "text", "number"),
                    strict=True,
                )
            ),
            sections=(SettingsSection("waiting", _WAITING),),
            read="inbox_operations.queue.manage",
            manage="inbox_operations.queue.manage",
        ),
    ),
    permissions=(
        *core.permissions,
        *(
            PermissionSpec(
                code, description, default_roles=("agent", "supervisor", "admin")
            )
            for code, description in (
                ("inbox_operations.held.read", "See who holds which conversation."),
                ("inbox_operations.escalation.read", "See requests for help."),
            )
        ),
    ),
    words=core.words,
    audit_actions=core.audit_actions,
    outbox_event_types=core.outbox_event_types,
    jobs=(
        JobSpec(
            code="routing",
            handler="dotmac_inbox_operations.screens.due:route_job",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            min_interval_seconds=30,
            max_interval_seconds=3600,
            hard_limit_seconds=300,
            description="Put new conversations in their queue and give them out.",
        ),
        JobSpec(
            code="transfers",
            handler="dotmac_inbox_operations.screens.due:run_job",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            min_interval_seconds=30,
            max_interval_seconds=3600,
            hard_limit_seconds=300,
            description="Give back the transfers nobody answered in time.",
        ),
    ),
)

install()

__all__ = ["module"]

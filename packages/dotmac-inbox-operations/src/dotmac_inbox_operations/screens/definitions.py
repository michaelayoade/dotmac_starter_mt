"""The words of a team's queue, said beside its model."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    existing,
    flag,
    kept,
    kind,
    link,
    moment,
    none,
    removed_only,
    whole,
)
from dotmac_kernel.doctype import text as text_field

from dotmac_inbox_operations.contracts import (
    AssignmentStatus,
    MemberKind,
    PresenceState,
    TransferStatus,
)
from dotmac_inbox_operations.models import (
    ConversationAssignment,
    InboxAgentPresence,
    InboxEscalationRequest,
    InboxQueue,
    InboxQueueMember,
    InboxRoutingRule,
    InboxTransferRequest,
)

_ALL = Use.LIST | Use.CREATE | Use.CHANGE | Use.FILE

existing(
    InboxQueue,
    kind(
        "queue",
        "Team queue",
        read="inbox_operations.queue.read",
        change="inbox_operations.queue.manage",
        ends="active",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        plural="Team queues",
    ),
    forms=True,
    code=text_field("Code", 80, uses=Use.LIST | Use.CREATE | Use.FILE, fixed=True),
    name=text_field("Name", 160, uses=_ALL | Use.SEARCH | Use.PICK),
    active=flag("In use", True, uses=_ALL),
    closing_outcomes=text_field(
        "Outcomes asked at closing, separated by commas", 500, uses=_ALL
    ),
    closing_tag=flag("A label is asked at closing", False, uses=_ALL),
    closing_record=flag(
        "A ticket or lead is asked at closing (where tickets or sales are on)",
        False,
        uses=_ALL,
    ),
)
existing(
    InboxRoutingRule,
    kind(
        "routing_rule",
        "Routing rule",
        read="inbox_operations.routing.read",
        change="inbox_operations.routing.manage",
        ends="active",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="channel_code",
        plural="Routing rules",
        never_from_file=(
            "A handful of rules, set on their page. Nobody has a file of these."
        ),
    ),
    forms=True,  # written by `screens.work`
    queue_id=link("queue", "Team queue", uses=Use.LIST | Use.FILTER),
    channel_code=text_field("Channel", 80, uses=Use.LIST | Use.FILTER),
    priority=whole("Order", uses=Use.LIST | Use.CREATE | Use.CHANGE),
    active=flag("In use", True, uses=Use.LIST | Use.CHANGE),
)
existing(
    InboxQueueMember,
    kind(
        "queue_member",
        "Queue member",
        read="inbox_operations.membership.read",
        change="inbox_operations.queue.manage",
        ends=removed_only("when taken off the queue"),
        lifecycle=none("added and removed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="member_name",
        plural="Queue members",
        never_from_file=(
            "It gives access to a queue's conversations: added on the queue's page."
        ),
    ),
    forms=True,  # written by `screens.members`
    queue_id=link("queue", "Team queue", uses=Use.LIST | Use.FILTER),
    member_name=text_field("Member", 160, uses=Use.LIST | Use.SEARCH),
    member_kind=choice("Named as", MemberKind, uses=Use.LIST | Use.FILTER),
)
existing(
    InboxAgentPresence,
    kind(
        "availability",
        "Agent availability",
        read="inbox_operations.presence.self",
        change="inbox_operations.presence.self",
        ends=kept("Each person's latest choice; what it was is history."),
        lifecycle=none("the person's own choice"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="agent_reference",
        plural="Who is available",
        never_from_file=(
            "What a person says about themselves now. Nobody has a file of this."
        ),
    ),
    forms=True,  # written by `screens.work`
    agent_reference=text_field("Person", 160, uses=Use.LIST),
    state=choice("State", PresenceState, uses=Use.LIST | Use.FILTER),
    assignment_capacity=whole("Conversations at once", uses=Use.LIST | Use.CREATE),
    observed_at=moment("Said at", uses=Use.LIST),
)
existing(
    InboxTransferRequest,
    kind(
        "transfer",
        "Hand-over",
        read="inbox_operations.conversation.transfer",
        change="inbox_operations.conversation.transfer",
        ends=kept("Who had a conversation, and when."),
        lifecycle=none("its own commands settle it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reason",
        plural="Hand-overs",
        never_from_file=(
            "A hand-over is asked for on the conversation. Nobody has a file of these."
        ),
    ),
    forms=True,  # written by `screens.work`
    reason=text_field("Why", uses=Use.LIST),
    status=choice("State", TransferStatus, uses=Use.LIST | Use.FILTER),
    requested_at=moment("Asked at", uses=Use.LIST),
    expires_at=moment("Answer by", uses=Use.LIST),
)

existing(
    ConversationAssignment,
    kind(
        "held",
        "Held conversation",
        read="inbox_operations.held.read",
        change="inbox_operations.conversation.claim",
        ends=kept("Who held a conversation, and since when."),
        lifecycle=none("its own commands settle it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="conversation_reference",
        never_from_file=(
            "A conversation is held on its page. Nobody has a file of these."
        ),
    ),
    forms=True,  # written by `screens.work`
    conversation_reference=text_field("Conversation", 180, uses=Use.LIST | Use.FILTER),
    agent_reference=text_field("Person", 160, uses=Use.LIST),
    status=choice("State", AssignmentStatus, uses=Use.LIST | Use.FILTER),
    assigned_at=moment("Since", uses=Use.LIST),
)
existing(
    InboxEscalationRequest,
    kind(
        "escalation",
        "Request for help",
        read="inbox_operations.escalation.read",
        change="inbox_operations.conversation.escalate",
        ends=kept("That somebody asked for it."),
        lifecycle=none("it is evidence that somebody asked"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reason",
        plural="Requests for help",
        never_from_file=(
            "Help is asked for on the conversation. Nobody has a file of these."
        ),
    ),
    forms=True,  # written by `screens.work`
    conversation_reference=text_field("Conversation", 180, uses=Use.LIST | Use.FILTER),
    reason=text_field("Why", uses=Use.LIST),
    severity=text_field("How urgent", 40, uses=Use.LIST | Use.FILTER),
    requested_at=moment("Asked at", uses=Use.LIST),
)

"""The definitions of inbox operations's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    text,
)

from dotmac_inbox_operations.models import InboxOfflineDisposition, InboxPresenceEvent

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(InboxOfflineDisposition)
existing(
    InboxOfflineDisposition,
    kind(
        "offline_disposition",
        "Held conversation",
        read="inbox_operations.presence.manage",
        change="inbox_operations.presence.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="conversation_reference",
        ends=kept("Who was away, and what was " "done."),
        made_by=("inbox_operations.presence.sign_off",),
    ),
    conversation_reference=text("Conversation reference", 180),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(InboxPresenceEvent)
existing(
    InboxPresenceEvent,
    kind(
        "presence_change",
        "Presence change",
        read="inbox_operations.presence.manage",
        change="inbox_operations.presence.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="agent_reference",
        ends=kept("Each change of presence, as it " "happened."),
        made_by=(
            "inbox_operations.presence.create",
            "inbox_operations.presence.sign_off",
        ),
    ),
    agent_reference=text("Agent reference", 160),
)

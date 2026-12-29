"""The definitions of ai operations's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    flag,
    kept,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_ai_operations.models import AIPolicy, AIQuestion

existing(
    AIPolicy,
    kind(
        "ai_policy",
        "Assistant policy",
        read="ai_operations.settings.read",
        change="ai_operations.settings.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        ends="active",
        made_note="Nothing makes one yet: that is stage 5 of the AI plan.",
    ),
    title=text("Title", 240, uses=Use.LIST | Use.SEARCH),
    active=flag("In use", True, uses=Use.LIST | Use.FILTER),
)


#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "ai_operations.question.read",
        "See question to the assistant records.",
        ("admin",),
    ),
    PermissionSpec(
        "ai_operations.question.change",
        "Change question to the assistant records.",
        ("admin",),
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(AIQuestion)
existing(
    AIQuestion,
    kind(
        "ai_question",
        "Question to the assistant",
        read="ai_operations.question.read",
        change="ai_operations.question.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="use",
        ends=kept("What was sent out, and by whom."),
        made_by=("dotmac_ai_operations.assistant:start",),
    ),
    use=text("Use", 20),
)

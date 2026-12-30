"""The definitions of template studio's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    removed_only,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_template_studio.models import (
    NoticeMessage,
    NoticeOptOut,
    NoticeRule,
    Template,
)

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "template_studio.message.read", "See notice sent records.", ("admin",)
    ),
    PermissionSpec(
        "template_studio.message.change", "Change notice sent records.", ("admin",)
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(NoticeMessage)
existing(
    NoticeMessage,
    kind(
        "notice_message",
        "Notice sent",
        read="template_studio.message.read",
        change="template_studio.message.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="notice_code",
        ends=kept("What was sent, and to whom."),
        made_by=("dotmac_template_studio.notice_service:raise_notice",),
    ),
    notice_code=text("Notice code", 80),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(NoticeOptOut)
existing(
    NoticeOptOut,
    kind(
        "notice_opt_out",
        "Notice opt-out",
        read="template_studio.notices.manage",
        change="template_studio.notices.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="notice_code",
        ends=removed_only("when the person turns the notice back on"),
        made_by=("dotmac_template_studio.notice_service:set_preferences",),
    ),
    notice_code=text("Notice code", 80),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(NoticeRule)
existing(
    NoticeRule,
    kind(
        "notice_rule",
        "Notice rule",
        read="template_studio.notices.manage",
        change="template_studio.notices.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="notice_code",
        ends=kept("The setting of a declared notice: switched, not removed."),
        made_by=("dotmac_template_studio.notice_service:save_rule",),
    ),
    notice_code=text("Notice code", 80),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(Template)
existing(
    Template,
    kind(
        "message_template",
        "Message template",
        read="template_studio.templates.read",
        change="template_studio.templates.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="is_active",
        made_by=(
            "template_studio.templates.new",
            "dotmac_template_studio.service:create_template",
        ),
    ),
    name=text("Name", 200),
)

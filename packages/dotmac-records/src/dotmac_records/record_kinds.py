"""The definitions of records's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    day,
    existing,
    kept,
    kind,
    moment,
    none,
    removed_only,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_records.models import (
    BinEntry,
    BinSetting,
    BinTypeSetting,
    CompanyNeed,
    DispositionBatch,
    LegalHoldCase,
    PickList,
    Record,
    RecordComment,
    RetentionScheduleVersion,
)

_HOLD = Use.LIST | Use.PAGE

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "records.schedule.read", "See retention schedule records.", ("admin",)
    ),
    PermissionSpec(
        "records.schedule.change", "Change retention schedule records.", ("admin",)
    ),
    PermissionSpec("records.record.read", "See managed record records.", ("admin",)),
    PermissionSpec(
        "records.record.change", "Change managed record records.", ("admin",)
    ),
    PermissionSpec("records.hold.read", "See legal hold records.", ("admin",)),
    PermissionSpec("records.hold.change", "Change legal hold records.", ("admin",)),
    PermissionSpec(
        "records.disposition.read", "See disposition batch records.", ("admin",)
    ),
    PermissionSpec(
        "records.disposition.change", "Change disposition batch records.", ("admin",)
    ),
    PermissionSpec("records.list.read", "See pick list records.", ("admin",)),
)

existing(
    RetentionScheduleVersion,
    kind(
        "retention_schedule",
        "Retention schedule",
        read="records.schedule.read",
        change="records.schedule.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="schedule_code",
        fixed="a published version is never changed",
        ends=kept("A published version stays; records are held under it."),
        made_by=("document_rendering.keeping",),
    ),
    schedule_code=text("Schedule code", 120),
)

existing(
    Record,
    kind(
        "managed_record",
        "Managed record",
        read="records.record.read",
        change="records.record.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="source_type",
        ends=kept("disposition ends a record; the row is its proof"),
        made_by=("document_rendering.keeping",),
    ),
    source_type=text("Source type", 160),
)

# No change history: it would show this to anyone who reads the history,
# with or without the right to read the record. It wasn't recorded before.
audited(
    record=False,
    private=(
        "case_code",
        "authority",
        "reason",
        "responsible_officer",
        "released_by",
        "release_reason",
    ),
)(LegalHoldCase)
existing(
    LegalHoldCase,
    kind(
        "legal_hold",
        "Legal hold",
        read="records.hold.read",
        change="records.hold.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="case_code",
        ends=kept("a hold is evidence, also once released"),
    ),
    case_code=text("Case code", 120, uses=_HOLD | Use.SEARCH),
    authority=text("Covers", uses=_HOLD),
    reason=text("Reason", uses=_HOLD),
    status=text("State", 32, uses=_HOLD | Use.FILTER),
    opened_at=moment("Placed", uses=_HOLD),
    review_at=moment("Review on", uses=_HOLD),
    released_at=moment("Lifted", uses=_HOLD),
    release_reason=text("Why lifted", uses=Use.PAGE),
)

existing(
    DispositionBatch,
    kind(
        "disposition_batch",
        "Disposition batch",
        read="records.disposition.read",
        change="records.disposition.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="content_digest",
        ends=kept("what was disposed of, and who approved it"),
        made_by=("document_rendering.keeping",),
    ),
    content_digest=text("Content digest", 71),
)

existing(
    PickList,
    kind(
        "pick_list",
        "Pick list",
        read="records.list.read",
        change="records.lists.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="retired_on",
        made_by=("dotmac_records.own_fields:add_list",),
    ),
    name=text("Name", 120),
    retired_on=day("Retired on"),
)


RIGHTS = (
    *RIGHTS,
    PermissionSpec("records.comment.read", "See comment records.", ("admin",)),
    PermissionSpec("records.comment.change", "Change comment records.", ("admin",)),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(BinEntry)
existing(
    BinEntry,
    kind(
        "bin_entry",
        "Deleted item",
        read="records.bin.read",
        change="records.bin.restore",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="record_type",
        ends=removed_only("when it is restored, or removed for good"),
        made_by=("dotmac_records.bin:delete_record",),
    ),
    record_type=text("Record type", 120),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(BinSetting)
existing(
    BinSetting,
    kind(
        "bin_setting",
        "Recycle bin setting",
        read="records.bin.read",
        change="records.bin.configure",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="removal_limit",
        ends=kept("One row of settings; changed, not removed."),
        made_by=("dotmac_records.bin:set_removal_limit",),
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(BinTypeSetting)
existing(
    BinTypeSetting,
    kind(
        "bin_type_setting",
        "Recycle bin rule",
        read="records.bin.read",
        change="records.bin.configure",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="record_type",
        ends=kept("The setting of a declared record type: changed only."),
        made_by=("dotmac_records.bin:set_type_setting",),
    ),
    record_type=text("Record type", 120),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(RecordComment)
existing(
    RecordComment,
    kind(
        "record_comment",
        "Comment",
        read="records.comment.read",
        change="records.comment.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="record_type",
        ends=removed_only("with its record, when that is removed for good"),
        made_by=("dotmac_records.comments:_add",),
    ),
    record_type=text("Record type", 120),
)

# A need a company adds. Its own screen writes it and its own audit line says
# so; no change history here.
audited(record=False)(CompanyNeed)
existing(
    CompanyNeed,
    kind(
        "company_need",
        "Needed field",
        read="records.needs.configure",
        change="records.needs.configure",
        lifecycle=none("on or off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="record_type",
        screen_only="Its own screen writes it.",
        ends=kept("Switched off, never removed."),
        made_by=("dotmac_records.company_needs:add",),
    ),
    record_type=text("Kind of record", 120),
)

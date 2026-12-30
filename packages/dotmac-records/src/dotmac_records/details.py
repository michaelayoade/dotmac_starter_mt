"""Details and evidence of records: each is seen through its parent with the
parent's rights, so that its links say who reads, writes and sees. No list,
page or export comes with it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited, declaration_of
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Kept,
    Lifecycle,
    existing,
    kept,
    kind,
    link,
    removed_only,
)

from dotmac_records.models import (
    DispositionItem,
    LegalHoldTarget,
    PickValue,
    RecordCommentRevision,
    RecordEvent,
    RecordField,
    RecordTriggerObservation,
)


def _part(
    model: type,
    code: str,
    name: str,
    read: str,
    change: str,
    title: str,
    column: str = "",
    parent: str = "",
    said: str = "",
    ends: str | Kept = "",
    made_by: tuple[str, ...] = (),
) -> None:
    """``column``: the key to the parent; without one, a record of its own."""
    # no change history: nothing was recorded before, and none is added here
    if declaration_of(model.__table__) is None:  # type: ignore[attr-defined]
        audited(record=False)(model)
    existing(
        model,
        kind(
            code,
            name,
            read=read,
            change=change,
            lifecycle=Lifecycle(),
            sees=THROUGH_PARENT if column else EVERYONE_WITH_THE_RIGHT,
            parent=column,
            title=title,
            ends=ends,
            made_by=made_by,
        ),
        **({column: link(parent, said)} if column else {}),
    )


_part(
    RecordEvent,
    "record_event_line",
    "Record event",
    "records.record.read",
    "records.record.change",
    "event_type",
    "record_id",
    "managed_record",
    "Record",
    ends=kept("Part of a record's history."),
    made_by=(
        "records.hold.place",
        "records.hold.lift",
        "document_rendering.keeping",
        "document_rendering_keeping.confirm_removed_papers",
    ),
)
_part(
    RecordTriggerObservation,
    "record_trigger_observation",
    "Trigger report",
    "records.record.read",
    "records.record.change",
    "event_type",
    "record_id",
    "managed_record",
    "Record",
    ends=kept("What started a record's retention."),
    made_by=("document_rendering.keeping",),
)
_part(
    DispositionItem,
    "disposition_item",
    "Disposition item",
    "records.disposition.read",
    "records.disposition.change",
    "status",
    "batch_id",
    "disposition_batch",
    "Batch",
    ends=kept("What was disposed of, and how."),
    made_by=("document_rendering.keeping",),
)
_part(
    LegalHoldTarget,
    "legal_hold_target",
    "Held item",
    "records.hold.read",
    "records.hold.change",
    "target_kind",
    "case_id",
    "legal_hold",
    "Hold",
    ends=kept("What a hold covered."),
    made_by=("records.hold.place",),
)
_part(
    PickValue,
    "pick_value",
    "Choice",
    "records.list.read",
    "records.lists.change",
    "name",
    "list_id",
    "pick_list",
    "List",
    ends="active",
    made_by=("dotmac_records.own_fields:add_value",),
)
_part(
    RecordField,
    "record_field",
    "Own field",
    "records.list.read",
    "records.lists.change",
    "label",
    ends="active",
    made_by=("dotmac_records.own_fields:add_field",),
)
_part(
    RecordCommentRevision,
    "record_comment_revision",
    "Earlier wording",
    "records.comment.read",
    "records.comment.change",
    "id",
    "comment_id",
    "record_comment",
    "Comment",
    ends=removed_only("when its comment is removed"),
    made_by=("dotmac_records.comments:_change",),
)

"""The files list, from the definition: declared once, drawn by the shared
list pages.

It shows names, types, sizes and states, never contents: a file is downloaded
only through a record that holds it (`dotmac_files.access`). Removing a file
is done by the recycle bin where an application composes it
(`dotmac_files.bin`); without it the action is shown as unavailable.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.dataset_query import (
    computed,
    desc,
    equals,
    field,
    query_dataset,
)
from dotmac_kernel.datasets import OTHERS, ColumnType, Use, Viewer
from dotmac_kernel.lists import ActionField, ActionRefused
from dotmac_kernel.private_records import file_known
from dotmac_kernel.record_kind import action, record_kind
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_files.access import (
    PRIVATE_NAME,
    KeptReportStaysInside,
    _holds_for,
    mark_file_for,
    private_names,
    record_named,
)
from dotmac_files.contracts import FileState
from dotmac_files.kept import BAD_STATES, NONE_THERE, UNANSWERED, Round
from dotmac_files.links import active_links, linked_files
from dotmac_files.models import TenantFileLink, TenantStoredFile
from dotmac_files.restored import REFUSALS as PUT_BACK_REFUSALS
from dotmac_files.restored import put_back, record_put_back

REMOVE: Final = "files.files.remove"
SHARE: Final = "files.files.share"
FILE_REMOVAL_POINT: Final = "files.removal"
_READ: Final = "files.files.read"
EXPORT: Final = "files.files.export"
#: Check a stored file again, put it back or say it is lost; and say on the
#: health page that a storage is right. It opens no file.
LOOK_AFTER: Final = "files.files.look_after"

_KEPT = LocalizedText(
    "files.remove.kept",
    "This file cannot be removed: it is in use, held or already going",
)
_UNAVAILABLE = LocalizedText(
    "files.remove.unavailable", "Removing needs the recycle bin"
)


@dataclass(frozen=True)
class FileRemoval:
    """How a file is removed; the recycle bin's part of this module says."""

    #: ``(ctx, file_id) -> bool``: False when the file is kept.
    run: Callable[[Any, Any], bool]
    code: str = "recycle_bin"


def _removal() -> FileRemoval | None:
    found = [
        one
        for one in active_contributions(FILE_REMOVAL_POINT)
        if isinstance(one, FileRemoval)
    ]
    return found[0] if len(found) == 1 else None


def _can_be_removed(record: Mapping[str, Any]) -> bool:
    return _removal() is not None


def _remove(ctx: Any, file_id: Any, values: Mapping[str, Any]) -> None:
    removal = _removal()
    if removal is None:
        raise ActionRefused(_UNAVAILABLE)
    if not removal.run(ctx, file_id):
        raise ActionRefused(_KEPT)


_INSIDE: Final = LocalizedText(
    "files.share.kept_report", "A kept report is not shown outside."
)
_NO_RECORD: Final = LocalizedText("files.share.no_record", "No record holds this file")


def _share(ctx: Any, file_id: Any, values: Mapping[str, Any]) -> None:
    """Say on every record that holds the file who besides staff may see it
    there. Which records a person sees is the record's own rule."""
    scope = TenantScope(ctx.tenant_id)
    links = [
        link
        for link in active_links(ctx.db, scope=scope, file_id=file_id)
        if link.superseded_at is None
    ]
    if not links:
        raise ActionRefused(_NO_RECORD)
    who = str(values["who"])
    for link in links:
        try:
            mark_file_for(
                ctx.db,
                scope=scope,
                record_type=link.record_type,
                record_id=link.record_id,
                file_id=file_id,
                audiences=() if who == "nobody" else (who,),
                actor_id=ctx.actor_id,
            )
        except KeptReportStaysInside:
            raise ActionRefused(_INSIDE) from None


CHECKED_AGAIN_ACTION: Final = "files.file.checked_again"
LOST_ACTION: Final = "files.file.lost"

_NO_ANSWER: Final = LocalizedText(
    "files.check.no_answer", "The storage doesn't answer. Nothing was marked"
)
_NONE_THERE: Final = LocalizedText(
    "files.check.none_there",
    "No file known to be there is in the storage, so nothing was marked."
    " The daily check asks about it on the health page",
)
_GOING: Final = LocalizedText("files.check.going", "This file is being removed")
_NOT_LOST: Final = LocalizedText(
    "files.lost.not_lost", "This file isn't missing or damaged, or is already lost"
)


def _not_in_order(record: Mapping[str, Any]) -> bool:
    return str(record.get("state")) in BAD_STATES


def _not_said_lost(record: Mapping[str, Any]) -> bool:
    return _not_in_order(record) and not record.get("lost_at")


def _say(ctx: Any, action_code: str, file_id: Any, details: dict[str, object]) -> None:
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=action_code,
        entity_type="files.file",
        entity_id=str(file_id),
        details=details,
    )


def _try_again(ctx: Any, file_id: Any, values: Mapping[str, Any]) -> None:
    """The same check as the daily one, for this file, now."""
    round_ = Round.within(ctx.db, TenantScope(ctx.tenant_id))
    outcome = round_.look(UUID(str(file_id)))
    round_.finish()
    if outcome == UNANSWERED:
        raise ActionRefused(_NO_ANSWER)
    if outcome in (NONE_THERE, "waiting"):
        raise ActionRefused(_NONE_THERE)
    if outcome == "skipped":
        raise ActionRefused(_GOING)
    _say(ctx, CHECKED_AGAIN_ACTION, file_id, {"found": outcome})


def _say_lost(ctx: Any, file_id: Any, values: Mapping[str, Any]) -> None:
    """Nothing is deleted: the line leaves the warning, and a file that turns
    up is available again."""
    stored = ctx.db.scalar(
        select(TenantStoredFile)
        .where(
            TenantStoredFile.tenant_id == ctx.tenant_id,
            TenantStoredFile.id == UUID(str(file_id)),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if stored is None or stored.state not in BAD_STATES or stored.lost_at is not None:
        raise ActionRefused(_NOT_LOST)
    stored.lost_at = ctx.now
    stored.lost_by = UUID(ctx.actor_id)
    stored.lost_reason = str(values["why_lost"]).strip()[:500]
    ctx.db.flush()
    # the reason stays on the file's row: it goes when the file is removed
    _say(ctx, LOST_ACTION, file_id, {})


def _belongs(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The records that hold each file, named only to who may see the record."""
    holds = _holds_for(db, scope, viewer)
    links = db.execute(
        select(
            TenantFileLink.file_id,
            TenantFileLink.record_type,
            TenantFileLink.record_id,
        )
        .where(
            TenantFileLink.tenant_id == scope.tenant_id,
            TenantFileLink.file_id.in_(ids),
            TenantFileLink.released_at.is_(None),
        )
        .order_by(TenantFileLink.linked_at, TenantFileLink.id)
    ).all()
    named: dict[tuple[str, Any], str] = {}
    found: dict[Any, list[str]] = {}
    for file_id, record_type, record_id in links:
        key = (record_type, record_id)
        if key not in named:
            named[key] = record_named(
                db, scope, record_type, record_id, viewer.person_id, holds
            )
        if named[key] and named[key] not in found.setdefault(file_id, []):
            found[file_id].append(named[key])
    return {file_id: ", ".join(said) for file_id, said in found.items() if said}


def _put_back(ctx: Any, file_id: Any, values: Mapping[str, Any]) -> None:
    scope = TenantScope(ctx.tenant_id)
    found = put_back(ctx.db, scope, UUID(str(file_id)))
    record_put_back(ctx.db, scope, UUID(str(file_id)), ctx.actor_id, found)


_WHO: Final = ActionField(
    "who",
    LocalizedText("files.share.who", "Who besides staff may see it"),
    "select",
    required=True,
    options=(
        ("nobody", LocalizedText("files.share.nobody", "Nobody")),
        *(
            (name, LocalizedText(f"files.share.{name}", name.title()))
            for name in sorted(OTHERS)
        ),
    ),
)


_STATES = tuple(
    (
        str(state),
        LocalizedText(
            f"files.state.{state}", str(state).replace("_", " ").capitalize()
        ),
    )
    for state in FileState
)

_SHOWN = Use.LIST | Use.FILE


def _names(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    hidden = private_names(db, scope, ids, viewer)
    rows = db.execute(
        select(TenantStoredFile.id, TenantStoredFile.original_filename).where(
            TenantStoredFile.tenant_id == scope.tenant_id,
            TenantStoredFile.id.in_(ids),
        )
    ).all()
    return {
        file_id: PRIVATE_NAME if file_id in hidden else name for file_id, name in rows
    }


def _known(tenant_id: UUID, viewer: Viewer) -> Any:
    """Not the file of a private record this person may not know."""
    return file_known(tenant_id, viewer, TenantStoredFile.id, linked_files)


_FILE = query_dataset(
    code="files.file",
    label="Files",
    permission=_READ,
    model=TenantStoredFile,
    organisation=TenantStoredFile.tenant_id,
    key="id",
    every_reader_sees_all=True,
    known_only=_known,
    fields=(
        field("id", TenantStoredFile.id, "Id"),
        field(
            "type",
            TenantStoredFile.detected_media_type,
            "Type",
            label_id="stored_files.detected_media_type",
            uses=_SHOWN,
        ),
        field(
            "size",
            TenantStoredFile.size_bytes,
            "Size in bytes",
            label_id="stored_files.size_bytes",
            type=ColumnType.INTEGER,
            uses=_SHOWN,
        ),
        field(
            "state",
            TenantStoredFile.state,
            "State",
            label_id="stored_files.state",
            type=ColumnType.CHOICE,
            choices=_STATES,
            uses=_SHOWN | Use.FILTER,
        ),
        field(
            "use",
            TenantStoredFile.use_code,
            "Use",
            label_id="stored_files.use_code",
            uses=_SHOWN | Use.FILTER,
        ),
        field(
            "uploaded_at",
            TenantStoredFile.created_at,
            "Uploaded",
            label_id="stored_files.created_at",
            type=ColumnType.DATETIME,
            uses=_SHOWN | Use.SORT,
        ),
        field(
            "checked_at",
            TenantStoredFile.checked_at,
            "Checked",
            label_id="stored_files.checked_at",
            type=ColumnType.DATETIME,
            uses=_SHOWN,
        ),
        field(
            "not_found_since",
            TenantStoredFile.missing_observed_at,
            "Not found since",
            label_id="stored_files.not_found_since",
            type=ColumnType.DATETIME,
            uses=_SHOWN,
        ),
        field(
            "lost_at",
            TenantStoredFile.lost_at,
            "Said lost",
            label_id="stored_files.lost_at",
            type=ColumnType.DATETIME,
            uses=_SHOWN,
        ),
    ),
    # No search by name: it would find a private one by its words.
    computed=(
        computed(
            "name",
            "Name",
            _names,
            label_id="stored_files.original_filename",
            uses=_SHOWN,
            # what a search for a record by its title reads: never the name
            order=TenantStoredFile.id,
        ),
        computed(
            "belongs_to",
            "Belongs to",
            _belongs,
            label_id="stored_files.belongs_to",
            uses=_SHOWN,
        ),
    ),
    filters=(equals("state"), equals("use")),
    order=(desc("uploaded_at"),),
    title=("name",),
    period=TenantStoredFile.created_at,
    export_permission=EXPORT,
)

FILE_KIND: Final = record_kind(
    _FILE,
    name=LocalizedText("files.file", "File"),
    heading=LocalizedText("files.page.list", "Files"),
    address="/files",
    state=("state",),
    actions=(
        action(
            "try_again",
            LocalizedText("files.try_again", "Try again"),
            LOOK_AFTER,
            _try_again,
            confirm=LocalizedText(
                "files.try_again.confirm", "Read this file in the storage again now?"
            ),
            applies_to=_not_in_order,
            refusals=(_NO_ANSWER, _NONE_THERE, _GOING),
        ),
        action(
            "put_back",
            LocalizedText("files.put_back", "Put back"),
            LOOK_AFTER,
            _put_back,
            confirm=LocalizedText(
                "files.put_back.confirm",
                "Write this file back from the restored copy?",
            ),
            applies_to=_not_in_order,
            refusals=PUT_BACK_REFUSALS,
        ),
        action(
            "lost",
            LocalizedText("files.lost", "It's lost"),
            LOOK_AFTER,
            _say_lost,
            ask=(
                # A fact kept on the file, emptied when it is removed: not the
                # kind's reason, which goes to the history and stays there.
                ActionField(
                    "why_lost",
                    LocalizedText("files.lost.reason", "Why it is lost"),
                    "textarea",
                    required=True,
                    max_length=500,
                ),
            ),
            applies_to=_not_said_lost,
            refusals=(_NOT_LOST,),
        ),
        action(
            "remove",
            LocalizedText("files.remove", "Remove"),
            REMOVE,
            _remove,
            confirm=LocalizedText(
                "files.remove.confirm", "The file moves to the recycle bin"
            ),
            applies_to=_can_be_removed,
            unavailable=_UNAVAILABLE,
            refusals=(_KEPT, _UNAVAILABLE),
            tone="negative",
        ),
        action(
            "share",
            LocalizedText("files.share", "Share"),
            SHARE,
            _share,
            ask=(_WHO,),
            refusals=(_NO_RECORD, _INSIDE),
        ),
    ),
    # removing a file also asks the bin's right
    asks_rights=rights_where_installed("records.bin.delete", LOOK_AFTER),
)

__all__ = [
    "EXPORT",
    "FILE_KIND",
    "FILE_REMOVAL_POINT",
    "LOOK_AFTER",
    "REMOVE",
    "SHARE",
    "FileRemoval",
]

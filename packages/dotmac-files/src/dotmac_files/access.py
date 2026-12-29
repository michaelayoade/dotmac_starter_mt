"""Whoever may see a record may see its files, and nobody else.

The module that owns a kind of record contributes a ``RecordFiles`` to the
``files.record_access`` point (and lists ``files`` in its dependencies). Files
then answers for one person, one record and one file. A record type nobody
declared has files nobody can download.

Anyone but staff sees a file only through a record that is shown to their
audience, and only where the file is marked for that audience on that record.
Unmarked is closed.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    held_by,
)
from dotmac_kernel.dataset_query import (
    QueryRefused,
    _ids_seen,
    record_shown,
    still_given,
)
from dotmac_kernel.datasets import OTHERS, OWN, STAFF, Viewer
from dotmac_kernel.declared_names import RIGHT, wrong_names
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.doctype_resource import loaded_resources, shown_resources
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.record_files import closes_marks
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_files.contracts import UnknownFileUse
from dotmac_files.links import _record_rows
from dotmac_files.models import TenantFileLink
from dotmac_files.own import KEPT_FILES, OWN_FILES, RECEIVED_FILES, STAFF_FILES
from dotmac_files.service import active_links, get_file
from dotmac_files.uses import get_file_use

RECORD_FILES_POINT: Final = "files.record_access"
DOWNLOADED_ACTION: Final = "files.file.downloaded"
SHARED_ACTION: Final = "files.file.shared"
#: What stands for a name its reader may not see.
PRIVATE_NAME: Final = "private file"


@dataclass(frozen=True)
class RecordFiles:
    """One kind of record's answer to "may this person see this record?"."""

    record_type: str
    #: ``(db, *, scope, person_id, holds, record_id) -> bool``; ``holds`` says
    #: whether the person has a permission.
    may_see: Callable[..., bool]


def _checks(record_type: str, *, held: bool) -> list[Callable[..., bool]]:
    return [
        one.may_see
        for one in active_contributions(RECORD_FILES_POINT)
        if isinstance(one, RecordFiles)
        and one.record_type == record_type
        and bool(held_by(RECORD_FILES_POINT, one)) is held
    ]


def _held_refuses(record_type: str, db: Session, **asked: Any) -> bool:
    """A switched-off owner is still asked, and only ever to say no: what is
    refused without it stays refused."""
    try:
        # a savepoint: a question that fails leaves the page's save usable
        with db.begin_nested():
            return not all(
                check(db, **asked) for check in _checks(record_type, held=True)
            )
    except Exception:
        return True


def _record_check(record_type: str) -> Callable[..., bool] | None:
    found = _checks(record_type, held=False)
    # Two answers for one record type would be a guess; refuse instead.
    return found[0] if len(found) == 1 else None


def _may_see_record(
    record_type: str,
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID,
    holds: Callable[[str], bool],
    record_id: UUID,
) -> bool:
    """For a file staff added on a record's page, where the module says nothing
    of its own: the kind takes files, the person reads it and sees the record."""
    for item in loaded_resources():
        kind = item.model.__kind__
        takes = kind.files is not None or any(s.attaches for s in kind.shown)
        if item.code != record_type or not takes or not holds(kind.read):
            continue
        model: Any = item.model
        viewer = Viewer(person_id, holds, STAFF, db=db)
        seen = _ids_seen(kind.code, scope, viewer)
        return seen is not None and bool(
            db.scalar(
                select(model.id).where(
                    model.tenant_id == scope.tenant_id,
                    model.id == record_id,
                    *(model.id.in_(ids) for ids in seen),
                )
            )
        )
    return False


def record_named(
    db: Session,
    scope: TenantScope,
    record_type: str,
    record_id: UUID,
    person_id: UUID,
    holds: Callable[[str], bool],
) -> str:
    """The kind and title of a record that holds a file, for a person who may
    see that record; "" otherwise, and for a kind with no record page."""
    for item in loaded_resources():
        if item.code != record_type:
            continue
        kind = item.model.__kind__
        if not holds(kind.read) or not may_list_files(
            db,
            scope=scope,
            record_type=record_type,
            record_id=record_id,
            person_id=person_id,
            holds=holds,
        ):
            return ""
        seen = _ids_seen(kind.code, scope, Viewer(person_id, holds, STAFF, db=db))
        if seen is None:
            return ""
        model: Any = item.model
        row = db.execute(
            select(getattr(model, kind.title, model.id)).where(
                model.tenant_id == scope.tenant_id,
                model.id == record_id,
                *(model.id.in_(ids) for ids in seen),
            )
        ).first()
        if row is None:
            return ""
        return f"{kind.name}: {row[0]}"
    return ""


def _lacks_file_rights(
    record_type: str,
    db: Session,
    tenant_id: UUID,
    record_id: UUID,
    holds: Callable[[str], bool],
) -> bool:
    """A record whose files hold more than the record says (``file_rights``)."""
    for item in loaded_resources():
        asked = getattr(item, "file_rights", None)
        if item.code == record_type and asked is not None:
            rights = tuple(asked(db, tenant_id, record_id))
            if wrong := wrong_names(RIGHT, rights):
                # it would refuse every reader and say nothing
                raise ContributionError(f"file rights of {record_type}: {wrong[0]}")
            return not all(holds(right) for right in rights)
    return False


def may_list_files(
    db: Session,
    *,
    scope: TenantScope,
    record_type: str,
    record_id: UUID,
    person_id: UUID,
    holds: Callable[[str], bool],
) -> bool:
    """Whether the names of a record's files may be shown: where the module that
    owns the kind says who reads them, it decides this too."""
    asked: dict[str, Any] = {
        "scope": scope,
        "person_id": person_id,
        "holds": holds,
        "record_id": record_id,
    }
    if _lacks_file_rights(record_type, db, scope.tenant_id, record_id, holds):
        return False
    if _held_refuses(record_type, db, **asked):
        return False
    check = _record_check(record_type)
    return check is None or bool(check(db, **asked))


def may_see_file(
    db: Session,
    *,
    scope: TenantScope,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
    person_id: UUID,
    holds: Callable[[str], bool],
) -> bool:
    """Whether the person may see this file through this record.

    The record must hold the file (now or as an earlier version), its owner
    must say the person may see the record, and whatever the file's use asks
    on top must be met.
    """
    if not any(
        link.record_type == record_type and link.record_id == record_id
        for link in active_links(db, scope=scope, file_id=file_id)
    ):
        return False
    if _lacks_file_rights(record_type, db, scope.tenant_id, record_id, holds):
        return False
    use_code = get_file(db, scope=scope, file_id=file_id).use_code
    check = _record_check(record_type)
    if check is None and use_code in (
        STAFF_FILES.use.code,
        OWN_FILES.use.code,
        KEPT_FILES.use.code,
        RECEIVED_FILES.use.code,
    ):
        check = partial(_may_see_record, record_type)
    if check is None:
        return False
    if use_code is not None:
        try:
            use = get_file_use(use_code)
        except UnknownFileUse:
            return False
        if use.download_permission is not None and not holds(use.download_permission):
            return False
        if use.download_check is not None and not use.download_check(
            db, scope=scope, person_id=person_id, holds=holds, file_id=file_id
        ):
            return False
    if not check(
        db, scope=scope, person_id=person_id, holds=holds, record_id=record_id
    ):
        return False
    if _held_refuses(
        record_type,
        db,
        scope=scope,
        person_id=person_id,
        holds=holds,
        record_id=record_id,
    ):
        return False
    # The file shows the record's content: written like a read of the record.
    for item in loaded_resources():
        if item.code == record_type:
            viewer = Viewer(person_id, holds, STAFF, db=db)
            try:
                record_shown(db, scope, viewer, item.model.__kind__.code, [record_id])
            except QueryRefused:
                return False
    return True


def _with_file_rights(record_type: str) -> bool:
    return any(
        item.code == record_type and getattr(item, "file_rights", None) is not None
        for item in loaded_resources()
    )


def private_names(
    db: Session, scope: TenantScope, file_ids: Sequence[UUID], viewer: Viewer
) -> set[UUID]:
    """Those of ``file_ids`` whose name this person is not shown, in a list of
    all files: a record that holds or held one asks more than the list does, and
    says no. A super administrator passes every right asked."""
    asked: dict[tuple[str, UUID], bool] = {}
    hidden: set[UUID] = set()
    links = db.execute(
        select(
            TenantFileLink.file_id,
            TenantFileLink.record_type,
            TenantFileLink.record_id,
        ).where(
            TenantFileLink.tenant_id == scope.tenant_id,
            TenantFileLink.file_id.in_(file_ids),
        )
    ).all()
    for file_id, record_type, record_id in links:
        further = _with_file_rights(record_type)
        if not (
            further
            or _checks(record_type, held=False)
            or _checks(record_type, held=True)
        ):
            continue
        key = (record_type, record_id)
        if key not in asked:
            said: dict[str, Any] = {
                "scope": scope,
                "record_id": record_id,
                "person_id": viewer.person_id,
                "holds": _holds_for(db, scope, viewer),
            }
            may = may_list_files(db, record_type=record_type, **said)
            # the further rights alone don't say the person sees the record
            if may and further and _record_check(record_type) is None:
                may = _may_see_record(record_type, db, **said)
            asked[key] = may
        if not asked[key]:
            hidden.add(file_id)
    return hidden


def _holds_for(
    db: Session, scope: TenantScope, viewer: Viewer
) -> Callable[[str], bool]:
    """A list carries only its own rights; a record's rule may ask another."""

    def holds(code: str) -> bool:
        if viewer.holds(code):
            return True
        tenant = db.get(Tenant, scope.tenant_id)
        party = db.get(Party, viewer.person_id)
        if tenant is None or party is None:
            return False
        try:
            return authorize_party(db, tenant=tenant, party=party, code=code)
        except UndeclaredPermissionError:
            return False

    return holds


class KeptReportStaysInside(ValueError):
    """A report kept on a record can hold cost: nobody outside sees it."""


def mark_file_for(
    db: Session,
    *,
    scope: TenantScope,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
    audiences: Collection[str],
    actor_id: str = "",
) -> None:
    """Say which audiences besides staff may see this file through this record;
    none closes it again. The caller has asked the right to change the record."""
    if unknown := sorted(set(audiences) - OTHERS):
        raise ValueError(f"no audience {unknown}")
    link = _current_link(db, scope, record_type, record_id, file_id)
    if link is None:
        raise LookupError("The record does not hold this file.")
    # closing is always allowed
    if audiences and get_file(db, scope=scope, file_id=file_id).use_code == (
        KEPT_FILES.use.code
    ):
        raise KeptReportStaysInside("A kept report is not shown outside.")
    marked = " ".join(sorted(set(audiences))) or None
    if marked == link.marked_for:
        return
    before, link.marked_for = link.marked_for, marked
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_type="user" if actor_id else "system",
        actor_id=actor_id or None,
        action=SHARED_ACTION,
        entity_type="files.file",
        entity_id=str(file_id),
        details={
            "record_type": record_type,
            "record_id": str(record_id),
            "from": before or "",
            "to": marked or "",
        },
    )
    db.flush()


def _close_marks(
    db: Session,
    tenant_id: UUID,
    record_type: str,
    record_ids: Sequence[UUID],
    audience: str,
    actor_id: str,
) -> None:
    scope = TenantScope(tenant_id)
    for record_id in record_ids:
        # the links themselves: the view a reader is given carries no mark
        for link, _ in _record_rows(
            db, scope=scope, record_type=record_type, record_id=record_id
        ):
            if link.superseded_at is not None:
                continue
            marked = (link.marked_for or "").split()
            if audience in marked:
                mark_file_for(
                    db,
                    scope=scope,
                    record_type=record_type,
                    record_id=record_id,
                    file_id=link.file_id,
                    audiences=set(marked) - {audience},
                    actor_id=actor_id,
                )


closes_marks("files", _close_marks)


def may_see_file_as(
    ctx: ListContext, *, record_type: str, record_id: UUID, file_id: UUID
) -> bool:
    """Whether someone who is not staff may see this file through this record.

    ``record_type`` is the kind's full name. The record is read by the data's
    own audience rule, so only an own one is found. A file whose use asks a
    right or a check of its own stays staff's.
    """
    if ctx.audience != OWN and ctx.audience not in OTHERS:
        return False
    scope = TenantScope(ctx.tenant_id)
    link = _current_link(ctx.db, scope, record_type, record_id, file_id)
    if link is None:
        return False
    use_code = get_file(ctx.db, scope=scope, file_id=file_id).use_code
    # what they added themselves; for an outsider also what is marked for them
    added = str(link.linked_by) == ctx.actor_id
    if not (
        added
        if ctx.audience == OWN
        else (added and use_code == OWN_FILES.use.code)
        or ctx.audience in (link.marked_for or "").split()
    ):
        return False
    if use_code is not None:
        try:
            use = get_file_use(use_code)
        except UnknownFileUse:
            return False
        if use.download_permission is not None or use.download_check is not None:
            return False
    resource = next(
        (item for item in shown_resources(ctx.audience) if item.code == record_type),
        None,
    )
    if resource is None:
        return False
    # what was marked for them may close with its record; their own stays
    if not added and not still_given(
        ctx.db, ctx.tenant_id, resource.model, ctx.audience, "files", record_id
    ):
        return False
    return resource.record.loader(ctx, str(record_id)) is not None


def _current_link(
    db: Session,
    scope: TenantScope,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
) -> Any:
    """The link now in use: not let go and not replaced."""
    return next(
        (
            link
            for link in active_links(db, scope=scope, file_id=file_id)
            if link.record_type == record_type
            and link.record_id == record_id
            and link.superseded_at is None
        ),
        None,
    )


def own_added(
    db: Session,
    scope: TenantScope,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
) -> bool:
    """A file the record's own people added, still in use on it."""
    if _current_link(db, scope, record_type, record_id, file_id) is None:
        return False
    return get_file(db, scope=scope, file_id=file_id).use_code == OWN_FILES.use.code


def record_download(
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID | None,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
    size_bytes: int,
    party_id: UUID | None = None,
) -> None:
    """Say in the trail who took a copy of a file, and through which record."""
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_party_id=party_id,
        # nobody signed in: taken from a public page
        actor_type="system" if person_id is None else "user",
        actor_id=None if person_id is None else str(person_id),
        action=DOWNLOADED_ACTION,
        entity_type="files.file",
        entity_id=str(file_id),
        details={
            "size_bytes": size_bytes,
            "record_type": record_type,
            "record_id": str(record_id),
        },
    )


__all__ = [
    "DOWNLOADED_ACTION",
    "PRIVATE_NAME",
    "private_names",
    "RECORD_FILES_POINT",
    "SHARED_ACTION",
    "RecordFiles",
    "mark_file_for",
    "may_list_files",
    "may_see_file",
    "may_see_file_as",
    "record_download",
]

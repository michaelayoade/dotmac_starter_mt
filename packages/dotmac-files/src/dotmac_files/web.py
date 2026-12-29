"""The files routes: the list, and download of a record's file, also by its
direct address.

The list is declared in ``lists`` and served by the kernel's list slot. The
download is a thin adapter: ``access.may_see_file`` decides. Everything not
allowed is answered "not found", so an address says nothing about what exists.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from urllib.parse import quote

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.keeping_times import SET_RIGHT
from dotmac_kernel.lists import ListContext, list_slot
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.person_picture import PersonPictureRoad, install_person_picture
from dotmac_kernel.record_files import RecordFilesRoad, install_record_files
from dotmac_kernel.web_deps import require_web_party, safe_next_url
from dotmac_kernel.web_surfaces import qualified_route_name
from fastapi import APIRouter, Depends, Request
from fastapi.responses import (
    HTMLResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData, UploadFile
from starlette.routing import NoMatchFound

from dotmac_files import own, pictures
from dotmac_files.access import (
    mark_file_for,
    may_list_files,
    may_see_file,
    may_see_file_as,
    own_added,
    record_download,
)
from dotmac_files.cleanup import StorageNotInstalled, installed_provider
from dotmac_files.contracts import (
    FileState,
    ForeignScopeFile,
    Found,
    IntegrityMismatch,
    StaleObjectRef,
    StoredFileNotFound,
)
from dotmac_files.keeping import TIMES_LIST
from dotmac_files.links import list_file_links, list_file_versions
from dotmac_files.lists import FILE_KIND
from dotmac_files.models import TenantFileLink, TenantStoredFile
from dotmac_files.physical import examine_object, open_checked
from dotmac_files.providers import ReadableObject, StorageError
from dotmac_files.service import (
    download_target,
    get_file,
    reconciliation_target,
    record_check,
)

router = APIRouter(tags=["web"])
FILE_KIND.list_slot(router)
list_slot(
    router,
    TIMES_LIST.code,
    name=TIMES_LIST.route,
    path="/file-keeping-times",
    permission=SET_RIGHT,
)

_CHUNK = 65_536

#: Said at a file whose stored bytes aren't there, to who may see the file.
NOT_IN_STORAGE = "This file isn't in the storage any more."
#: Said instead to anyone but staff: nothing about the storage.
NOT_AVAILABLE_NOW = "This file is not available now."
#: A file the storage has lost. It is not one removed on purpose.
_NOT_HERE_STATES = frozenset({FileState.MISSING, FileState.DAMAGED})
_SAID_AT = {
    FileState.MISSING: NOT_IN_STORAGE,
    FileState.DAMAGED: "The stored copy of this file is damaged.",
}


def _words(said: str, status: int) -> Response:
    return Response(
        said,
        status_code=status,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


def _chunks(content: ReadableObject) -> Iterator[bytes]:
    try:
        while chunk := content.read(_CHUNK):
            yield chunk
    finally:
        content.close()


def _name_on_record(
    db: Session,
    scope: TenantScope,
    record_type: str,
    record_id: uuid.UUID,
    file_id: uuid.UUID,
) -> str:
    """The record's own name for this file, current or earlier version."""
    for current in list_file_links(
        db, scope=scope, record_type=record_type, record_id=record_id
    ):
        for version in list_file_versions(
            db,
            scope=scope,
            record_type=record_type,
            record_id=record_id,
            file_id=current.file_id,
        ):
            if version.file_id == file_id:
                return version.original_filename
    return ""


@router.get(
    "/files/of/{record_type}/{record_id}/{file_id}",
    name="download",
    response_model=None,
)
def files_download(
    record_type: str,
    record_id: uuid.UUID,
    file_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> Response:
    scope = TenantScope(tenant.id)

    def holds(code: str) -> bool:
        try:
            return authorize_party(db, tenant=tenant, party=party, code=code)
        except UndeclaredPermissionError:
            return False

    try:
        allowed = may_see_file(
            db,
            scope=scope,
            record_type=record_type,
            record_id=record_id,
            file_id=file_id,
            person_id=party.id,
            holds=holds,
        )
        if not allowed:
            return Response(status_code=404)
    except StoredFileNotFound:
        return Response(status_code=404)
    return _hand_over(
        db,
        scope,
        record_type,
        record_id,
        file_id,
        person_id=party.id,
        party_id=party.id if isinstance(party, Party) else None,
        staff=True,
    )


def _back_again(db: Session, scope: TenantScope, file_id: uuid.UUID) -> str:
    """The state of a marked file after one more full read. Only a good answer
    changes anything."""
    target = reconciliation_target(db, scope=scope, file_id=file_id)
    try:
        found = examine_object(
            installed_provider(target.provider_code), scope=scope, target=target
        )
        if found is Found.GOOD:
            return record_check(db, target=target, found=found, now=datetime.now(UTC))
    except (StorageError, StorageNotInstalled, StaleObjectRef):
        pass
    return target.state


def _hand_over(
    db: Session,
    scope: TenantScope,
    record_type: str,
    record_id: uuid.UUID,
    file_id: uuid.UUID,
    *,
    person_id: uuid.UUID | None,
    party_id: uuid.UUID | None,
    staff: bool,
) -> Response:
    """The bytes of an allowed file, as a download, and who took it. The caller
    has asked the right to this file."""
    try:
        state = get_file(db, scope=scope, file_id=file_id).state
        if state in _NOT_HERE_STATES:
            # a mark never locks out a file that is there: looked at first
            state = _back_again(db, scope, file_id)
        if state in _NOT_HERE_STATES:
            said = _SAID_AT[FileState(state)] if staff else NOT_AVAILABLE_NOW
            return _words(said, 409)
        if state != FileState.AVAILABLE:
            return Response(status_code=409)
        target = download_target(db, scope=scope, file_id=file_id)
    except StoredFileNotFound:
        return Response(status_code=404)
    try:
        content = open_checked(
            installed_provider(target.provider_code), scope=scope, target=target
        )
    except (IntegrityMismatch, ForeignScopeFile):
        return Response(status_code=409)
    except (StorageError, StorageNotInstalled):
        return Response(status_code=503)
    # Committed before the first byte leaves (the kernel's request session).
    record_download(
        db,
        scope=scope,
        person_id=person_id,
        party_id=party_id,
        record_type=record_type,
        record_id=record_id,
        file_id=file_id,
        size_bytes=target.size_bytes,
    )
    name = _name_on_record(db, scope, record_type, record_id, file_id) or str(file_id)
    return StreamingResponse(
        _chunks(content),
        media_type=target.detected_media_type,
        headers={
            # Always a download, never shown by the browser: SVG, HTML, sound
            # and video included.
            "Content-Disposition": (
                f"attachment; filename*=UTF-8''{quote(name, safe='')}"
            ),
            "Content-Length": str(target.size_bytes),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "no-store",
        },
    )


def _their_files(
    ctx: ListContext, record_type: str, record_id: uuid.UUID
) -> list[tuple[uuid.UUID, str]]:
    scope = TenantScope(ctx.tenant_id)
    found = []
    for link in list_file_links(
        ctx.db, scope=scope, record_type=record_type, record_id=record_id
    ):
        if may_see_file_as(
            ctx, record_type=record_type, record_id=record_id, file_id=link.file_id
        ):
            name = _name_on_record(ctx.db, scope, record_type, record_id, link.file_id)
            found.append((link.file_id, name or str(link.file_id)))
    return found


def _their_download(
    ctx: ListContext, record_type: str, record_id: uuid.UUID, file_id: uuid.UUID
) -> Response:
    try:
        allowed = may_see_file_as(
            ctx, record_type=record_type, record_id=record_id, file_id=file_id
        )
    except StoredFileNotFound:
        allowed = False
    if not allowed:
        return Response(status_code=404)
    return _hand_over(
        ctx.db,
        TenantScope(ctx.tenant_id),
        record_type,
        record_id,
        file_id,
        person_id=uuid.UUID(ctx.actor_id),
        party_id=None,
        staff=False,
    )


def _open_named(
    db: Session, tenant_id: uuid.UUID, record_type: str, record_id: uuid.UUID
) -> list[tuple[uuid.UUID, str]]:
    """What staff added to a record; the caller says anyone may read it."""
    scope = TenantScope(tenant_id)
    return [
        (
            file_id,
            _name_on_record(db, scope, record_type, record_id, file_id) or "file",
        )
        for file_id in own.added_by_staff(db, tenant_id, record_type, record_id)
    ]


def _open_download(
    db: Session,
    tenant_id: uuid.UUID,
    record_type: str,
    record_id: uuid.UUID,
    file_id: uuid.UUID,
) -> Response:
    if file_id not in own.added_by_staff(db, tenant_id, record_type, record_id):
        return Response(status_code=404)
    return _hand_over(
        db,
        TenantScope(tenant_id),
        record_type,
        record_id,
        file_id,
        person_id=None,
        party_id=None,
        staff=False,
    )


def _checked_name(
    db: Session,
    tenant_id: uuid.UUID,
    record_type: str,
    record_id: uuid.UUID,
    file_id: uuid.UUID,
) -> str:
    """Only what the record's own people added and still hangs on it."""
    scope = TenantScope(tenant_id)
    if not own_added(db, scope, record_type, record_id, file_id):
        return ""
    return _name_on_record(db, scope, record_type, record_id, file_id) or "file"


def _checked_read(
    db: Session,
    tenant_id: uuid.UUID,
    record_type: str,
    record_id: uuid.UUID,
    file_id: uuid.UUID,
) -> tuple[str, str, bytes] | None:
    scope = TenantScope(tenant_id)
    name = _checked_name(db, tenant_id, record_type, record_id, file_id)
    if not name or get_file(db, scope=scope, file_id=file_id).state != (
        FileState.AVAILABLE
    ):
        return None
    target = download_target(db, scope=scope, file_id=file_id)
    try:
        content = open_checked(
            installed_provider(target.provider_code), scope=scope, target=target
        )
    except (
        IntegrityMismatch,
        ForeignScopeFile,
        StorageError,
        StorageNotInstalled,
    ):
        return None
    return name, target.detected_media_type, b"".join(_chunks(content))


def _sendable(
    db: Session, tenant_id: uuid.UUID, record_type: str, record_id: uuid.UUID
) -> list[tuple[uuid.UUID, str, int, str]]:
    """``(file id, name, size, sha256)`` of what staff and the record's own
    people added, for a list that sends it to another application."""
    scope = TenantScope(tenant_id)
    found = []
    for file_id in (
        link.file_id
        for link in list_file_links(
            db, scope=scope, record_type=record_type, record_id=record_id
        )
    ):
        stored = get_file(db, scope=scope, file_id=file_id)
        # A file the storage lost stays named: left out, the other side would
        # take it as removed or never there.
        kept = stored.state == FileState.AVAILABLE or stored.state in _NOT_HERE_STATES
        if not kept or stored.use_code not in (
            own.STAFF_FILES.use.code,
            own.OWN_FILES.use.code,
        ):
            continue
        name = _name_on_record(db, scope, record_type, record_id, file_id)
        ending = stored.detected_media_type.rsplit("/", 1)[-1]
        found.append(
            (
                file_id,
                name or f"file.{ending}",
                stored.size_bytes,
                stored.checksum_sha256.rsplit(":", 1)[-1],
            )
        )
    return sorted(found, key=lambda one: str(one[0]))


def _sent_read(
    db: Session,
    tenant_id: uuid.UUID,
    record_type: str,
    record_id: uuid.UUID,
    file_id: uuid.UUID,
) -> bytes | None:
    if all(
        one[0] != file_id for one in _sendable(db, tenant_id, record_type, record_id)
    ):
        return None
    scope = TenantScope(tenant_id)
    # "not available now": the publishing road answers that for no bytes
    if get_file(db, scope=scope, file_id=file_id).state != FileState.AVAILABLE:
        return None
    target = download_target(db, scope=scope, file_id=file_id)
    try:
        content = open_checked(
            installed_provider(target.provider_code), scope=scope, target=target
        )
    except (IntegrityMismatch, ForeignScopeFile, StorageError, StorageNotInstalled):
        return None
    return b"".join(_chunks(content))


def _holds(ctx: ListContext) -> Callable[[str], bool]:
    """A page's context carries the rights of the page; a module's own file rule
    may ask another, so the person is asked."""

    def holds(code: str) -> bool:
        if ctx.can(code):
            return True
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        if tenant is None or not isinstance(ctx.actor, Party):
            return False
        try:
            return authorize_party(ctx.db, tenant=tenant, party=ctx.actor, code=code)
        except UndeclaredPermissionError:
            return False

    return holds


def _count(
    db: Session, tenant_id: uuid.UUID, record_type: str, record_id: uuid.UUID
) -> int:
    return len(
        list_file_links(
            db,
            scope=TenantScope(tenant_id),
            record_type=record_type,
            record_id=record_id,
        )
    )


def _staff_named(
    ctx: ListContext, record_type: str, record_id: uuid.UUID
) -> list[tuple[uuid.UUID, str, bool]]:
    """No name is kept: the day, and the kind of file."""
    scope = TenantScope(ctx.tenant_id)
    if not may_list_files(
        ctx.db,
        scope=scope,
        record_type=record_type,
        record_id=record_id,
        person_id=uuid.UUID(ctx.actor_id),
        holds=_holds(ctx),
    ):
        return []
    found = []
    for file_id, at, staff in own.staff_links(ctx, record_type, record_id):
        name = _name_on_record(ctx.db, scope, record_type, record_id, file_id)
        found.append((file_id, f"{at:%Y-%m-%d %H:%M} {name or file_id}", staff))
    return found


def _marks(
    ctx: ListContext, record_type: str, record_id: uuid.UUID
) -> dict[uuid.UUID, frozenset[str]]:
    """The files added on the record's pages, and who each is shown to. A kept
    report is none of them: it can hold cost."""
    added = [i for i, _, _ in own.staff_links(ctx, record_type, record_id)]
    kept = set(
        ctx.db.scalars(
            select(TenantStoredFile.id).where(
                TenantStoredFile.tenant_id == ctx.tenant_id,
                TenantStoredFile.id.in_(added),
                TenantStoredFile.use_code == own.KEPT_FILES.use.code,
            )
        ).all()
    )
    added = [one for one in added if one not in kept]
    held = dict(
        ctx.db.execute(
            select(TenantFileLink.file_id, TenantFileLink.marked_for).where(
                TenantFileLink.tenant_id == ctx.tenant_id,
                TenantFileLink.record_type == record_type,
                TenantFileLink.record_id == record_id,
                TenantFileLink.released_at.is_(None),
                TenantFileLink.superseded_at.is_(None),
                TenantFileLink.file_id.in_(added),
            )
        ).all()
    )
    return {one: frozenset((held[one] or "").split()) for one in added if one in held}


def _mark(
    ctx: ListContext,
    record_type: str,
    record_id: uuid.UUID,
    file_id: uuid.UUID,
    audiences: frozenset[str],
) -> None:
    mark_file_for(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        record_type=record_type,
        record_id=record_id,
        file_id=file_id,
        audiences=audiences,
        actor_id=ctx.actor_id,
    )


def _not_here(
    ctx: ListContext, record_type: str, record_id: uuid.UUID
) -> dict[uuid.UUID, str]:
    """The words at each file of the record that the storage has lost, for the
    files this person may see."""
    scope = TenantScope(ctx.tenant_id)
    person = uuid.UUID(ctx.actor_id)
    found = {}
    for file_id, _, _ in own.staff_links(ctx, record_type, record_id):
        if get_file(
            ctx.db, scope=scope, file_id=file_id
        ).state in _NOT_HERE_STATES and may_see_file(
            ctx.db,
            scope=scope,
            record_type=record_type,
            record_id=record_id,
            file_id=file_id,
            person_id=person,
            holds=_holds(ctx),
        ):
            found[file_id] = _SAID_AT[
                FileState(get_file(ctx.db, scope=scope, file_id=file_id).state)
            ]
    return found


def _staff_download(
    ctx: ListContext, record_type: str, record_id: uuid.UUID, file_id: uuid.UUID
) -> Response:
    scope = TenantScope(ctx.tenant_id)
    person = uuid.UUID(ctx.actor_id)
    try:
        allowed = may_see_file(
            ctx.db,
            scope=scope,
            record_type=record_type,
            record_id=record_id,
            file_id=file_id,
            person_id=person,
            holds=_holds(ctx),
        )
    except StoredFileNotFound:
        allowed = False
    if not allowed:
        return Response(status_code=404)
    return _hand_over(
        ctx.db,
        scope,
        record_type,
        record_id,
        file_id,
        person_id=person,
        party_id=person,
        staff=True,
    )


_NOT_HERE = {"Cache-Control": "no-store"}


async def _form(request: Request) -> FormData:
    return await request.form()


def _address(request: Request, local: str, **params: object) -> str:
    """A route of this module, from any module's page on the same surface."""
    context = getattr(request.state, "surface_context", None)
    facet = getattr(context, "facet", "") or ""
    if not facet:
        return ""
    name = qualified_route_name(facet, "files", "staff", local)
    try:
        return str(request.url_for(name, **params).path)
    except NoMatchFound:
        return ""


def _back(request: Request, form: FormData) -> RedirectResponse:
    given = form.get("back")
    address = safe_next_url(given if isinstance(given, str) else None, default="/")
    return RedirectResponse(address, status_code=303)


def _picture(db: Session, tenant_id: uuid.UUID, party_id: uuid.UUID) -> Response:
    """Shown inside a page, for this one kind of file only: always a picture the
    program made, never a sent file."""
    found = pictures.read(db, tenant_id, party_id)
    if found is None:
        return Response(status_code=404, headers=_NOT_HERE)
    return Response(
        found.content,
        media_type="image/jpeg",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Content-Disposition": "inline",
            "Cache-Control": "private, max-age=86400",
        },
    )


@router.get("/files/photo/{party_id}", name="staff_photo", response_model=None)
def staff_photo(
    party_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> Response:
    return _picture(db, tenant.id, party_id)


@router.get("/files/my-photo", name="my_staff_photo", response_model=None)
def my_staff_photo(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> Response:
    """The piece beside the person's own name in the account menu. Without one
    the answer says nothing at all, so the icon there stays."""
    version = pictures.versions(db, tenant.id, [actor.id]).get(actor.id)
    address = _address(request, "staff_photo", party_id=actor.id)
    if not version or not address:
        return Response(status_code=204, headers=_NOT_HERE)
    return HTMLResponse(
        f'<img src="{address}?v={version}" alt="" width="24" height="24">',
        headers=_NOT_HERE,
    )


@router.post("/files/my-photo", name="my_staff_photo_give", response_model=None)
def give_staff_photo(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> Response:
    """Only ever the signed-in person's own: no person is read from the form."""
    sent = form.get("photo")
    if not isinstance(sent, UploadFile):
        return Response("Choose a picture.", status_code=400, headers=_NOT_HERE)
    try:
        content = sent.file.read(pictures.PHOTO_USE.max_bytes_ceiling + 1)
        pictures.give(db, tenant.id, actor.id, content)
    except ConflictError as refused:
        db.rollback()
        return Response(
            str(refused),
            status_code=400,
            media_type="text/plain; charset=utf-8",
            headers=_NOT_HERE,
        )
    return _back(request, form)


@router.post(
    "/files/my-photo/remove", name="my_staff_photo_remove", response_model=None
)
def remove_my_staff_photo(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> Response:
    pictures.remove(db, tenant.id, actor.id, actor.id)
    return _back(request, form)


@router.post(
    "/files/photo/{party_id}/remove", name="staff_photo_remove", response_model=None
)
def remove_staff_photo(
    party_id: uuid.UUID,
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(require_web_party),
) -> Response:
    """An administrator takes a picture away, and never sets one."""
    if not authorize_party(db, tenant=tenant, party=actor, code=pictures.REMOVE_RIGHT):
        return Response(status_code=404, headers=_NOT_HERE)
    pictures.remove(db, tenant.id, party_id, actor.id)
    return _back(request, form)


install_person_picture(
    PersonPictureRoad(
        offered=pictures.offered,
        versions=pictures.versions,
        address=_address,
        end=pictures.remove,
    )
)
install_record_files(
    RecordFilesRoad(
        named=_their_files,
        hand_over=_their_download,
        add=own.add,
        discard=own.discard,
        release_all=own.release_all,
        move=own.move,
        remove=own.remove,
        removable=own.removable,
        staff_named=_staff_named,
        not_here=_not_here,
        marks=_marks,
        mark=_mark,
        staff_add=own.staff_add,
        keep=own.keep,
        staff_remove=own.staff_remove,
        staff_take=_staff_download,
        count=_count,
        open_named=_open_named,
        open_take=_open_download,
        checked_name=_checked_name,
        checked_read=_checked_read,
        sendable=_sendable,
        sent_read=_sent_read,
    )
)


__all__ = ["router"]

"""Versions of a record: draft, preview, publish, back to an earlier one.

A module declares ``Versioned``: the content fields, how a version is drawn,
and its own calls onto its own version table (one writer, no second store).
``versions_router`` draws the pages and keeps the rules:

* writing a draft asks the change right; publishing and going back ask the
  publish right. Neither is a rule's effect or a bulk action.
* what is published is what was compared: the confirmation carries a hash of
  everything drawn, and anything else is refused.
* drawing reads only: what is written while drawing is undone and refused.
* a published version is never edited; the module's database refuses it.
* save, publish and back each leave an audit line.
"""

from __future__ import annotations

import difflib
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from starlette.datastructures import FormData, UploadFile

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.list_action import _read_only
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render, titled
from dotmac_kernel.web_deps import require_web_permission

_RECORD: Final = "versions/record.html"
_ONE: Final = "versions/version.html"
_CONFIRM: Final = "versions/confirm.html"
_DRAWN: Final = "versions/_drawn.html"
_REFUSED: Final = (BadRequestError, ConflictError)


@dataclass(frozen=True, slots=True)
class FileInput:
    """A field whose value is a stored file's reference. The reference is never
    taken from the form: an upload is stored and gives it, "remove" blanks it,
    and otherwise ``save`` keeps what the draft already holds."""

    accept: str
    max_bytes: int
    #: ``store(request, db, tenant_id, filename, media_type, content)`` returns
    #: the reference, or raises ``BadRequestError``.
    store: Callable[[Request, Session, UUID, str, str, bytes], str]
    #: Whether this app can keep files at all.
    offered: Callable[[Request], bool]


@dataclass(frozen=True, slots=True)
class ContentField:
    name: str
    label: str
    long: bool = False
    #: ``choices(db, tenant_id, record_id)``; drawn only where it offers some.
    choices: Callable[[Session, UUID, UUID], Sequence[tuple[str, str]]] | None = None
    file: FileInput | None = None


@dataclass(frozen=True, slots=True)
class Version:
    number: int
    values: Mapping[str, str]
    #: It has been in force: it is never edited, and is gone back to.
    published: bool
    current: bool
    saved_at: datetime | None = None
    #: What the list says of it beside its number: ``(label, text)``.
    shown: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Drawn:
    """A version as it would go out."""

    parts: tuple[tuple[str, str], ...] = ()
    #: A whole document, shown only in the sandboxed frame.
    html: str = ""
    problem: str = ""
    #: Pictures it shows: ``(label, route name, route parameters)``.
    images: tuple[tuple[str, str, Mapping[str, object]], ...] = ()


@dataclass(frozen=True, slots=True)
class Heading:
    """The record the versions belong to."""

    name: str
    facts: tuple[tuple[str, str], ...] = ()
    badges: tuple[tuple[str, str], ...] = ()
    #: Buttons of the record itself: ``(label, route name, hidden fields)``.
    buttons: tuple[tuple[str, str, Mapping[str, str]], ...] = ()
    #: Something that stops drafting, said above the form.
    alert: str = ""


@dataclass(frozen=True, slots=True)
class Extra:
    """A further button on one version ("send a test to me"). It asks the
    change right and writes its own audit line. ``run`` returns
    ``(notice, error)``."""

    code: str
    label: str
    route_name: str
    offered: Callable[[Session, UUID, UUID], bool]
    run: Callable[[Session, Tenant, Party, UUID, int], tuple[str, str]]


@dataclass(frozen=True, slots=True)
class Versioned:
    #: ``module.thing``: the audit actions are ``<code>.create`` and so on.
    code: str
    #: The audit lines' entity.
    entity: str
    #: The path parameter that names the record.
    key: str
    nav: str
    #: The record's list: ``(route name, label)``; ``None`` for a settings page.
    back: tuple[str, str] | None
    read: str
    change: str
    publish: str
    fields: tuple[ContentField, ...]
    heading: Callable[[Session, UUID, UUID], Heading]
    versions: Callable[[Session, UUID, UUID], Sequence[Version]]
    #: ``save(db, tenant_id, record_id, number or None, values, person)``:
    #: ``(number, audit entity id)``. A number edits that draft.
    save: Callable[..., tuple[int, str]]
    #: ``put(db, tenant_id, record_id, number, person)`` returns
    #: ``(audit entity id, audit details)``.
    publish_it: Callable[..., tuple[str, Mapping[str, object]]]
    #: Back to an earlier published one; the same shape.
    go_back: Callable[..., tuple[str, Mapping[str, object]]]
    #: ``draw(db, tenant_id, record_id, values)``: reads only, sends nothing.
    draw: Callable[[Session, UUID, UUID, Mapping[str, str]], Drawn]
    #: ``hold(db, tenant_id, record_id)``: lock the record until the save ends.
    #: Publishing takes it before comparing, and every write of a version must
    #: take it too, so nothing changes between what was seen and what goes out.
    hold: Callable[[Session, UUID, UUID], None]
    #: ``start(db, tenant_id, record_id)``: what a new draft's boxes open with;
    #: without it they are empty.
    start: Callable[[Session, UUID, UUID], Mapping[str, str]] | None = None
    #: A refusal of publishing that is itself written to the audit trail.
    noted: tuple[type[Exception], ...] = ()
    extras: tuple[Extra, ...] = ()
    capability_dependencies: tuple[Any, ...] = ()
    #: ``worded(request, db, tenant_id, label)``: a label in the organisation's
    #: own wording. Without it a label is drawn as declared.
    worded: Callable[[Request, Session, UUID, str], str] | None = None


def _worded(
    spec: Versioned, request: Request, db: Session, tenant_id: UUID, label: str
) -> str:
    return spec.worded(request, db, tenant_id, label) if spec.worded else label


def compared(
    spec: Versioned, old: Version | None, new: Version
) -> list[dict[str, Any]]:
    """Field by field, line by line, against the one in force."""
    out = []
    for field in spec.fields:
        before = old.values.get(field.name, "") if old else ""
        after = new.values.get(field.name, "")
        if not before and not after:
            continue
        lines = [
            (line[:1] if line[:1] in "+-" else " ", line[1:])
            for line in difflib.unified_diff(
                before.splitlines(), after.splitlines(), lineterm="", n=3
            )
            if not line.startswith(("---", "+++", "@@"))
            # a file's reference says nothing to a person: the pictures do
            and field.file is None
        ]
        out.append({"part": field.label, "changed": before != after, "lines": lines})
    return out


def seen(new: Version, current: Version | None, drawn: Drawn) -> str:
    """Everything the confirmation shows, shared parts included (they are in
    what is drawn)."""
    said = [
        new.number,
        dict(new.values),
        current.number if current else None,
        dict(current.values) if current else None,
        list(drawn.parts),
        [[label, route, dict(params)] for label, route, params in drawn.images],
        drawn.html,
        drawn.problem,
    ]
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def comparison(
    spec: Versioned, db: Session, tenant_id: UUID, record_id: UUID, number: int
) -> tuple[str, list[dict[str, Any]]]:
    """What publishing this version would change, and the hash of it, for a
    caller that is not the page: (``seen``, field by field)."""
    every = spec.versions(db, tenant_id, record_id)
    version = next((v for v in every if v.number == number), None)
    if version is None:
        raise NotFoundError("Not found")
    live = next((v for v in every if v.current), None)
    drawn = drawn_reading_only(spec, db, tenant_id, record_id, version.values)
    return seen(version, live, drawn), compared(spec, live, version)


def drawn_reading_only(
    spec: Versioned,
    db: Session,
    tenant_id: UUID,
    record_id: UUID,
    values: Mapping[str, str],
) -> Drawn:
    held: list[Drawn] = []

    def run() -> None:
        try:
            held.append(spec.draw(db, tenant_id, record_id, values))
        except _REFUSED as refused:
            held.append(Drawn(problem=str(refused)))

    _read_only(SimpleNamespace(db=db), run)  # type: ignore[arg-type]
    return held[0]


def _fields(
    spec: Versioned,
    request: Request,
    db: Session,
    tenant_id: UUID,
    record_id: UUID,
    values: Mapping[str, str],
) -> list[dict[str, Any]]:
    out = []
    for field in spec.fields:
        if field.file is not None and not field.file.offered(request):
            continue
        options = None
        if field.choices is not None:
            options = list(field.choices(db, tenant_id, record_id))
            if not options:
                continue
        out.append(
            {
                "name": field.name,
                "label": _worded(spec, request, db, tenant_id, field.label),
                "long": field.long,
                "options": options,
                "value": values.get(field.name, ""),
                "file": field.file,
            }
        )
    return out


def _page(
    spec: Versioned,
    request: Request,
    db: Session,
    tenant_id: UUID,
    record_id: UUID,
    template: str,
    **context: Any,
) -> HTMLResponse:
    heading = spec.heading(db, tenant_id, record_id)

    def said(label: str) -> str:
        return _worded(spec, request, db, tenant_id, label)

    heading = replace(
        heading,
        name=said(heading.name),
        facts=tuple((said(label), text) for label, text in heading.facts),
        buttons=tuple((said(b[0]), b[1], b[2]) for b in heading.buttons),
        alert=said(heading.alert) if heading.alert else "",
    )
    for held in (context.get("version"), *context.get("versions", ())):
        if held is not None:
            object.__setattr__(
                held, "shown", tuple((said(a), b) for a, b in held.shown)
            )
    for diff in context.get("diffs", ()):
        diff["part"] = said(diff["part"])
    if (drawn := context.get("drawn")) is not None:
        context["drawn"] = replace(
            drawn,
            parts=tuple((said(label), text) for label, text in drawn.parts),
            images=tuple((said(a), b, c) for a, b, c in drawn.images),
        )
    return render(
        request,
        template,
        {
            "active_nav": spec.nav,
            **titled(request, heading.name),
            "heading": heading,
            "key": {spec.key: record_id},
            "back": spec.back,
            "notice": "",
            "error": "",
            "may_change": True,
            "may_publish": True,
            "workspace": None,
            **context,
        },
    )


def versions_page(
    spec: Versioned,
    request: Request,
    db: Session,
    tenant_id: UUID,
    record_id: UUID,
    *,
    error: str = "",
    notice: str = "",
    typed: Mapping[str, str] | None = None,
    may_change: bool = True,
    may_publish: bool = True,
    **context: Any,
) -> HTMLResponse:
    """The record with its versions, also after a module's own button on it.
    ``may_change`` and ``may_publish`` only hide: each route asks its own right.
    ``context`` may hold ``workspace``, the settings frame around the page."""
    values = typed
    if values is None and spec.start is not None:
        values = spec.start(db, tenant_id, record_id)
    return _page(
        spec,
        request,
        db,
        tenant_id,
        record_id,
        _RECORD,
        versions=list(spec.versions(db, tenant_id, record_id)),
        fields=_fields(spec, request, db, tenant_id, record_id, values or {}),
        error=error,
        notice=notice,
        may_change=may_change,
        may_publish=may_publish,
        **context,
    )


async def _form(request: Request) -> FormData:
    return await request.form()


def versions_router(spec: Versioned) -> APIRouter:
    """The pages, under the module's own router: ``/{key}`` and
    ``/{key}/versions/...``."""
    router = APIRouter(dependencies=list(spec.capability_dependencies))
    base = "/{" + spec.key + "}"
    one = base + "/versions/{version}"

    def record(request: Request) -> UUID:
        try:
            return UUID(request.path_params[spec.key])
        except ValueError:
            raise NotFoundError("Not found") from None

    def numbered(request: Request) -> int:
        said = request.path_params["version"]
        if not (said.isascii() and said.isdigit() and len(said) <= 9):
            raise NotFoundError("Not found")
        return int(said)

    def found(db: Session, tenant: Tenant, record_id: UUID, number: int) -> Version:
        for item in spec.versions(db, tenant.id, record_id):
            if item.number == number:
                return item
        raise NotFoundError("Not found")

    def current(db: Session, tenant: Tenant, record_id: UUID) -> Version | None:
        return next(
            (v for v in spec.versions(db, tenant.id, record_id) if v.current), None
        )

    def said(data: FormData) -> dict[str, str]:
        return {
            field.name: str(data.get(field.name, "")).strip()
            for field in spec.fields
            if field.file is None
        }

    def uploaded(
        request: Request, db: Session, tenant: Tenant, data: FormData
    ) -> dict[str, str]:
        """The file fields this post changes: a new upload, or a removal."""
        out: dict[str, str] = {}
        for field in spec.fields:
            if field.file is None:
                continue
            item = data.get(field.name)
            if isinstance(item, UploadFile) and item.filename:
                content = item.file.read(field.file.max_bytes + 1)
                if len(content) > field.file.max_bytes:
                    raise BadRequestError(
                        f"{field.label}: larger than {field.file.max_bytes} bytes."
                    )
                out[field.name] = field.file.store(
                    request,
                    db,
                    tenant.id,
                    item.filename,
                    item.content_type or "",
                    content,
                )
            elif data.get(f"{field.name}__remove"):
                out[field.name] = ""
        return out

    def audit(
        db: Session,
        tenant: Tenant,
        party: Party,
        action: str,
        entity_id: str,
        details: Mapping[str, object],
    ) -> None:
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_party_id=party.id,
            actor_type="user",
            actor_id=str(party.id),
            action=f"{spec.code}.{action}",
            entity_type=spec.entity,
            entity_id=entity_id,
            details=dict(details),
        )

    def workspace(
        request: Request,
        db: Session,
        tenant: Tenant,
        record_id: UUID,
        number: int,
        *,
        error: str = "",
        notice: str = "",
        typed: Mapping[str, str] | None = None,
    ) -> HTMLResponse:
        version = found(db, tenant, record_id, number)
        live = current(db, tenant, record_id)
        return _page(
            spec,
            request,
            db,
            tenant.id,
            record_id,
            _ONE,
            version=version,
            live=live,
            opened=stamp(version.values),
            fields=_fields(
                spec, request, db, tenant.id, record_id, typed or version.values
            ),
            drawn=drawn_reading_only(spec, db, tenant.id, record_id, version.values),
            diffs=compared(spec, live, version),
            extras=[e for e in spec.extras if e.offered(db, tenant.id, record_id)],
            error=error,
            notice=notice,
        )

    def confirmation(
        request: Request,
        db: Session,
        tenant: Tenant,
        record_id: UUID,
        number: int,
        error: str = "",
    ) -> HTMLResponse:
        version = found(db, tenant, record_id, number)
        live = current(db, tenant, record_id)
        drawn = drawn_reading_only(spec, db, tenant.id, record_id, version.values)
        return _page(
            spec,
            request,
            db,
            tenant.id,
            record_id,
            _CONFIRM,
            version=version,
            live=live,
            drawn=drawn,
            diffs=compared(spec, live, version),
            seen=seen(version, live, drawn),
            error=error,
        )

    def may(db: Session, tenant: Tenant, party: Party) -> dict[str, bool]:
        return {
            "may_change": authorize_party(
                db, tenant=tenant, party=party, code=spec.change
            ),
            "may_publish": authorize_party(
                db, tenant=tenant, party=party, code=spec.publish
            ),
        }

    @router.get(base, name="detail")
    def detail(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.read)),
    ) -> HTMLResponse:
        return versions_page(
            spec,
            request,
            db,
            tenant.id,
            record(request),
            **may(db, tenant, party),
        )

    def saved(
        request: Request,
        db: Session,
        tenant: Tenant,
        party: Party,
        record_id: UUID,
        number: int | None,
        data: FormData,
    ) -> tuple[int | None, str]:
        """``(the number saved, "")`` or ``(None, why not)``."""
        step = db.begin_nested()
        try:
            values = {**said(data), **uploaded(request, db, tenant, data)}
            made, entity_id = spec.save(
                db, tenant.id, record_id, number, values, party.id
            )
        except _REFUSED as refused:
            step.rollback()
            return None, str(refused)
        step.commit()
        audit(
            db,
            tenant,
            party,
            "create" if number is None else "update",
            entity_id,
            {spec.key: str(record_id), "version": made},
        )
        return made, ""

    @router.post(base + "/versions", name="create_version")
    def create(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.change)),
        data: FormData = Depends(_form),
    ) -> HTMLResponse:
        record_id = record(request)
        made, error = saved(request, db, tenant, party, record_id, None, data)
        return versions_page(
            spec,
            request,
            db,
            tenant.id,
            record_id,
            error=error,
            notice=f"Saved version {made} as a draft." if made else "",
            typed=said(data) if error else None,
            **may(db, tenant, party),
        )

    @router.get(one, name="version_workspace")
    def show(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.change)),
    ) -> HTMLResponse:
        number = numbered(request)
        return workspace(request, db, tenant, record(request), number)

    @router.post(one + "/edit", name="update_version")
    def edit(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.change)),
        data: FormData = Depends(_form),
    ) -> HTMLResponse:
        record_id, number = record(request), numbered(request)
        spec.hold(db, tenant.id, record_id)  # until the save ends
        draft = found(db, tenant, record_id, number)
        try:
            if not draft.published:  # that one is refused by the save itself
                require_same(stamp(draft.values), str(data.get("seen", "")))
        except ConflictError as refused:
            return workspace(
                request,
                db,
                tenant,
                record_id,
                number,
                error=str(refused),
                typed=said(data),
            )
        made, error = saved(request, db, tenant, party, record_id, number, data)
        return workspace(
            request,
            db,
            tenant,
            record_id,
            number,
            error=error,
            notice="Draft saved." if made else "",
            typed=said(data) if error else None,
        )

    @router.post(base + "/draft-preview", name="preview_version")
    def preview(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.change)),
        data: FormData = Depends(_form),
    ) -> HTMLResponse:
        drawn = drawn_reading_only(spec, db, tenant.id, record(request), said(data))
        drawn = replace(
            drawn,
            parts=tuple(
                (_worded(spec, request, db, tenant.id, label), text)
                for label, text in drawn.parts
            ),
        )
        return render(request, _DRAWN, {"drawn": drawn})

    @router.get(one + "/confirm", name="confirm_version")
    def confirm(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.publish)),
    ) -> HTMLResponse:
        number = numbered(request)
        return confirmation(request, db, tenant, record(request), number)

    def put_in_force(
        request: Request,
        db: Session,
        tenant: Tenant,
        party: Party,
        data: FormData,
        action: str,
    ) -> HTMLResponse:
        record_id, number = record(request), numbered(request)
        spec.hold(db, tenant.id, record_id)  # before anything is read
        version = found(db, tenant, record_id, number)

        def again(why: str) -> HTMLResponse:
            return confirmation(request, db, tenant, record_id, number, why)

        if str(data.get("confirm", "")) != "yes":
            return again("Confirm to continue.")
        if action == "publish" and version.published:
            return versions_page(
                spec,
                request,
                db,
                tenant.id,
                record_id,
                error=f"version {number} was published before — " "restore it instead",
            )
        live = current(db, tenant, record_id)
        drawn = drawn_reading_only(spec, db, tenant.id, record_id, version.values)
        if str(data.get("seen", "")) != seen(version, live, drawn):
            return again("It changed since it was compared. Look again.")
        step = db.begin_nested()
        try:
            call = spec.publish_it if action == "publish" else spec.go_back
            entity_id, details = call(db, tenant.id, record_id, number, party.id)
        except spec.noted as refused:
            step.rollback()
            audit(
                db,
                tenant,
                party,
                "publish_refused",
                f"{record_id}:{number}",
                {spec.key: str(record_id), "version": number},
            )
            return versions_page(
                spec, request, db, tenant.id, record_id, error=str(refused)
            )
        except (NotFoundError, *_REFUSED) as refused:
            step.rollback()
            return versions_page(
                spec, request, db, tenant.id, record_id, error=str(refused)
            )
        step.commit()
        audit(
            db,
            tenant,
            party,
            action,
            entity_id,
            {spec.key: str(record_id), "version": number, **details},
        )
        notice = (
            f"Version {number} is now published."
            if action == "publish"
            else f"Restored version {number} as the published version."
        )
        return versions_page(spec, request, db, tenant.id, record_id, notice=notice)

    @router.post(one + "/publish", name="publish_version")
    def publish(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.publish)),
        data: FormData = Depends(_form),
    ) -> HTMLResponse:
        return put_in_force(request, db, tenant, party, data, "publish")

    @router.post(one + "/restore", name="restore_version")
    def restore(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.publish)),
        data: FormData = Depends(_form),
    ) -> HTMLResponse:
        return put_in_force(request, db, tenant, party, data, "restore")

    for extra in spec.extras:
        router.add_api_route(
            one + "/" + extra.code,
            _extra(spec, extra, record, numbered, found, workspace),
            methods=["POST"],
            name=extra.route_name,
        )
    return router


def _extra(
    spec: Versioned,
    extra: Extra,
    record: Callable[[Request], UUID],
    numbered: Callable[[Request], int],
    found: Callable[..., Version],
    workspace: Callable[..., HTMLResponse],
) -> Callable[..., HTMLResponse]:
    def run(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(spec.change)),
    ) -> HTMLResponse:
        record_id, number = record(request), numbered(request)
        found(db, tenant, record_id, number)
        notice, error = extra.run(db, tenant, party, record_id, number)
        return workspace(
            request, db, tenant, record_id, number, notice=notice, error=error
        )

    return run


def row_version(row: Any) -> str:
    """The version of a stored record: when it last changed."""
    at = row.updated_at
    if at is None:
        return ""
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def stamp(shown: Mapping[str, object]) -> str:
    """What a form drew, as one word: the form sends it back and the save
    compares it with what is stored by then (``require_same``)."""
    said = json.dumps(shown, sort_keys=True, default=str)
    return hashlib.sha256(said.encode()).hexdigest()


def require_same(current: str, given: str) -> None:
    """A write by machine names the version it read (``If-Match``)."""
    if given != current:
        raise ConflictError(
            "The record changed since it was read.", code="record_changed"
        )


def require_seen(db: Session, row: Any, given: str) -> None:
    """Lock the record, read it again, and refuse an outdated write."""
    db.refresh(row, with_for_update=True)
    require_same(row_version(row), given)


__all__ = [
    "ContentField",
    "Drawn",
    "Extra",
    "FileInput",
    "Heading",
    "Version",
    "Versioned",
    "compared",
    "comparison",
    "drawn_reading_only",
    "require_same",
    "require_seen",
    "row_version",
    "seen",
    "stamp",
    "versions_page",
    "versions_router",
]

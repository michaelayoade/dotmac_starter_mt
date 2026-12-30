"""The shared list operations that are not the page: export, bulk, one action and
personal columns. All under ``/lists/{code}/...`` on the staff surface.

Rules held here, not by each module:

* export and bulk read the same rows as the screen, through the list's one reader;
* a person who may not, an unknown list and a malformed address get the same plain
  404 (nothing says which);
* every command runs again behind its own permission check, and a bulk token is
  signed, single use and bound to one person, one list and one action;
* a personal column choice is stored for the signed-in person only, taken from the
  session and never from the form.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from html import escape
from time import monotonic
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode
from uuid import UUID, uuid4

from dotmac_kernel.action_preview import PreviewAsked, PreviewRefused, asking
from dotmac_kernel.asked_actions import unfilled
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.choice_says import ChoiceSays, declared_for, sentences
from dotmac_kernel.dataset_export import kernel_export_road
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.doctype_resource import (
    ShowReasonNeeded,
    add_staff_file,
    line_set_rows,
    many_asked,
    mark_staff_file,
    remove_staff_file,
    replace_staff_file,
    resource_of,
    save_parts,
    secret_fields,
    secret_states,
    show_reason_needed,
    show_secret,
    staff_files_open,
    write_secret,
)
from dotmac_kernel.exceptions import ConflictError, ReferencedError
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.list_action import (
    ActionForbidden,
    ActionNotFound,
    AlreadySent,
    DeclaredReason,
    NothingChanged,
    referenced_errors,
    run_action,
)
from dotmac_kernel.list_bulk import (
    BulkError as _BulkError,
)
from dotmac_kernel.list_bulk import (
    BulkForbidden,
    BulkSetChanged,
    BulkTokenInvalid,
    BulkTokenUsed,
    BulkTooLarge,
    run_bulk,
    run_each,
    select_ids,
)
from dotmac_kernel.list_bulk import (
    preview_bulk as _preview_bulk,
)
from dotmac_kernel.list_export import (
    ExportAudit,
    ExportChanged,
    ExportForbidden,
    ExportRefused,
    ExportTooLarge,
    export_list,
    record_export,
)
from dotmac_kernel.lists import (
    ACTION_WORDS,
    FIELD_ERROR_WORDS,
    OWN_CODE_FIELD,
    ActionKind,
    ActionRefused,
    FieldError,
    FieldErrors,
    FormOptions,
    RecordChanged,
    SearchedOptions,
    action_initial,
    asked_fields,
    counted_seal,
    filter_options,
    left_as_opened,
)
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.needs import box_marks, company_needs
from dotmac_kernel.record_actions import (
    GivenFile,
    OutsidePage,
    ShownOnce,
    taking,
)
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.suggestions import Suggested
from dotmac_kernel.waiting import menu_count
from dotmac_kernel.web_deps import safe_next_url
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import (
    WordingError,
    load_columns_choice,
    load_personal_columns_choice,
    save_personal_columns,
)
from dotmac_ui.tables import move_column
from dotmac_ui.words import LIST_WORDS
from fastapi import APIRouter, Depends, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from dotmac_staff_workspace import saved_views, service
from dotmac_staff_workspace.list_links import LIST_PREFIX, VERSION_PARAM
from dotmac_staff_workspace.list_routes import (
    SELECT_ALL,
    Opened,
    _display,
    back_to,
    may_open,
    notice,
    open_list,
    render_page,
    row_page_path,
)
from dotmac_staff_workspace.list_runtime import (
    SELECT,
    bulk_key,
    filters_for_audit,
    make_context,
    own_ids_for,
)
from dotmac_staff_workspace.list_view import (
    _field_options,
    action_views,
    record_label,
    table_columns,
)
from dotmac_staff_workspace.record_parts import Rows, open_parts, secret_context
from dotmac_staff_workspace.web import ACCESS, NO_STORE, not_available

from dotmac_kernel.web_deps import require_web_permission  # isort: skip

_log = logging.getLogger(__name__)

AUDIT_BULK = "staff_workspace.list.bulk"
AUDIT_ACTIONS = (
    # Kept for the lines written before the Kernel wrote its own (list.export).
    "staff_workspace.list.export",
    AUDIT_BULK,
    "staff_workspace.list.columns",
)

router = APIRouter(prefix=LIST_PREFIX, tags=["web"])


def _secret() -> str:
    from dotmac_kernel.config import settings

    return settings.csrf_secret


def _words(opened: Opened) -> dict[str, str]:
    return {**LIST_WORDS, **opened.words.mapping()}


async def read_form(request: Request) -> dict[str, list[str]]:
    """Read the posted form. Async and free of any database session on purpose:
    the handlers that use it are plain ``def``, so their blocking database work
    runs in the thread pool and never holds the event loop."""
    return _form(await request.form())


def _form(form: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, value in form.multi_items():
        if isinstance(value, str):
            out.setdefault(key, []).append(value)
    return out


def _one(form: Mapping[str, list[str]], name: str) -> str:
    values = form.get(name) or []
    return values[0].strip() if values else ""


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303, headers=dict(NO_STORE))


# -- export -------------------------------------------------------------------


def _refused(db: Session, tenant: Tenant, party: Party, code: str, why: str) -> None:
    """The audit line of an export refused before the list was read."""
    record_export(
        db,
        tenant.id,
        ExportAudit(str(party.id), code, (), {}, False, 0, refused=why),
    )


# -- files staff add to a record ----------------------------------------------


async def _upload(request: Request) -> bytes:
    """One file, read no further than any file use takes."""
    held = (await request.form()).get("file")
    if not isinstance(held, UploadFile):
        return b""
    return await held.read(20 * 1024 * 1024 + 1)


def _with_files(
    request: Request, code: str, db: Session, tenant: Tenant, party: Party
) -> tuple[Opened, Any] | None:
    """The list, and its resource, with the rights a record's files ask."""
    opened = open_list(request, db, tenant, party, code)
    item = None if opened is None else resource_of(opened.spec.code)
    if opened is None or item is None:
        return None
    kind = item.model.__kind__
    held = frozenset(c for c in (kind.read, kind.change) if opened.holds(c))
    opened = replace(
        opened, ctx=replace(opened.ctx, permissions=opened.ctx.permissions | held)
    )
    return opened, item


@router.get(
    "/{code}/_files/{record_id}/{file_id}",
    name="record_file_take",
    response_model=None,
)
def record_file_take(
    request: Request,
    code: str,
    record_id: UUID,
    file_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _with_files(request, code, db, tenant, party)
    road = record_files_road()
    if found is None or road is None or road.staff_take is None:
        return not_available()
    opened, item = found
    return road.staff_take(opened.ctx, item.code, record_id, file_id)


def _may_add_file(
    request: Request,
    code: str,
    record_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> bool:
    """Asked before a byte of the file is read; the command asks again."""
    found = _with_files(request, code, db, tenant, party)
    if found is None:
        return False
    opened, item = found
    try:
        staff_files_open(opened.ctx, item, record_id, lock=False)
    except (ActionNotFound, ActionRefused):
        return False
    return True


async def _upload_if(request: Request, allowed: bool = Depends(_may_add_file)) -> bytes:
    return await _upload(request) if allowed else b""


@router.post("/{code}/_files/{record_id}", name="record_file_add", response_model=None)
def record_file_add(
    request: Request,
    code: str,
    record_id: UUID,
    content: bytes = Depends(_upload_if),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _with_files(request, code, db, tenant, party)
    if found is None:
        return not_available()
    opened, item = found
    try:
        add_staff_file(opened.ctx, item, record_id, iter([content]))
    except ActionNotFound:
        return not_available()
    except (ActionRefused, ConflictError) as refused:
        return _files_refused(opened, refused)
    return _redirect(_next(request) or back_to(opened, request))


@router.post(
    "/{code}/_files/{record_id}/{file_id}/remove",
    name="record_file_remove",
    response_model=None,
)
def record_file_remove(
    request: Request,
    code: str,
    record_id: UUID,
    file_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _with_files(request, code, db, tenant, party)
    if found is None:
        return not_available()
    opened, item = found
    try:
        remove_staff_file(opened.ctx, item, record_id, file_id)
    except ActionNotFound:
        return not_available()
    except (ActionRefused, ConflictError) as refused:
        return _files_refused(opened, refused)
    return _redirect(_next(request) or back_to(opened, request))


@router.post(
    "/{code}/_files/{record_id}/{file_id}/replace",
    name="record_file_replace",
    response_model=None,
)
def record_file_replace(
    request: Request,
    code: str,
    record_id: UUID,
    file_id: UUID,
    by: UUID = Form(...),
    why: str = Form("", max_length=500),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _with_files(request, code, db, tenant, party)
    if found is None:
        return not_available()
    opened, item = found
    try:
        replace_staff_file(opened.ctx, item, record_id, file_id, by, why)
    except ActionNotFound:
        return not_available()
    except (ActionRefused, ConflictError) as refused:
        return _files_refused(opened, refused)
    return _redirect(_next(request) or back_to(opened, request))


@router.post(
    "/{code}/_files/{record_id}/{file_id}/show",
    name="record_file_show",
    response_model=None,
)
def record_file_show(
    request: Request,
    code: str,
    record_id: UUID,
    file_id: UUID,
    audience: str = Form(..., max_length=32),
    shown: str = Form("", max_length=1),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _with_files(request, code, db, tenant, party)
    if found is None:
        return not_available()
    opened, item = found
    try:
        mark_staff_file(opened.ctx, item, record_id, file_id, audience, shown == "1")
    except ActionNotFound:
        return not_available()
    except (ActionRefused, ConflictError) as refused:
        return _files_refused(opened, refused)
    return _redirect(_next(request) or back_to(opened, request))


def _files_refused(opened: Opened, refused: Exception) -> Response:
    if isinstance(refused, ActionRefused):
        return _refused_action(opened, refused)
    return notice(opened, str(refused), 409)


_MENU_COUNTS: dict[tuple[Any, ...], tuple[float, str]] = {}


@router.get("/_menu/{code}/count", name="list_menu_count", response_model=None)
def list_menu_count(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    """The number beside a menu entry, asked for after the page is drawn."""
    said = menu_count(code)
    holds = service.holds_for(db, tenant, party)
    if said is None or not holds(said.right):
        return not_available()
    # the sum is worked out over every module: kept a minute for each person
    key, now = (tenant.id, party.id, code), monotonic()
    kept = _MENU_COUNTS.get(key)
    if kept is None or now - kept[0] >= 60:
        if len(_MENU_COUNTS) >= 10_000:
            _MENU_COUNTS.clear()
        ctx = make_context(db, tenant.id, party, holds, (said.right,))
        kept = _MENU_COUNTS[key] = (now, str(said.count(ctx)))
    return HTMLResponse(escape(kept[1]), headers=NO_STORE)


@router.get("/{code}/export", name="list_export", response_model=None)
def list_export(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    registry = getattr(request.app.state, "list_registry", None)
    spec = None
    if registry:
        try:
            spec = registry.get(code)
        except KeyError:
            spec = None
    if spec is None:
        return not_available()
    permission = spec.export_permission
    if permission is None:
        _refused(db, tenant, party, spec.code, "permission")
        return not_available()
    opened = open_list(request, db, tenant, party, code, permission=permission)
    if opened is None:
        _refused(db, tenant, party, spec.code, "unavailable")
        return not_available()
    asked = list(request.query_params.multi_items())
    if hasattr(opened.spec.reader, "export"):
        kind = next((v for k, v in asked if k == "format"), "csv")
        asked = [(k, v) for k, v in asked if k != "format"]
        return _file(opened, asked, kind, ())
    try:
        query = opened.strict_query(asked)
    except ValueError:
        _refused(db, tenant, party, spec.code, "query")
        return not_available()
    try:
        result = export_list(
            opened.ctx,
            opened.spec,
            query,
            catalogue=opened.catalogue,
            columns=opened.columns(),
            filters=filters_for_audit(query),
            search=query.search,
            display=_display(request),
        )
    except ExportTooLarge as exc:
        return notice(
            opened,
            opened.words.mine("export_too_large").replace("{limit}", str(exc.limit)),
            413,
        )
    except ExportChanged:
        return notice(opened, opened.words.mine("export_changed"), 409)
    except (ExportForbidden, ExportRefused):
        return not_available()
    response = Response(result.body, headers=dict(result.headers))
    response.headers.update(NO_STORE)
    return response


@router.post("/{code}/export", name="list_export_chosen", response_model=None)
def list_export_chosen(
    request: Request,
    code: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    """The chosen rows, or with "all matching" every row the list shows."""
    opened = open_list(request, db, tenant, party, code)
    permission = opened.spec.export_permission if opened else None
    if (
        opened is None
        or permission is None
        or not opened.holds(permission)
        or not hasattr(opened.spec.reader, "export")
    ):
        _refused(db, tenant, party, code[:100], "unavailable")
        return not_available()
    every = _one(form, SELECT) == SELECT_ALL
    ids = () if every else tuple(dict.fromkeys(form.get("ids", [])))
    if not every and not ids:
        return notice(opened, opened.words.mine("nothing_selected"), 400)
    asked = parse_qsl(_one(form, "query"))
    return _file(opened, asked, _one(form, "format"), ids)


def _file(
    opened: Opened,
    asked: list[tuple[str, str]],
    kind: str,
    ids: tuple[str, ...],
) -> Response:
    """The file of a list declared from data, through the app's export road."""
    request, db = opened.request, opened.db
    road = getattr(request.app.state, "list_export_road", None) or kernel_export_road
    try:
        query = opened.strict_query(asked)
    except ValueError:
        _refused(db, opened.tenant, opened.party, opened.spec.code, "query")
        return not_available()
    # A saved choice of columns replaces the file's own. Only what the person
    # picked for themselves may bring a private field into the file.
    tenant_choice = load_columns_choice(db, opened.tenant.id, opened.spec.columns)
    own_choice = load_personal_columns_choice(
        db, opened.tenant.id, opened.party.id, opened.spec.columns
    )
    chosen = "columns" in tenant_choice or "columns" in own_choice
    columns = [c.key for c in opened.columns().columns] if chosen else None
    try:
        reader: Any = opened.spec.reader  # the caller saw it has ``export``
        result = reader.export(
            opened.ctx,
            query,
            file_type=kind,
            person_id=opened.party.id,
            columns=columns,
            picked=tuple(own_choice.get("columns", ())),
            ids=ids,
            road=road,
        )
    except ExportTooLarge as exc:
        limit = opened.words.mine("export_too_large")
        return notice(opened, limit.replace("{limit}", str(exc.limit)), 413)
    except ExportChanged:
        return notice(opened, opened.words.mine("export_changed"), 409)
    except ExportForbidden:
        return not_available()
    except (ExportRefused, QueryRefused):
        return notice(opened, opened.words.mine("export_refused"), 400)
    response = Response(result.body, headers=dict(result.headers))
    response.headers.update(NO_STORE)
    return response


# -- bulk ---------------------------------------------------------------------


def _bulk_message(opened: Opened, exc: Exception) -> tuple[str, int]:
    words = opened.words
    if isinstance(exc, BulkTooLarge):
        return words.mine("too_large").replace("{limit}", str(exc.cap)), 413
    if isinstance(exc, BulkSetChanged):
        return words.mine("set_changed"), 409
    if isinstance(exc, BulkTokenUsed):
        return words.mine("token_used"), 409
    if isinstance(exc, BulkTokenInvalid):
        return words.mine("token_invalid"), 400
    return words.mine("not_allowed"), 400


def _labels(opened: Opened, ids: list[str]) -> dict[str, str]:
    """A name for each record, read before anything changes."""
    columns = table_columns(opened.columns(), opened.catalogue)
    try:
        records = opened.spec.reader.records(opened.ctx, ids)
    except Exception:
        _log.warning("list %s labels unavailable", opened.spec.code, exc_info=True)
        records = {}
    return {i: record_label(records.get(i, {}), columns, i) for i in ids}


@router.post("/{code}/bulk/preview", name="list_bulk_preview", response_model=None)
def list_bulk_preview(
    request: Request,
    code: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    return _bulk_preview(request, code, db, tenant, party, form)


def _bulk_preview(
    request: Request,
    code: str,
    db: Session,
    tenant: Tenant,
    party: Party,
    form: dict[str, list[str]],
) -> Response:
    opened = open_list(request, db, tenant, party, code)
    if opened is None:
        return not_available()
    action_code = _one(form, "code")
    action = next((a for a in opened.spec.actions if a.code == action_code), None)
    if action is None or not action.bulk or not may_open(opened, action):
        return not_available()
    try:
        if _one(form, SELECT) == SELECT_ALL:
            query = opened.strict_query(parse_qsl(_one(form, "query")))
            ids = select_ids(opened.ctx, opened.spec, query=query)
        else:
            ids = select_ids(opened.ctx, opened.spec, ids=form.get("ids", []))
    except ValueError:
        return not_available()
    except BulkTooLarge as exc:
        message, status = _bulk_message(opened, exc)
        return notice(opened, message, status)
    if not ids:
        return notice(opened, opened.words.mine("nothing_selected"), 400)
    asked = asked_fields(opened.ctx, action)
    values = {f.name: _one(form, f.name) for f in asked}
    missing = [f for f in asked if f.required and not values[f.name]]
    labels = _labels(opened, list(ids))
    if missing:
        view = action_views(
            opened.spec,
            None,
            holds=opened.holds,
            label=opened.label,
            url=lambda a: opened.links.bulk_preview(),
            bulk_only=True,
        )
        chosen = next(v for v in view if v["code"] == action.code)
        chosen["fields"] += [
            {
                "name": f.name,
                "label": opened.label(f.label),
                "kind": f.kind,
                "required": f.required,
                "options": (),
            }
            for f in asked[len(action.fields) :]
        ]
        return render_page(
            request,
            "confirm.html",
            {
                "page_title": opened.label(opened.spec.title),
                "words": _words(opened),
                "action": chosen,
                "subject": opened.label(opened.spec.title),
                "count": len(ids),
                "count_text": opened.words.mine("target")
                .replace("{count}", str(len(ids)))
                .replace(
                    "{noun}",
                    opened.words.mine("noun" if len(ids) == 1 else "noun_plural"),
                ),
                "record_ids": list(ids),
                "target_text": None,
                "cancel_href": opened.page_path,
                "dialog_id": "bulk-fields",
            },
        )
    try:
        preview = _preview_bulk(
            opened.ctx,
            opened.spec,
            action.code,
            ids,
            key=bulk_key(_secret()),
            values=values,
            own_ids=own_ids_for(party),
        )
    except (_BulkError, ValueError) as exc:
        if isinstance(exc, BulkForbidden):
            return not_available()
        message, status = _bulk_message(opened, exc)
        return notice(opened, message, status)
    skipped = [
        {
            "label": labels.get(i, i),
            "outcome": "refused",
            "outcome_label": opened.words.mine("skip_" + why),
            "reason": "",
        }
        for i, why in preview.skipped
    ]
    skipped += [
        {
            "label": labels.get(i, i),
            "outcome": "refused",
            "outcome_label": opened.words.mine("outcome_refused"),
            "reason": why,
        }
        for i, why in preview.refused
    ]
    reasons: dict[str, int] = {}
    for _id, why in preview.skipped:
        reasons[why] = reasons.get(why, 0) + 1
    return render_page(
        request,
        "bulk_preview.html",
        {
            "skip_counts": [
                opened.words.mine("skip_count")
                .replace("{reason}", opened.words.mine("skip_" + why))
                .replace("{count}", str(n))
                for why, n in reasons.items()
            ],
            "page_title": opened.label(opened.spec.title),
            "words": _words(opened),
            "action_label": opened.label(action.label),
            "effect": _with_counts(opened, action, preview.counts)
            if action.how is ActionKind.HARD
            else (opened.label(action.confirm) if action.confirm else ""),
            "summary": opened.words.mine("preview_summary")
            .replace("{count}", str(len(preview.ids)))
            .replace("{skipped}", str(len(skipped))),
            "will_change": [labels.get(i, i) for i in preview.ids]
            if not preview.lines
            else [" · ".join((labels.get(i, i), *said)) for i, said in preview.lines],
            "totals": _money_totals(preview),
            "accounts": _money_accounts(opened, preview),
            "skipped": skipped,
            "skipped_heading": opened.words.mine("skipped_heading"),
            "token": preview.token,
            "run_url": opened.links.bulk_run(),
            "cancel_href": opened.page_path,
            "can_run": bool(preview.ids),
            "tone": action.tone,
        },
    )


def _money_totals(found: Any) -> list[str]:
    return [f"{currency} {amount:,f}" for currency, amount in found.totals]


def _money_accounts(opened: Opened, found: Any) -> list[tuple[str, str, str]]:
    """An account's words only to who may read the accounts."""
    return [
        (
            name if right and opened.holds(right) else "",
            f"{currency} {debit:,f}" if debit else "",
            f"{currency} {credit:,f}" if credit else "",
        )
        for name, right, currency, debit, credit in found.accounts
    ]


@router.post("/{code}/bulk/run", name="list_bulk_run", response_model=None)
def list_bulk_run(
    request: Request,
    code: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    return _bulk_run(request, code, db, tenant, party, _one(form, "token"))


def _bulk_run(
    request: Request, code: str, db: Session, tenant: Tenant, party: Party, token: str
) -> Response:
    opened = open_list(request, db, tenant, party, code)
    if opened is None or not token:
        return not_available()
    try:
        # Read the names before anything changes: the table is about to.
        labels_before = _labels(opened, _token_ids(token))
        with referenced_errors(passing=(_BulkError,)):
            if _each(opened, token):
                result = _run_each(opened, db, tenant, party, token)
            else:
                result = run_bulk(
                    opened.ctx,
                    opened.spec,
                    token,
                    key=bulk_key(_secret()),
                    own_ids=own_ids_for(party),
                )
    except BulkForbidden:
        return not_available()
    except _BulkError as exc:
        message, status = _bulk_message(opened, exc)
        return notice(opened, message, status)
    done = result.count("done")
    refused = result.count("refused")
    changed = result.count("changed")
    words = opened.words
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=party.id,
        actor_type="user",
        actor_id=str(party.id),
        action=AUDIT_BULK,
        entity_type="list",
        entity_id=opened.spec.code,
        details={
            "action": _token_action(token),
            "done": done,
            "refused": refused,
            "changed": changed,
            "fault": result.count("fault"),
            "not_tried": result.count("not_tried"),
            "records": len(result.outcomes),
            # kept: what became of each
            "rows": [[o.id, o.outcome, o.reason or ""] for o in result.outcomes],
        },
    )
    outcome_label = {
        "done": words.mine("outcome_done"),
        "refused": words.mine("outcome_refused"),
        "changed": words.mine("outcome_changed"),
        "fault": words.mine("outcome_fault"),
        "not_tried": words.mine("outcome_not_tried"),
    }
    results = [
        {
            "label": labels_before.get(o.id, o.id),
            "outcome": o.outcome,
            "outcome_label": outcome_label.get(o.outcome, o.outcome),
            "reason": _reason(opened, o.reason),
        }
        for o in result.outcomes
    ]
    return render_page(
        request,
        "bulk_result.html",
        {
            "page_title": opened.label(opened.spec.title),
            "words": _words(opened),
            "results": results,
            "totals": _money_totals(result),
            "accounts": _money_accounts(opened, result),
            "summary": words.mine("result_summary")
            .replace("{done}", str(done))
            .replace("{refused}", str(refused))
            .replace("{changed}", str(changed))
            + "".join(
                f", {result.count(left)} {outcome_label[left].lower()}"
                for left in ("fault", "not_tried")
                if result.count(left)
            ),
            "back_url": opened.page_path,
            "back_label": words.mine("back"),
        },
    )


def _each(opened: Opened, token: str) -> bool:
    """Whether the token names an action saved row by row; what it says is
    checked by the run it is sent to."""
    code = _token_action(token)
    return any(a.code == code and a.bulk == "each" for a in opened.spec.actions)


def _run_each(
    opened: Opened,
    db: Session,
    tenant: Tenant,
    party: Party,
    token: str,
) -> Any:
    """The rows one by one. The person and tenant stay readable after the
    request's session was committed, and their rights are read again per row."""
    for loaded in (party, tenant):
        if loaded in db:
            db.expunge(loaded)
    before = opened.ctx

    def asked(row_db: Session) -> Any:
        holds = service.holds_for(row_db, tenant, party)
        held = frozenset(code for code in before.permissions if holds(code))
        return replace(before, db=row_db, permissions=held)

    return run_each(
        before,
        opened.spec,
        token,
        key=bulk_key(_secret()),
        own_ids=own_ids_for(party),
        context=asked,
    )


def _token_ids(token: str) -> list[str]:
    """The ids named in a token, for labels only. A token that cannot be read gives
    none; ``run_bulk`` then refuses it with the proper reason."""
    import base64
    import json

    try:
        body = token.split(".")[0]
        padded = body + "=" * (-len(body) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
        found = [
            str(pair[0])
            for pair in claims.get("i", [])
            if isinstance(pair, list | tuple) and pair
        ]
        return found[:1000]
    except (ValueError, TypeError, AttributeError):
        return []


def _token_action(token: str) -> str:
    """The action code named in a token that ``run_bulk`` has already accepted."""
    import base64
    import json

    try:
        body = token.split(".")[0]
        padded = body + "=" * (-len(body) % 4)
        return str(json.loads(base64.urlsafe_b64decode(padded)).get("c", ""))
    except (ValueError, TypeError, AttributeError):
        return ""


def _reason(opened: Opened, reason: str | None) -> str:
    if not reason:
        return ""
    if reason == "permission":
        return opened.words.mine("reason_permission")
    if isinstance(reason, DeclaredReason):
        return reason
    return opened.words.mine("not_allowed")


# -- one action on one record -------------------------------------------------


def _single(
    request: Request,
    code: str,
    action_code: str,
    record_id: str,
    db: Session,
    tenant: Tenant,
    party: Party,
):
    opened = open_list(request, db, tenant, party, code)
    if opened is None:
        return None
    action = next((a for a in opened.spec.actions if a.code == action_code), None)
    if action is None or not action.row or not may_open(opened, action):
        return None
    try:
        record = opened.spec.reader.records(opened.ctx, [record_id]).get(record_id)
    except Exception:
        _log.warning("list %s record unavailable", code, exc_info=True)
        return None
    if record is None:
        return None
    return opened, action, record


@router.get(
    "/{code}/actions/{action}/{record_id}", name="list_confirm", response_model=None
)
def list_confirm(
    request: Request,
    code: str,
    action: str,
    record_id: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _single(request, code, action, record_id, db, tenant, party)
    if found is None:
        return not_available()
    opened, spec_action, record = found
    if record_id in own_ids_for(party):
        return notice(opened, opened.words.mine("skip_own_account"), 409)
    key = uuid4().hex
    columns = table_columns(opened.columns(), opened.catalogue)
    name = record_label(record, columns, record_id)
    views = action_views(
        opened.spec,
        record,
        ctx=opened.ctx,
        holds=opened.holds,
        label=opened.label,
        # the one-time key rides in the address the form posts to: sending the
        # same page twice sends the same key, so the second send shows the first
        url=lambda a: _with_key(
            opened.links.confirm(
                a.code,
                record_id,
                record.get("version"),
                request.query_params.get("back") or "",
            ),
            key,
        ),
    )
    chosen = next(v for v in views if v["code"] == spec_action.code)
    if not chosen["applies"]:
        return notice(opened, chosen["reason"] or opened.words.mine("not_allowed"), 409)
    if _asks_more(opened, spec_action):
        # the confirmation is a form: the effect, and what the kind asks
        return _draw_form(
            request,
            opened,
            spec_action,
            values=action_initial(opened.ctx, spec_action, record),
            errors={},
            key=key,
            version=request.query_params.get(VERSION_PARAM),
            record=record,
        )
    if spec_action.counted is not None and spec_action.counts is not None:
        chosen = {**chosen, "confirm": _counted(opened, spec_action, record)}
    return render_page(
        request,
        "confirm.html",
        {
            "page_title": opened.label(opened.spec.title),
            "words": _words(opened),
            "action": chosen,
            "subject": name,
            "count": 1,
            "count_text": opened.words.mine("target")
            .replace("{count}", "1")
            .replace("{noun}", opened.words.mine("noun")),
            "record_ids": [],
            "target_text": None,
            "cancel_href": opened.page_path,
            "dialog_id": "action",
        },
    )


@router.post(
    "/{code}/actions/{action}/{record_id}", name="list_confirm_run", response_model=None
)
def list_confirm_run(
    request: Request,
    code: str,
    action: str,
    record_id: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    return _run_single(request, code, action, record_id, db, tenant, party, form)


KEY_PARAM = "key"
COUNTED_PARAM = "counted"


def _refused_action(opened: Opened, exc: ActionRefused) -> Response:
    """A declared word, or the shared "not allowed": a reason that is not a
    declared word is never drawn."""
    if exc.word is not None:
        return notice(opened, opened.label(exc.word), 409)
    return notice(opened, opened.words.mine("not_allowed"), 409)


def _asks_more(opened: Opened, action: Any) -> bool:
    """Whether the action's kind, or the own code, asks something it does not
    declare: then the confirmation is a form."""
    return action.confirm_self or (
        action.how is not None
        and len(asked_fields(opened.ctx, action)) > len(action.fields)
    )


def _counted(opened: Opened, action: Any, record: Mapping[str, Any]) -> str:
    """The effect with this record's numbers."""
    return _with_counts(opened, action, action.counts(opened.ctx, record))


def _with_counts(opened: Opened, action: Any, counts: Mapping[str, int]) -> str:
    effect = opened.label(action.counted)
    for name, value in counts.items():
        effect = effect.replace("{" + name + "}", str(value))
    return effect


def _own_refused(opened: Opened, action: Any, record_id: str, party: Party) -> Any:
    """A confirmation stays refused on one's own account when it is reached on
    the form address; an edit of one's own record does not."""
    confirmation = action.how is ActionKind.HARD or (
        action.how is not None and not action.fields
    )
    if confirmation and record_id in own_ids_for(party):
        return notice(opened, opened.words.mine("skip_own_account"), 409)
    return None


def _with_key(address: str, key: str) -> str:
    return f"{address}{'&' if '?' in address else '?'}{KEY_PARAM}={key}"


def _run_single(
    request: Request,
    code: str,
    action: str,
    record_id: str,
    db: Session,
    tenant: Tenant,
    party: Party,
    form: dict[str, list[str]],
) -> Response:
    found = _single(request, code, action, record_id, db, tenant, party)
    if found is None:
        return not_available()
    opened, spec_action, _record = found
    if record_id in own_ids_for(party):
        return notice(opened, opened.words.mine("skip_own_account"), 409)
    seen = request.query_params.get(VERSION_PARAM)
    key = request.query_params.get(KEY_PARAM)
    if seen is None or not key:
        return notice(opened, opened.words.mine("not_allowed"), 400)
    if _asks_more(opened, spec_action):
        return _run_form(request, opened, spec_action, record_id, form)
    values = {f.name: _one(form, f.name) for f in spec_action.fields}
    try:
        with referenced_errors(), taking() as files:
            done = run_action(
                opened.ctx,
                opened.spec,
                spec_action.code,
                record_id,
                values,
                seen,
                key=key,
                records=getattr(request.app.state, "record_registry", None) or None,
            )
    except (ActionNotFound, ActionForbidden):
        return not_available()
    except FieldErrors:
        return notice(opened, opened.words.mine("not_allowed"), 400)
    except IdempotencyConflict:
        return notice(opened, opened.words.mine("not_allowed"), 409)
    except ActionRefused as exc:
        return _refused_action(opened, exc)
    except RecordChanged:
        return notice(opened, opened.words.mine("set_changed"), 409)
    if files:
        return _given(opened, files[0])
    if done.replayed and spec_action.shows_once:
        return notice(opened, opened.label(ACTION_WORDS["already_shown"]), 409)
    return _redirect(_next(request) or back_to(opened, request))


def _given(opened: Opened, given: GivenFile | ShownOnce | OutsidePage) -> Response:
    """The outcome as the answer to the post itself: nothing to open again."""
    if isinstance(given, OutsidePage):
        return render_page(
            opened.request,
            "once.html",
            {
                "page_title": opened.label(opened.spec.title),
                "label": given.name,
                "value": "",
                "link": given,
                "go_to": opened.words.mine("go_to"),
                "back_url": back_to(opened, opened.request),
                "back_label": opened.words.mine("back"),
            },
        )
    if isinstance(given, ShownOnce):
        return render_page(
            opened.request,
            "once.html",
            {
                "page_title": opened.label(opened.spec.title),
                "label": given.label,
                "value": given.value,
                "link": None,
                "back_url": back_to(opened, opened.request),
                "back_label": opened.words.mine("back"),
            },
        )
    name = quote(given.name)
    return Response(
        content=given.body,
        media_type=given.content_type,
        headers={
            **NO_STORE,
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
        },
    )


# -- one action as a form ----------------------------------------------------
#
# Create, edit, assign, comment and "change status with a reason" are all one
# thing: a permission, some fields, a governed command. The form is drawn from the
# declared fields; the post goes through ``run_action`` (permission, record,
# version, field checks, one-time key), keeps what was typed on an error, and a
# second send of the same form shows the first one's result.


def _next(request: Request) -> str:
    """Where to go after: a path on this site only (never an address someone
    typed into a link)."""
    return safe_next_url(request.query_params.get("next"), default="")


def _error_text(error: Any) -> str:
    word = getattr(error, "word", error)
    params = getattr(error, "params", {}) or {}
    if not isinstance(word, LocalizedText):
        word = ACTION_WORDS["refused"]  # text built in code is never drawn
    text = word.default
    for name, value in params.items():
        text = text.replace("{" + name + "}", str(value))
    return text


def _field_views(
    opened: Opened,
    request: Request,
    action: Any,
    values: Mapping[str, str],
    errors: Mapping[str, Any],
    current: Mapping[str, str] | None = None,
    record_id: str | None = None,
    moved: frozenset[str] = frozenset(),
    says: bool = False,
) -> list[dict[str, Any]]:
    """``says``: the form's own boxes also tell what choosing a record says."""
    registry = getattr(request.app.state, "record_registry", None)
    out: list[dict[str, Any]] = []
    marks: Mapping[str, tuple[str, ...]] = {}
    if action.code in ("create", "change"):
        item = resource_of(opened.spec.code)
        if item is not None:
            filled = {
                q.fills: q.name
                for q in asked_fields(opened.ctx, action, record_id)
                if q.fills
            }
            marks = box_marks(item.model.__kind__, company_needs(opened.ctx), filled)
    for f in asked_fields(opened.ctx, action, record_id):
        value = values.get(f.name, "")
        view: dict[str, Any] = {
            "name": f.name,
            "label": opened.label(f.label),
            # a typed number is text: a number box refuses decimals by itself
            "kind": "text" if f.value_type in ("decimal", "money") else f.kind,
            # a change form opens empty where the record is: that blocks nothing
            "required": f.required
            and (f.always or not (action.untouched is not None and not value)),
            "value": value,
            "help": opened.label(f.help) if f.help else "",
            "error": _error_text(errors[f.name]) if f.name in errors else "",
            "options": [],
            "text": "",
            "now": None,
            "narrow_url": "",
            "narrow_by": "",
            "needed": None,
        }
        if f.name in marks and not view["required"]:
            view["needed"] = " ".join(marks[f.name])
        if f.kind == "select":
            if record_id is None and isinstance(f.options, FormOptions):
                if by := f.options.narrowed_by:
                    asked_of = {"action": action.code, "record": ""}
                    view["narrow_by"] = by
                    view["narrow_url"] = (
                        f"{opened.links.choices(f.name)}?{urlencode(asked_of)}"
                    )
                    f = replace(f, options=f.options.given(values))
            view["options"] = _field_options(opened.ctx, f, opened.label, None)
            view["search_url"] = ""
            if isinstance(f.options, SearchedOptions):
                # what the box holds is drawn, however far down the list it is
                drawn = {code for code, _ in view["options"]}
                held = (value, (current or {}).get(f.name, ""))
                extra = [v for v in dict.fromkeys(held) if v and v not in drawn]
                if extra:
                    view["options"] = [
                        *view["options"],
                        *f.options.named(opened.ctx, extra),
                    ]
                if f.options.more(opened.ctx):
                    asked_of = {"action": action.code, "record": record_id or ""}
                    view["search_url"] = (
                        f"{opened.links.choices(f.name)}?{urlencode(asked_of)}"
                    )
                    # words that may not stand in an address
                    view["search_post"] = getattr(f.options, "by_post", False)
        unread = _unread(request, opened, f)
        if (
            current is not None
            and not unread  # what is saved there is not theirs to be told
            and f.name in current
            and (f.name in moved or not left_as_opened(f.kind, value, current[f.name]))
        ):
            # a colleague saved first: what is saved now, beside what was typed
            shown = current[f.name]
            if f.kind == "checkbox":
                view["options"] = [
                    ("1", opened.label(LocalizedText("datasets.yes", "Yes"))),
                    ("0", opened.label(LocalizedText("datasets.no", "No"))),
                ]
            view["now"] = next(
                (label for code, label in view["options"] if code == shown), shown
            )
        elif f.kind == "record" and registry and f.record:
            ref = registry.ref(opened.ctx, f.record, value) if value else None
            view["text"] = ref.label if ref else ""
            if ref is None:
                view["value"] = ""
        if says and (about := _about(opened, f)):
            asked_of = {"action": action.code, "record": record_id or ""}
            view["says_url"] = f"{opened.links.say(f.name)}?{urlencode(asked_of)}"
            view["says"] = _choice_words(request, opened, f, about, view["value"])
        if not _nothing_to_choose(f, view, unread):
            out.append(view)
    return out


def _unread(request: Request, opened: Opened, f: Any) -> bool:
    """An optional box that picks a record of a kind this person may not read."""
    registry = getattr(request.app.state, "record_registry", None)
    return bool(
        f.kind == "record"
        and f.record
        and not (f.required or f.always)
        and registry
        and f.record in registry.kinds()
        and not registry.may_read(opened.ctx, f.record)
    )


def _kept_unread(
    request: Request, opened: Opened, action: Any, record_id: str | None
) -> dict[str, str]:
    """What the record holds in the boxes this person is not shown, read here so
    a save never empties them."""
    if action.initial is None or not record_id:
        return {}
    names = [
        f.name
        for f in asked_fields(opened.ctx, action, record_id)
        if _unread(request, opened, f)
    ]
    if not names:
        return {}
    row = opened.spec.reader.records(opened.ctx, [record_id]).get(record_id)
    if row is None:
        return {}
    held = action_initial(opened.ctx, action, row)
    return {name: held[name] for name in names if held.get(name)}


def _nothing_to_choose(f: Any, view: Mapping[str, Any], unread: bool = False) -> bool:
    """A choice nobody has to make and nobody can make is not drawn: no
    choices, none to search or narrow to, nothing held and nothing to say. So is
    a box for a record of a kind the person may not read (``unread``)."""
    if unread:
        return not (view["needed"] or view["error"])
    return f.kind == "select" and not (
        f.required
        or f.always
        or view["needed"]
        or view["options"]
        or view["value"]
        or view["error"]
        or view["now"]
        or view["narrow_url"]
        or view.get("search_url")
    )


def _about(opened: Opened, f: Any) -> tuple[ChoiceSays, ...]:
    """What modules say of the record this box picks, by its kind."""
    kinds = {f.record, getattr(f.options, "code", None)} - {None}
    return declared_for(opened.spec.code, frozenset(kinds)) if kinds else ()


def _choice_words(
    request: Request,
    opened: Opened,
    f: Any,
    about: tuple[ChoiceSays, ...],
    chosen: str,
) -> list[str]:
    """The sentences about ``chosen``, only for a record the person may pick."""
    if not chosen:
        return []
    registry = getattr(request.app.state, "record_registry", None)
    if f.kind == "record":
        picks = bool(registry and registry.ref(opened.ctx, f.record, chosen))
    else:
        named = getattr(f.options, "named", None)
        offered = named(opened.ctx, [chosen]) if named else f.options(opened.ctx)
        picks = any(value == chosen for value, _ in offered)
    if not picks:
        return []
    return [opened.label(w) for w in sentences(opened.ctx, opened.holds, about, chosen)]


def _record_name(request: Request, opened: Opened, row: Mapping[str, Any]) -> str:
    """The record's own title, from the record declaration of this list."""
    registry = getattr(request.app.state, "record_registry", None)
    if registry:
        for kind in registry.kinds():
            spec = registry.get(kind)
            if spec.list_code == opened.spec.code:
                value = row.get(spec.title)
                if isinstance(value, Mapping):
                    value = value.get("label")
                return str(value) if value else ""
    return ""


def _draw_form(
    request: Request,
    opened: Opened,
    action: Any,
    *,
    values: Mapping[str, str],
    errors: Mapping[str, Any],
    key: str,
    version: str | None,
    status: int = 200,
    record: Mapping[str, Any] | None = None,
    current: Mapping[str, str] | None = None,
    changed: bool = False,
    said: str = "",
    problems: tuple[str, ...] = (),
    was: Mapping[str, str] | None = None,
    moved: frozenset[str] = frozenset(),
    rows: tuple[Rows, Rows] | None = None,
    preview: Any = None,
):
    pairs = {"key": key}
    if version is not None:
        pairs[VERSION_PARAM] = str(version)
    following = _next(request)
    if following:
        pairs["next"] = following
    name = _record_name(request, opened, record) if record is not None else ""
    head = (
        f"{opened.label(action.label)}: {name}" if name else opened.label(action.label)
    )
    trail = [(opened.label(opened.spec.title), opened.page_path)]
    if name:
        trail.append((name, following or opened.page_path))
    trail.append((opened.label(action.label), ""))
    effect = opened.label(action.confirm) if action.confirm else ""
    record_key = str(record["id"]) if record is not None else None
    said_set = action.held(opened.ctx, record_key) if action.held else ()
    if action.how is ActionKind.HARD and record is not None:
        # one count: what is shown is what the run is bound to
        counts = action.counts(opened.ctx, record)
        effect = _with_counts(opened, action, counts)
        pairs[COUNTED_PARAM] = counted_seal(
            opened.ctx, action.code, str(record["id"]), counts
        )
    views = _field_views(
        opened,
        request,
        action,
        values,
        errors,
        current,
        str(record["id"]) if record is not None else None,
        moved,
        says=True,
    )
    drawn = {view["name"] for view in views}
    parts = open_parts(request, opened, action.code)
    part_views: list[dict[str, Any]] = []
    own_errors = errors
    if parts is not None:
        if rows is None:
            rows = parts.stored(record_key)
        part_views = parts.views(
            record_key,
            *rows,
            errors,
            _field_views,
            _error_text,
            opened.label,
        )
        # a line's message stands on its line
        own_errors = {n: e for n, e in errors.items() if "." not in n}
    written = _line_boxes_of(opened, action)
    if action.line_rows is not None and record_key is not None:
        views = [view for view in views if view["name"] != "lines"]
        own = _own_line_view(opened, action, record_key, values.get("lines", ""))
        part_views = [*part_views, *([own] if own else [])]
    if written is not None and record_key is not None:
        views = [view for view in views if view["name"] != "lines"]
        part_views = [
            *part_views,
            _line_set_view(opened, *written, record_key, values.get("lines", "")),
        ]
    if (new := _adds_of(opened, action)) is not None:
        views = [view for view in views if view["name"] != "new_lines"]
        part_views = [
            *part_views,
            _new_line_view(
                opened,
                *new,
                values.get("new_lines", ""),
                errors,
                {"action": action.code, "record": record_key or ""},
            ),
        ]
        own_errors = {n: e for n, e in own_errors.items() if "." not in n}
    ticked = _many_of(opened, action)
    if ticked and (record_key is not None or action.on == "list"):
        views = [view for view in views if view["name"] not in ticked]
        # a tick question shows no message of its own: it is said above the form
        drawn -= set(ticked)
        ticks = [
            _tick_view(opened, name, asked, record_key or "", values.get(name, ""))
            for name, asked in ticked.items()
        ]
        # no box to tick: nothing is drawn, not an empty heading
        part_views = [*part_views, *(one for one in ticks if one["rows"])]
    if runs := _runs_of(opened, action):
        views = [view for view in views if view["name"] != "asked"]
        part_views = [
            *part_views,
            *_asked_views(opened, request, runs, values.get("asked", "")),
        ]
    drawn_form = render_page(
        request,
        "action_form.html",
        {
            "page_title": head,
            "title": head,
            "trail": trail,
            "changed": changed,
            "said": said,
            "held": [
                (
                    opened.label(label),
                    opened.label(ACTION_WORDS["set"]) if value is None else value,
                )
                for label, value in said_set
            ],
            "fields": views,
            # never with a value: a code is not put back into a form
            "own_code_label": opened.label(ACTION_WORDS["own_code"])
            if action.confirm_self
            else "",
            "parts": part_views,
            "preview": preview,
            "works_live": action.works_out is not None,
            "typing": _typing(request),
            # what each box opened with, to tell a touched one after a change
            "was": {
                name: text
                for name, text in (values if was is None else was).items()
                if name in drawn and record is not None
            },
            "problems": [
                *problems,
                # a box this person is not drawn can't carry its own message
                *(_error_text(own_errors[n]) for n in own_errors if n not in drawn),
            ],
            "post_url": f"{request.url.path}?{urlencode(pairs)}",
            "cancel_url": following or opened.page_path,
            "words": _words(opened),
            "invalid": bool(errors),
            # who will see it, in the action's own words and tone
            "effect": effect,
            "effect_tone": action.tone,
            "submit_label": opened.label(action.submit) if action.submit else "",
        },
        # a keystroke's answer is swapped in whatever it says
        200 if _typing(request) else status,
    )
    if action.confirm_self:
        drawn_form.headers["Cache-Control"] = "no-store"
    return drawn_form


#: The hidden boxes that carry what a form opened with.
WAS = "was."


def _resolve_record_fields(
    request: Request,
    opened: Opened,
    action: Any,
    form: Mapping[str, list[str]],
    record_id: str | None,
) -> dict[str, str]:
    """What was typed, with a lookup resolved: a record field posts the chosen id
    and the typed name; a name alone is accepted only when it names exactly one
    record the person may read."""
    asked = asked_fields(opened.ctx, action, record_id)
    if action.offered is None:
        values = {f.name: _one(form, f.name) for f in asked}
    else:
        # everything posted goes on: a field that was not offered refuses the
        # whole save; an unticked box sends nothing and is "not ticked"
        # as typed: a box nobody touched must compare equal to what it opened with
        values = {
            name: form[name][0].replace("\r\n", "\n") if form[name] else ""
            for name in form
            if name != "csrf_token" and not name.startswith(WAS)
        }
        values.update(
            {f.name: "0" for f in asked if f.kind == "checkbox" and f.name not in form}
        )
    for f in asked:
        if _unread(request, opened, f):
            values.setdefault(f.name, "")  # its box was not drawn
        if f.kind != "record" or values[f.name] or not f.record:
            continue
        if typed := _one(form, f.name + "_text"):
            values[f.name] = _looked_up(request, opened, f.record, typed)
    return values


def _looked_up(request: Request, opened: Opened, kind: str, typed: str) -> str:
    """The id of the one record the typed name finds; else the name, which the
    field check refuses."""
    registry = getattr(request.app.state, "record_registry", None)
    if not registry or kind not in registry.kinds():
        return ""
    search = registry.get(kind).search
    if search is None:
        return ""
    found = [r for r in search(opened.ctx, typed, 5) if r.label == typed]
    found = found or list(search(opened.ctx, typed, 2))
    return found[0].id if len(found) == 1 else typed


def _line_boxes_of(opened: Opened, action: Any) -> tuple[Any, str] | None:
    """The record and action code, when this action writes on the lines."""
    item = resource_of(opened.spec.code)
    if item is None or action.code not in item.line_asks:
        return None
    return item, action.code


def _line_set_view(
    opened: Opened, item: Any, code: str, record_id: str, typed: str
) -> dict[str, Any]:
    """A box per line and field, opened with what the line holds."""
    try:
        given = {row["id"]: row for row in json.loads(typed or "[]")}
    except (ValueError, TypeError, KeyError):
        given = {}
    line, boxes = item.line_asks[code]
    codes = frozenset((*opened.ctx.permissions, line.model.__kind__.read))
    ctx = replace(
        opened.ctx, permissions=frozenset(c for c in codes if opened.holds(c))
    )
    rows = []
    for number, row in enumerate(line_set_rows(ctx, item, code, record_id)):
        shown = {**row, **given.get(row["id"], {})}
        fields = []
        for name, (asked, _) in boxes.items():
            options = (
                _field_options(ctx, asked, opened.label, None)
                if asked.kind == "select"
                else []
            )
            fields.append(
                {
                    "name": f"lv-{number}-{name}",
                    "label": f"{row['_title']}: {opened.label(asked.label)}",
                    "kind": "text"
                    if asked.value_type in ("decimal", "money")
                    else asked.kind,
                    "required": False,
                    "value": shown.get(name, ""),
                    "error": "",
                    "options": options,
                    "search_url": "",
                    "text": "",
                    "now": None,
                }
            )
        rows.append(
            {
                "number": number,
                "fields": fields,
                "hidden": [
                    (f"lv-{number}-id", row["id"]),
                    (f"lv-{number}-version", row["version"]),
                ],
                "removed": False,
                "changed": False,
            }
        )
    return {
        "code": "lines",
        "title": opened.label(opened.spec.title),
        "lines": False,
        "rows": rows,
        "totals": [],
    }


def _own_line_view(
    opened: Opened, action: Any, record_id: str, typed: str
) -> dict[str, Any] | None:
    """The boxes of an action that names its own lines (``line_rows``)."""
    try:
        given = {row["id"]: row for row in json.loads(typed or "[]")}
    except (ValueError, TypeError, KeyError):
        given = {}
    rows = []
    for number, line in enumerate(action.line_rows(opened.ctx, record_id)):
        shown = given.get(line.id, {})
        boxes = (
            ("amount", "allowed_amount", line.allowed),
            ("why", "why_lowered", ""),
        )
        rows.append(
            {
                "number": number,
                "fields": [
                    {
                        "name": f"lv-{number}-{name}",
                        "label": f"{line.title}: {opened.words.mine(word)}",
                        "kind": "text",
                        "required": False,
                        "value": shown.get(name, start),
                        "error": "",
                        "options": [],
                        "search_url": "",
                        "text": "",
                        "now": None,
                    }
                    for name, word, start in boxes
                ],
                "hidden": [
                    (f"lv-{number}-id", line.id),
                    (f"lv-{number}-version", line.allowed),
                ],
                "removed": False,
                "changed": False,
            }
        )
    if not rows:
        return None
    return {
        "code": "lines",
        "title": opened.label(action.label),
        "lines": False,
        "rows": rows,
        "totals": [],
    }


def _adds_of(opened: Opened, action: Any) -> tuple[Any, Mapping[str, Any]] | None:
    """The line kind and boxes, when this action makes new lines."""
    item = resource_of(opened.spec.code)
    return None if item is None else item.line_adds.get(action.code)


def _line_ctx(opened: Opened, line: Any) -> Any:
    """The person's context with what they hold of the line's records."""
    codes = frozenset((*opened.ctx.permissions, line.model.__kind__.read))
    return replace(
        opened.ctx, permissions=frozenset(c for c in codes if opened.holds(c))
    )


def _new_line_option(
    opened: Opened,
    ctx: Any,
    name: str,
    asked: Any,
    value: str,
    asked_of: Mapping[str, str],
) -> dict[str, Any]:
    """The choices of one box of a new line, with a search where there are more."""
    if asked.kind != "select":
        return {"options": [], "search_url": ""}
    options = _field_options(ctx, asked, opened.label, None)
    if not isinstance(asked.options, SearchedOptions):
        return {"options": options, "search_url": ""}
    if value and value not in {code for code, _ in options}:
        options = [*options, *asked.options.named(ctx, [value])]
    url = ""
    if asked.options.more(ctx):
        url = f"{opened.links.choices(f'new.{name}')}?{urlencode(asked_of)}"
    return {"options": options, "search_url": url}


def _new_line_view(
    opened: Opened,
    line: Any,
    boxes: Mapping[str, Any],
    typed: str,
    errors: Mapping[str, Any],
    asked_of: Mapping[str, str],
) -> dict[str, Any]:
    """A row of boxes per new line; one empty row to start with."""
    try:
        given = [dict(row) for row in json.loads(typed or "[]")] or [{}]
    except (ValueError, TypeError):
        given = [{}]
    ctx = _line_ctx(opened, line)
    rows = []
    for number, row in enumerate(given):
        fields = []
        for name, asked in boxes.items():
            error = errors.get(f"new_lines.{number}.{name}")
            if not fields and not number:  # "none given" stands on the first box
                error = error or errors.get("new_lines")
            fields.append(
                {
                    "name": f"nl-{number}-{name}",
                    "label": opened.label(asked.label),
                    "kind": "text"
                    if asked.value_type in ("decimal", "money")
                    else asked.kind,
                    "required": False,
                    "value": row.get(name, ""),
                    "error": _error_text(error) if error else "",
                    **_new_line_option(
                        opened, ctx, name, asked, row.get(name, ""), asked_of
                    ),
                    "text": "",
                    "now": None,
                }
            )
        rows.append(
            {
                "number": number,
                "fields": fields,
                "hidden": [],
                "removed": False,
                "changed": False,
            }
        )
    return {
        "code": "new_lines",
        "title": opened.label(line.kind.declared.spec.title),
        "lines": False,
        "adds": True,
        "rows": rows,
        "totals": [],
    }


def _posted_new(
    form: Mapping[str, list[str]], *, keep_empty: bool
) -> dict[str, list[str]]:
    """The new lines' boxes as the one value the action takes; a row left empty
    makes no line."""
    rows: dict[int, dict[str, str]] = {}
    rest = {}
    for name, value in form.items():
        what, number, field = [*name.split("-", 2), "", ""][:3]
        if what == "nl" and number.isdigit():
            rows.setdefault(int(number), {})[field] = value[0] if value else ""
        else:
            rest[name] = value
    kept = [rows[n] for n in sorted(rows) if keep_empty or any(rows[n].values())]
    if keep_empty:
        kept.append({})
    rest["new_lines"] = [json.dumps(kept)]
    return rest


def _runs_of(opened: Opened, action: Any) -> tuple[tuple[str, Any], ...]:
    """What this action runs on other records, asked on the same screen."""
    item = resource_of(opened.spec.code)
    if item is None:
        return ()
    steps = item.model.__kind__.lifecycle.actions
    return next((s.runs for s in steps if s.code == action.code), ())


def _asked_views(
    opened: Opened,
    request: Request,
    runs: Sequence[tuple[str, Any]],
    typed: str,
) -> list[dict[str, Any]]:
    """A block per asked action, with the questions this one doesn't fill."""
    try:
        given = json.loads(typed or "{}")
    except ValueError:
        given = {}
    blocks = []
    for number, (command, said) in enumerate(runs):
        item, fields = unfilled(command, said)
        if item is None:
            continue
        code = command.rsplit(".", 1)[1]
        other = item.kind.declared.spec.action(code)
        if other.offered is not None:
            names = set(other.offered(opened.ctx, None))
            fields = tuple(f for f in fields if f.name in names)
        if not fields:
            continue
        other = replace(other, fields=fields, offered=None, how=None, untouched=None)
        views = _field_views(
            opened, request, other, given.get(command, {}), {}, None, None
        )
        for view in views:
            view["name"] = f"asked-{number}-{view['name']}"
            view["search_url"] = view["narrow_url"] = ""
        row = {
            "number": 0,
            "fields": views,
            "hidden": [],
            "removed": False,
            "changed": False,
        }
        blocks.append(
            {
                "code": f"asked-{number}",
                "title": f"{opened.label(other.label)}: {item.model.__kind__.name}",
                "lines": False,
                "rows": [row],
                "totals": [],
            }
        )
    return blocks


def _posted_asked(
    form: Mapping[str, list[str]], runs: Sequence[tuple[str, Any]]
) -> dict[str, list[str]]:
    """The asked blocks' boxes as the one value the action takes."""
    out = {k: v for k, v in form.items() if not k.startswith("asked-")}
    given: dict[str, dict[str, str]] = {}
    for name, held in form.items():
        if not name.startswith("asked-"):
            continue
        _, number, field = name.split("-", 2)
        if number.isdigit() and int(number) < len(runs) and held[0] != "":
            given.setdefault(runs[int(number)][0], {})[field] = held[0]
    out["asked"] = [json.dumps(given)]
    return out


def _many_of(opened: Opened, action: Any) -> dict[str, Any]:
    """The questions of this action that take several answers."""
    item = resource_of(opened.spec.code)
    found: dict[str, Any] = {} if item is None else many_asked(item, action.code)
    words = {f.name: f.label.default for f in action.fields}
    for name, of in action.ticks:
        found[name] = Suggested(words[name], _asked_of(of), many=True)
    return found


def _asked_of(of: Callable[[Any], Sequence[Any]]) -> Callable[[Any, UUID], Any]:
    return lambda ctx, record_id: of(ctx)


def _tick_view(
    opened: Opened, name: str, asked: Any, record_id: str, typed: str
) -> dict[str, Any]:
    """A box per suggestion, asked afresh each time the form is drawn."""
    try:
        chosen = set(json.loads(typed or "[]"))
    except (ValueError, TypeError):
        chosen = set()
    rows = [
        {
            "number": number,
            "fields": [
                {
                    "name": f"pick-{name}-{number}",
                    "label": one.words,
                    "kind": "checkbox",
                    "value": "1" if one.value in chosen else "",
                    "error": "",
                    "required": False,
                    "now": None,
                }
            ],
            "hidden": [(f"pickv-{name}-{number}", one.value)],
            "removed": False,
            "changed": False,
        }
        # a new one has no record yet: a declared tick box asks about none
        for number, one in enumerate(
            asked.of(opened.ctx, UUID(record_id) if record_id else UUID(int=0))
        )
    ]
    return {
        "code": name,
        "title": opened.label(LocalizedText(f"ask.{name}", asked.label)),
        "lines": False,
        "rows": rows,
        "totals": [],
    }


def _posted_picks(form: Mapping[str, list[str]], names: Any) -> dict[str, list[str]]:
    """The ticked boxes as the one value each question takes."""
    rest = {
        key: value
        for key, value in form.items()
        if not key.startswith(("pick-", "pickv-"))
    }
    for name in names:
        head = f"pickv-{name}-"
        rest[name] = [
            json.dumps(
                [
                    form[key][0]
                    for key in form
                    if key.startswith(head)
                    and f"pick-{name}-{key.removeprefix(head)}" in form
                ]
            )
        ]
    return rest


def _posted_lines(form: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """The line boxes as the one value the action takes."""
    rows: dict[int, dict[str, str]] = {}
    rest = {}
    for name, value in form.items():
        what, number, field = [*name.split("-", 2), "", ""][:3]
        if what == "lv" and number.isdigit():
            rows.setdefault(int(number), {})[field] = value[0] if value else ""
        else:
            rest[name] = value
    rest["lines"] = [json.dumps([rows[n] for n in sorted(rows)])]
    return rest


#: The second box of a hidden answer.
AGAIN = "__again"


#: A keystroke asking what the action comes to, not a press.
WHILE_TYPING: str = "x-works-out"


def _typing(request: Request) -> bool:
    return request.headers.get(WHILE_TYPING) == "1"


def _seal_for(request: Request, action: Any, seal: str) -> str | None:
    """The confirmation a post carries. A keystroke carries none, whatever the
    form holds, so it can only ever show; ``None``: it may not ask at all."""
    if not _typing(request):
        return seal
    return "" if action.works_out is not None else None


def _run_form(
    request: Request,
    opened: Opened,
    action: Any,
    record_id: str,
    form: Mapping[str, list[str]],
) -> Response:
    key = request.query_params.get(KEY_PARAM) or ""
    version = request.query_params.get(VERSION_PARAM)
    parts = open_parts(request, opened, action.code)
    rows: tuple[Rows, Rows] | None = None
    button = ""
    # what the person confirmed; empty: show them first
    seal = _seal_for(request, action, _one(form, "_seal"))
    if seal is None:
        return not_available()
    # out of the post before anything reads or keeps what was typed
    own_code = _one(form, OWN_CODE_FIELD) if action.confirm_self else ""
    held_back = ("_seal", OWN_CODE_FIELD) if action.confirm_self else ("_seal",)
    form = {name: value for name, value in form.items() if name not in held_back}
    if _line_boxes_of(opened, action) is not None or (
        action.line_rows is not None and any(n.startswith("lv-") for n in form)
    ):
        form = _posted_lines(form)
    another = False  # the button that only asks for one more row
    if _adds_of(opened, action) is not None:
        another = _one(form, "_line") == "add:new_lines"
        form = {name: value for name, value in form.items() if name != "_line"}
        form = _posted_new(form, keep_empty=another)
    if ticked := _many_of(opened, action):
        form = _posted_picks(form, ticked)
    if runs := _runs_of(opened, action):
        form = _posted_asked(form, runs)
    repeated = {
        name.removesuffix(AGAIN): held[0]
        for name, held in form.items()
        if name.endswith(AGAIN)
    }
    form = {name: held for name, held in form.items() if not name.endswith(AGAIN)}
    try:
        if parts is not None:
            form, posted, button = parts.split(form)
            rows = parts.posted(posted, _resolve_record_fields)
        values = _resolve_record_fields(
            request, opened, action, form, record_id or None
        )
        kept = {
            name: held
            for name, held in _kept_unread(
                request, opened, action, record_id or None
            ).items()
            if not values.get(name, "").strip()
        }
        values.update(kept)
    except ActionNotFound:
        return not_available()
    if not key or (action.on == "record" and version is None):
        return notice(opened, opened.words.mine("not_allowed"), 400)
    was = {
        name.removeprefix(WAS): form[name][0].replace("\r\n", "\n")
        for name in form
        if name.startswith(WAS)
    }

    def shown(fresh: bool = False) -> Mapping[str, Any] | None:
        if action.on != "record":
            return None
        try:
            return opened.spec.reader.records(opened.ctx, [record_id]).get(record_id)
        except Exception:
            if fresh:
                return None
            raise

    def again(status: int, **more: Any) -> Response:
        """The form once more, with what was typed."""
        given: dict[str, Any] = {
            "values": {k: v for k, v in values.items() if k not in hidden},
            "errors": {},
            "key": key,
            "version": version,
            "record": shown(),
            "was": was,
            "rows": rows,
            **more,
        }
        return _draw_form(request, opened, action, status=status, **given)

    # typed twice, and never put back into a form
    hidden = [f.name for f in action.fields if f.kind == "password"]

    def colleague() -> Response:
        """Changed since it was shown: a box the person touched keeps what was
        typed, every other one takes what is stored now."""
        fresh = shown(fresh=True)
        if fresh is None:
            return notice(opened, opened.words.mine("form_changed"), 409)
        current = action_initial(opened.ctx, action, fresh)
        kinds = {f.name: f.kind for f in action.fields}
        typed = {
            name: current[name]
            if name in current
            and name in was
            and left_as_opened(kinds.get(name, "text"), value, was[name])
            else value
            for name, value in values.items()
        }
        return again(
            409,
            rows=None
            if parts is None or rows is None
            else parts.after_conflict(record_id or None, *rows),
            values=typed,
            key=uuid4().hex,
            version=str(fresh.get("version")),
            record=fresh,
            current=current,
            was=current,
            moved=frozenset(
                name
                for name in current
                if name in was
                and not left_as_opened(
                    kinds.get(name, "text"), was[name], current[name]
                )
            ),
            changed=True,
        )

    if differing := [n for n in hidden if values.get(n) != repeated.get(n)]:
        word = FIELD_ERROR_WORDS["not_same"]
        return again(400, errors={n: FieldError(word) for n in differing})

    if another:
        return again(200)

    if parts is not None and rows is not None and button:
        # a button that only changes which lines the form shows
        rows = (parts.pressed(rows[0], button), rows[1])
        return again(200)

    def head() -> str | None:
        done = run_action(
            opened.ctx,
            opened.spec,
            action.code,
            record_id,
            values,
            version,
            key=key,
            records=getattr(request.app.state, "record_registry", None) or None,
            counted=request.query_params.get(COUNTED_PARAM),
            own_code=own_code,
            kept=kept,
        )
        if done.replayed and action.shows_once:
            seen_before.append(True)
        made = getattr(done, "record_id", None)
        if made and not record_id:
            opens.append(made)
        return record_id or made

    opens: list[str] = []  # what a list action made
    seen_before: list[bool] = []  # the value was shown by the first press
    try:
        with referenced_errors(), asking(seal), taking() as files:
            if parts is None or rows is None:
                head()
            else:
                save_parts(
                    parts.ctx,
                    parts.item,
                    record_id or None,
                    head,
                    rows[0],
                    {code: found[0] for code, found in rows[1].items()},
                    key=key,
                    ordered=True,
                )
    except (ActionNotFound, ActionForbidden):
        return not_available()
    except PreviewAsked as shown_first:  # before RecordChanged, which it is
        said = opened.words.mine("preview_differs") if shown_first.differs else ""
        return again(
            409 if shown_first.differs else 200,
            preview=shown_first.preview,
            said=said,
        )
    except PreviewRefused:
        return again(409, problems=(opened.words.mine("preview_refused"),))
    except FieldErrors as exc:
        # a command's own field errors carry no typed values
        return again(400, values=exc.values or values, errors=exc.errors)
    except NothingChanged:
        return again(200, said=opened.label(ACTION_WORDS["nothing_changed"]))
    except (AlreadySent, IdempotencyConflict):
        if action.on == "record":
            return colleague()
        return again(
            409, key=uuid4().hex, said=opened.label(ACTION_WORDS["already_saved"])
        )
    except ActionRefused as exc:
        if exc.word is None:
            return _refused_action(opened, exc)
        return again(409, problems=(opened.label(exc.word),))
    except RecordChanged:
        return colleague()
    except ReferencedError as exc:
        word = opened.label(ACTION_WORDS["failed"])
        return again(500, problems=(word.replace("{reference}", exc.reference),))
    if files:
        return _given(opened, files[0])
    if seen_before:
        return notice(opened, opened.label(ACTION_WORDS["already_shown"]), 409)
    if opens and opened.spec.row_page is not None and not _next(request):
        page = row_page_path(request, opened.owner, *opened.spec.row_page, opens[0])
        return _redirect(page)
    return _redirect(_next(request) or opened.page_path)


def _list_action(opened: Opened, code: str) -> Any | None:
    action = next((a for a in opened.spec.actions if a.code == code), None)
    if action is None or action.on != "list" or not may_open(opened, action):
        return None
    return action


@router.get("/{code}/form/{action}", name="list_form", response_model=None)
def list_form(
    request: Request,
    code: str,
    action: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    opened = open_list(request, db, tenant, party, code)
    spec_action = _list_action(opened, action) if opened else None
    if opened is None or spec_action is None:
        return not_available()
    try:
        asked_fields(opened.ctx, spec_action)
    except ActionNotFound:  # nobody with these rights could complete it
        return not_available()
    start = spec_action.start(opened.ctx) if spec_action.start else {}
    values = {
        f.name: request.query_params.get(f.name, start.get(f.name, f.default))
        for f in spec_action.fields
    }
    return _draw_form(
        request,
        opened,
        spec_action,
        values=values,
        errors={},
        key=uuid4().hex,
        version=None,
    )


@router.post("/{code}/form/{action}", name="list_form_run", response_model=None)
def list_form_run(
    request: Request,
    code: str,
    action: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    opened = open_list(request, db, tenant, party, code)
    spec_action = _list_action(opened, action) if opened else None
    if opened is None or spec_action is None:
        return not_available()
    return _run_form(request, opened, spec_action, "", form)


@router.get(
    "/{code}/form/{action}/{record_id}", name="list_form_record", response_model=None
)
def list_form_record(
    request: Request,
    code: str,
    action: str,
    record_id: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _single(request, code, action, record_id, db, tenant, party)
    if found is None:
        return not_available()
    opened, spec_action, record = found
    if refused := _own_refused(opened, spec_action, record_id, party):
        return refused
    if not spec_action.applies(record):
        return notice(opened, opened.words.mine("not_allowed"), 409)
    return _draw_form(
        request,
        opened,
        spec_action,
        values=action_initial(opened.ctx, spec_action, record),
        errors={},
        key=uuid4().hex,
        version=str(record.get("version")),
        record=record,
    )


@router.post(
    "/{code}/form/{action}/{record_id}",
    name="list_form_record_run",
    response_model=None,
)
def list_form_record_run(
    request: Request,
    code: str,
    action: str,
    record_id: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _single(request, code, action, record_id, db, tenant, party)
    if found is None:
        return not_available()
    opened, spec_action, _record = found
    if refused := _own_refused(opened, spec_action, record_id, party):
        return refused
    return _run_form(request, opened, spec_action, record_id, form)


# -- searched choices ---------------------------------------------------------


@router.get("/{code}/choices/{key}", name="list_choices", response_model=None)
def list_choices(
    request: Request,
    code: str,
    key: str,
    q: str = "",
    action: str = "",
    record: str = "",
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    """The options of one filter that match ``q``, of the records this person
    may see; with ``action``, of one box of that form."""
    words = q.replace("\x00", "").strip()[:100]
    if action:
        return _form_choices(
            request, code, action, record, key, words, db, tenant, party
        )
    opened = open_list(request, db, tenant, party, code)
    flt = (
        next((f for f in opened.spec.filters if f.key == key), None) if opened else None
    )
    if (
        opened is None
        or flt is None
        or (flt.permission and not opened.ctx.can(flt.permission))
        or not isinstance(flt.options, SearchedOptions)
    ):
        return not_available()
    try:
        found = (
            flt.options.find(opened.ctx, words)
            if words
            else filter_options(opened.ctx, flt)
        )
    except QueryRefused:  # words no search can take
        return not_available()
    return _choices([("", "All"), *found])


@router.post("/{code}/choices/{key}", name="list_choices_asked", response_model=None)
async def list_choices_asked(
    request: Request,
    code: str,
    key: str,
    action: str = "",
    record: str = "",
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    """The same for a box whose words travel by POST, asked on Enter or Find."""
    given = {k: str(v) for k, v in (await request.form()).items()}
    words = given.get("q", "").replace("\x00", "").strip()[:100]
    return await run_in_threadpool(
        _form_choices,
        request,
        code,
        action,
        record,
        key,
        words,
        db,
        tenant,
        party,
        given,
    )


def _choices(options: list[tuple[str, str]], chosen: str = "") -> Response:
    return HTMLResponse(
        "".join(
            f'<option value="{escape(value)}"'
            f"{' selected' if chosen and value == chosen else ''}>"
            f"{escape(name)}</option>"
            for value, name in options
        ),
        headers=NO_STORE,
    )


def _form_box(
    request: Request,
    code: str,
    action_code: str,
    record_id: str,
    db: Session,
    tenant: Tenant,
    party: Party,
) -> tuple[Opened, tuple[Any, ...]] | None:
    """The list and the boxes of one form, where this person may draw it."""
    if record_id:
        found = _single(request, code, action_code, record_id, db, tenant, party)
        if found is None:
            return None
        opened, action, row = found
        if _own_refused(opened, action, record_id, party) or not action.applies(row):
            return None
    else:
        listed = open_list(request, db, tenant, party, code)
        action = _list_action(listed, action_code) if listed else None
        if listed is None or action is None:
            return None
        opened = listed
    try:
        return opened, asked_fields(opened.ctx, action, record_id or None)
    except ActionNotFound:
        return None


def _form_choices(
    request: Request,
    code: str,
    action_code: str,
    record_id: str,
    key: str,
    words: str,
    db: Session,
    tenant: Tenant,
    party: Party,
    given: Mapping[str, str] | None = None,
) -> Response:
    """The same checks as drawing the form: its right, the record, the box.
    ``given`` is what a POST sent; without it a by-POST box finds nothing."""
    drawn = _form_box(request, code, action_code, record_id, db, tenant, party)
    if drawn is None:
        return not_available()
    opened, fields = drawn
    action = next(a for a in opened.spec.actions if a.code == action_code)
    held, ctx = key, opened.ctx
    options = next((f.options for f in fields if f.name == key), None)
    # "new.<name>": a box of the new lines the action makes
    if key.startswith("new.") and (new := _adds_of(opened, action)) is not None:
        held = key.removeprefix("new.")
        line, boxes = new
        options = getattr(boxes.get(held), "options", None)
        ctx = _line_ctx(opened, line)
    if not isinstance(options, SearchedOptions):
        return not_available()
    if not record_id and isinstance(options, FormOptions) and options.narrowed_by:
        by = options.narrowed_by
        chosen = request.query_params.get(by, "")
        typed = request.query_params.get(f"{by}_text", "")
        named = next((f.record for f in fields if f.name == by and f.record), "")
        if not chosen and typed and named:
            chosen = _looked_up(request, opened, named, typed)
        options = options.given({by: chosen})
    if given is None and getattr(options, "by_post", False):
        words = ""
    offered = list(options.find(ctx, words) if words else options(ctx))
    # a line's box sends what it holds under its own, longer, name
    chosen = next(
        (
            value
            for name, value in (
                request.query_params if given is None else given
            ).items()
            if name == held
            or (name.startswith(("line-", "nl-")) and name.endswith(f"-{held}"))
        ),
        "",
    )
    if chosen and chosen not in {value for value, _ in offered}:
        offered = [*options.named(ctx, [chosen]), *offered]
    return _choices([("", ""), *offered], chosen)


@router.get("/{code}/says/{key}", name="list_says", response_model=None)
def list_says(
    request: Request,
    code: str,
    key: str,
    action: str = "",
    record: str = "",
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    """What the record chosen in one box of a form says, with the checks of
    drawing that form."""
    found = _form_box(request, code, action, record, db, tenant, party)
    if found is None:
        return not_available()
    opened, fields = found
    f = next((one for one in fields if one.name == key), None)
    if f is None or not (about := _about(opened, f)):
        return not_available()
    chosen = request.query_params.get(key, "")
    typed = request.query_params.get(f"{key}_text", "")
    if not chosen and typed and f.record:
        chosen = _looked_up(request, opened, f.record, typed)
    return HTMLResponse(
        "".join(
            f'<p class="dmui-record-note">{escape(text)}</p>'
            for text in _choice_words(request, opened, f, about, chosen)
        ),
        headers=NO_STORE,
    )


# -- hidden passwords and keys ------------------------------------------------
# A hidden field has a page of its own: its value never passes the general form,
# whose values are drawn again on an error and fingerprinted for a second send.


def _secret_page(
    request: Request,
    code: str,
    record_id: str,
    name: str,
    db: Session,
    tenant: Tenant,
    party: Party,
) -> tuple[Opened, Any, Any, Any] | None:
    """(list, resource, context, the field's state), or ``None`` (the plain 404)."""
    opened = open_list(request, db, tenant, party, code)
    item = resource_of(code) if opened else None
    if opened is None or item is None or name not in secret_fields(item):
        return None
    ctx = secret_context(opened, opened.ctx, item)
    try:
        states = secret_states(ctx, item, record_id)
    except (ActionNotFound, ActionForbidden):
        return None
    state = next(s for s in states if s.name == name)
    if not (state.may_change or state.may_show):
        return None
    return opened, item, ctx, state


def _draw_secret(
    request: Request,
    opened: Opened,
    ctx: Any,
    record_id: str,
    state: Any,
    *,
    status: int = 200,
    shown: str | None = None,
    problem: str = "",
) -> Response:
    version = opened.spec.version
    assert version is not None and version.read is not None
    back = _next(request) or opened.page_path
    return render_page(
        request,
        "secret.html",
        {
            "page_title": state.label,
            "title": state.label,
            "state": state,
            "shown": shown,
            "problem": problem,
            "reason_needed": show_reason_needed(opened.db, opened.tenant.id),
            "version": version.read(ctx, record_id),
            "post_url": opened.links.secret("secret", record_id, state.name, back),
            "show_url": opened.links.secret("secret_show", record_id, state.name, back),
            "cancel_url": back,
            "words": _words(opened),
        },
        status,
    )


@router.get(
    "/{code}/secret/{record_id}/{name}", name="list_secret", response_model=None
)
def list_secret(
    request: Request,
    code: str,
    record_id: str,
    name: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _secret_page(request, code, record_id, name, db, tenant, party)
    if found is None:
        return not_available()
    opened, _item, ctx, state = found
    return _draw_secret(request, opened, ctx, record_id, state)


@router.post(
    "/{code}/secret/{record_id}/{name}",
    name="list_secret_run",
    response_model=None,
)
def list_secret_run(
    request: Request,
    code: str,
    record_id: str,
    name: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _secret_page(request, code, record_id, name, db, tenant, party)
    if found is None:
        return not_available()
    opened, item, ctx, state = found
    # as typed: spaces belong to a password
    value = None if "clear" in form else (form.get("value") or [""])[0]
    try:
        write_secret(ctx, item, record_id, name, value, _one(form, "version") or None)
    except (ActionNotFound, ActionForbidden):
        return not_available()
    except RecordChanged:
        said = opened.words.mine("set_changed")
        return _draw_secret(
            request, opened, ctx, record_id, state, status=409, problem=said
        )
    except (FieldErrors, ActionRefused):
        said = opened.words.mine("form_invalid")
        return _draw_secret(
            request, opened, ctx, record_id, state, status=400, problem=said
        )
    return _redirect(_next(request) or opened.page_path)


@router.post(
    "/{code}/secret/{record_id}/{name}/show",
    name="list_secret_show",
    response_model=None,
)
def list_secret_show(
    request: Request,
    code: str,
    record_id: str,
    name: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    found = _secret_page(request, code, record_id, name, db, tenant, party)
    if found is None:
        return not_available()
    opened, item, ctx, state = found
    try:
        value = show_secret(ctx, item, record_id, name, _one(form, "reason"))
    except ShowReasonNeeded:
        said = opened.words.mine("secret_reason_needed")
        return _draw_secret(
            request, opened, ctx, record_id, state, status=400, problem=said
        )
    except (ActionNotFound, ActionForbidden):
        return not_available()
    except ActionRefused as exc:
        return _refused_action(opened, exc)
    return _draw_secret(request, opened, ctx, record_id, state, shown=value)


# -- personal columns ---------------------------------------------------------


@router.post("/{code}/views", name="list_views", response_model=None)
def list_views(
    request: Request,
    code: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    """Keep or remove one saved view of the list as it is filtered now."""
    opened = open_list(request, db, tenant, party, code)
    if opened is None:
        return not_available()
    try:
        params = parse_qsl(_one(form, "query"), keep_blank_values=True)
        removing = bool(_one(form, "remove"))
        kept = ""
        if not removing:  # a view this person can no longer read can still go
            query = opened.strict_query(params)
            kept = query.url(opened.page_path).partition("?")[2]
        saved_views.change(
            db,
            tenant.id,
            party.id,
            opened.spec.columns,
            name=_one(form, "name"),
            query=kept,
            role=_one(form, "role"),
            remove=removing,
            manages=opened.holds(saved_views.MANAGE),
        )
    except (ValueError, WordingError):
        return notice(opened, opened.words.mine("views_invalid"), 422)
    return _redirect(f"{opened.page_path}?{kept}" if kept else opened.page_path)


@router.post("/{code}/columns", name="list_columns", response_model=None)
def list_columns(
    request: Request,
    code: str,
    form: dict[str, list[str]] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    return _save_columns(request, code, db, tenant, party, form)


def _save_columns(
    request: Request,
    code: str,
    db: Session,
    tenant: Tenant,
    party: Party,
    form: dict[str, list[str]],
) -> Response:
    opened = open_list(request, db, tenant, party, code)
    if opened is None:
        return not_available()
    visible = {
        c.key
        for c in opened.catalogue.columns
        if c.permission is None or opened.holds(c.permission)
    }
    try:
        if _one(form, "reset"):
            choice: dict[str, Any] = {}
        else:
            keys = [k for k in form.get("columns", []) if k in visible]
            move = _one(form, "move")
            if move:
                key, _, direction = move.partition(":")
                if direction in ("up", "down"):
                    keys = move_column(keys, key, direction)  # type: ignore[arg-type]
            for column in opened.catalogue.columns:
                if column.required and column.key in visible and column.key not in keys:
                    keys.insert(0, column.key)
            # what the person already chose (order of rows, size) stays unless asked
            choice = dict(
                load_personal_columns_choice(
                    db, tenant.id, party.id, opened.spec.columns
                )
            )
            choice["columns"] = list(dict.fromkeys(keys))
            size = _one(form, "page_size")
            if size:
                choice["page_size"] = int(size) if size.isdigit() else -1
        # The person is the signed-in one, from the session; never a form value.
        save_personal_columns(
            db,
            opened.wording,
            opened.spec.columns,
            tenant_id=tenant.id,
            person_id=party.id,
            choice=choice,
        )
    except WordingError:
        return notice(opened, opened.words.mine("columns_invalid"), 422)
    try:
        query = opened.query(_preserved(form))
        return _redirect(query.url(opened.page_path))
    except ValueError:
        return _redirect(opened.page_path)


def _preserved(form: Mapping[str, list[str]]) -> list[tuple[str, str]]:
    reserved = {
        "columns",
        "move",
        "save",
        "reset",
        "csrf_token",
        "code",
        "page_size",
    }
    return [(k, v) for k, values in form.items() if k not in reserved for v in values]

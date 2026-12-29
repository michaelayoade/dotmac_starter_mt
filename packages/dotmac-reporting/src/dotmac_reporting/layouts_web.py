"""The layout screens: list, editor, preview, history and making a file.

Thin adapter over ``layouts``: no queries here. The editor is one form; a
column's place is a number, so reordering needs no script.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, date
from typing import Any
from uuid import UUID

from dotmac_kernel.datasets import ColumnType, Use, Viewer
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.list_export import ExportChanged, ExportRefused
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from dotmac_reporting import exports, figures, layouts
from dotmac_reporting.access import may_filter
from dotmac_reporting.datasets import find_dataset
from dotmac_reporting.errors import (
    LayoutRefused,
    ReportingConflict,
    ReportingNotFound,
    ReportingRefused,
)
from dotmac_reporting.layout_spec import (
    DATE_PATTERNS,
    EMPTY_RULES,
    EXCEL_FORMATS,
    Target,
    differences,
    field_labels,
)
from dotmac_reporting.web import (
    _T,
    _Caller,
    _caller,
    _form,
    _href,
    _unavailable,
)

router = APIRouter(prefix="/reports", tags=["web"])

_NUMBERS = ("zeros", "decimals", "max_length", "width")
_NUMERIC = (ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY)
_DATES = (ColumnType.DATE, ColumnType.DATETIME)
_TICKS = ("capitals", "excel_text")
_TEXTS = ("without", "date", "excel_format")


def _manager(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(layouts.MANAGE)),
) -> _Caller:
    return _caller(request, db, tenant, party)


# -- the form and the stored spec ---------------------------------------------


def spec_of(form: Mapping[str, str], target: Target | None = None) -> dict[str, Any]:
    """The editor's fields as a spec; ``canonical`` checks it. What does not fit
    the chosen file type, or the chosen field's type, is left out: the page hid
    it, so nothing of it is stored."""
    file_type = form.get("file_type", "")
    types = {item.name: item.type for item in (target.fields if target else ())}
    columns = []
    index = 0
    while f"col-{index}-name" in form:
        get = lambda key, at=index: form.get(f"col-{at}-{key}", "").strip()  # noqa: E731
        named = [value for value in (get("choice"), get("fallback")) if value]
        sources: list[dict[str, Any]] = [{"field": value} for value in named]
        if form.get(f"col-{index}-text"):
            sources.append({"text": form[f"col-{index}-text"]})
        if get("line"):
            sources.append({"line": True})
        heading = get("name")
        if heading or sources:
            column: dict[str, Any] = {
                "heading": heading,
                "sources": sources,
                "empty": get("empty") or "yes",
            }
            for key in _NUMBERS:
                if get(key):
                    # Not a number stays as typed, so the check refuses it and
                    # the page shows the form as it was.
                    value = get(key)
                    number = value.isdecimal() and len(value) <= 6
                    column[key] = int(value) if number else value
            for key in _TICKS:
                if get(key):
                    column[key] = True
            for key in _TEXTS:
                if form.get(f"col-{index}-{key}"):
                    column[key] = form[f"col-{index}-{key}"]
            unfit = {"csv": ["width", "excel_format"], "xlsx": ["excel_text"]}
            drop = list(unfit.get(file_type, []))
            if target:
                # As the page hides them, by the first field alone; what does
                # not fit a second field is refused by the check, with words.
                kind = types.get(get("choice"))
                if kind not in _NUMERIC:
                    drop.append("decimals")
                if kind not in _DATES:
                    drop.append("date")
            for key in drop:
                column.pop(key, None)
            columns.append(column)
        index += 1
    above = [
        [cell.strip() for cell in line.split("|")]
        for line in form.get("above", "").rstrip().splitlines()
    ]
    return {
        "data": form.get("data", ""),
        "file_type": file_type,
        "delimiter": "," if file_type == "xlsx" else form.get("delimiter") or ",",
        "heading": bool(form.get("heading")),
        "above": above,
        "sheet_name": "" if file_type == "csv" else form.get("sheet_name", ""),
        "filename": form.get("filename", ""),
        "as_given_reason": form.get("as_given_reason", ""),
        "filters": {
            key.removeprefix("f."): value
            for key, value in form.items()
            if key.startswith("f.") and value
        },
        "columns": columns,
    }


def form_of(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The stored columns as the editor's rows."""
    rows = []
    for column in spec.get("columns", ()):
        fields = [s["field"] for s in column["sources"] if "field" in s]
        row = dict(column)
        row.pop("sources")
        row.update(
            name=column["heading"],
            choice=fields[0] if fields else "",
            fallback=fields[1] if len(fields) > 1 else "",
            text=next((s["text"] for s in column["sources"] if "text" in s), ""),
            line=any("line" in s for s in column["sources"]),
        )
        rows.append(row)
    return rows


def _summary(row: Mapping[str, Any], target: Target, words: Mapping[str, str]) -> str:
    """What is set on a column, in a few words."""
    labels = field_labels(target)
    said = []

    def say(key: str, value: object = "") -> None:
        said.append(words["set_" + key].replace("{value}", str(value)))

    if row["fallback"]:
        say("fallback", labels.get(row["fallback"], row["fallback"]))
    if row["text"]:
        say("text", row["text"])
    if row["line"]:
        say("line")
    if "decimals" in row:
        say("decimals", row["decimals"])
    exact = row["choice"] in target.exact
    if row.get("empty") == "no" or exact:
        say("required")
    if row.get("empty") == "warn":
        say("warn")
    for key in ("zeros", "max_length", "without", "date", "excel_format", "width"):
        if row.get(key) not in (None, ""):
            value = row[key]
            if key == "excel_format":
                value = EXCEL_FORMATS.get(value, value)
            if key == "date" and value in DATE_PATTERNS:
                value = date(2026, 1, 31).strftime(DATE_PATTERNS[value])
            say(key, value)
    for key in _TICKS:
        if row.get(key):
            say(key)
    return ", ".join(said)


def _labels(target: Target | None) -> list[tuple[str, str]]:
    return list(field_labels(target).items())


def _offered(target: Target, spec: Mapping[str, Any]) -> list[str]:
    """The fields a layout may name: those marked for files. One the layout
    already names stays, so that saving never drops it unsaid; making the file
    refuses it."""
    used = {
        source.get("field")
        for column in spec.get("columns") or ()
        for source in column.get("sources") or ()
    }
    data = target.dataset
    return [
        item.name
        for item in target.fields
        if data is None or item.name in used or data.allows(item.name, Use.FILE)
    ]


def _hidden(target: Target | None, viewer: Viewer) -> frozenset[str]:
    """The filters on fields this person may not see."""
    dataset = target.dataset if target else None
    if dataset is None:
        return frozenset()
    return frozenset(
        item.name
        for item in dataset.filters
        if not may_filter(dataset, viewer, item.name)
    )


def _people(caller: _Caller, ids: list[UUID]) -> Mapping[UUID, str]:
    return figures.person_names(caller.db, scope=caller.scope, ids=ids)


# -- the list and the editor --------------------------------------------------


@router.get("/layouts", name="layouts", response_model=None)
def layouts_page(
    caller: _Caller = Depends(_manager), problem: str = ""
) -> HTMLResponse:
    found = layouts.list_layouts(caller.db, scope=caller.scope, viewer=caller.viewer)
    names = _people(caller, [v.published_by for v in found if v.published_by])
    labels = {item.code: item.label for item in layouts.targets()}
    return render(
        caller.request,
        _T + "layouts.html",
        {
            "words": caller.words,
            "problem": problem,
            **(_title(caller, "layouts") if problem else {}),
            "rows": [
                {
                    "name": view.name,
                    "data": labels.get(view.data, view.data),
                    "version": caller.words["retired"]
                    if view.retired_on
                    else view.version or caller.words["not_published"],
                    "by": names.get(view.published_by, "") if view.published_by else "",
                    "at": view.published_at,
                    "edit_url": _href(caller, "layout_edit", {"code": view.code}),
                    "history_url": _href(caller, "layout_history", {"code": view.code}),
                }
                for view in found
            ],
            "targets": [(item.code, item.label) for item in layouts.targets()],
            "new_url": surface_path(caller.request, "layout_edit"),
            "examples": [
                (one.code, one.label)
                for one in layouts.examples(
                    caller.db, scope=caller.scope, viewer=caller.viewer
                )
            ],
            "copy_url": surface_path(caller.request, "layout_copy"),
            "back_url": surface_path(caller.request, "list"),
        },
    )


def _title(caller: _Caller, page: str) -> dict[str, str]:
    """A GET page's title is its ``WebPage``; a page shown after a POST has none."""
    surface = getattr(caller.request.state, "surface_context", None)
    if getattr(surface, "page", None) is None:
        return {"page_title": caller.words["title_" + page]}
    return {}


def _editor(
    caller: _Caller,
    *,
    code: str,
    name: str,
    spec: Mapping[str, Any],
    error: str | None = None,
    at: str = "",
    preview: tuple[tuple[str, ...], ...] | None = None,
    previewed: str = "",
    changes: list[str] | None = None,
    existing: bool = False,
    retired: bool = False,
    seen: str = "",
) -> HTMLResponse:
    w = caller.words
    target = layouts.find_target(str(spec.get("data", "")))
    if target is None:
        return _unavailable(caller)
    filters = []
    dataset = target.dataset
    fields = dataset.columns if dataset else ()
    hidden = _hidden(target, caller.viewer)
    for item in dataset.filters if dataset else ():
        if item.name in hidden:
            continue
        column = next((c for c in fields if c.name == item.name), None)
        options = []
        if column and column.type == ColumnType.CHOICE:
            options = [(v, label.default) for v, label in column.choices]
        filters.append(
            {
                "name": item.name,
                "label": (column.label if column else "") or item.name,
                "options": options,
                "value": (spec.get("filters") or {}).get(item.name, ""),
            }
        )
    rows = form_of(spec)
    # Where the refusal belongs: a column, the columns, a field, or the page.
    found = re.match(r"(?:row [0-9]+, )?column ([0-9]+)", error or "")
    if not at and found:
        at = f"column:{found[1]}"
    error_column = None
    if at.startswith("column:"):
        number = int(at.removeprefix("column:"))
        if 0 < number <= len(rows):
            error_column = number - 1
        at = "column" if error_column is not None else ""
    marked = {"name", "delimiter", "above", "sheet_name", "filename", "columns"}
    marked |= {f"f.{item['name']}" for item in filters} | {"column"}
    if not existing:
        marked.add("code")
    if not error or at not in marked | {"as_given_reason"}:
        at = ""
    for row in rows:
        row["summary"] = _summary(row, target, w)
    offered = _offered(target, spec)
    kinds = {item.name: item.type for item in target.fields if item.name in offered}
    numeric = [name for name, kind in kinds.items() if kind in _NUMERIC]
    dates = [name for name, kind in kinds.items() if kind in _DATES]
    usable = next((n for n in kinds if n not in target.exact), "")
    # The amounts of the preview, to stand to the right; the lines before the
    # data are words.
    stored = spec.get("columns") or []
    amounts = {
        place
        for place, column in enumerate(stored)
        if column["sources"][0].get("field") in numeric
    }
    words_first = len(spec.get("above") or []) + bool(spec.get("heading", True))
    return render(
        caller.request,
        _T + "layout_edit.html",
        {
            **_title(caller, "layout_edit"),
            "error_column": error_column,
            "error_at": at,
            "numeric": numeric,
            "date_fields": dates,
            "text_example": w["example"].replace("{value}", f"{{{usable}}}")
            if usable
            else "",
            "amounts": amounts,
            "words_first": words_first,
            "words": w,
            "error": error,
            "code": code,
            "name": name,
            "existing": existing,
            "seen": seen,
            "spec": spec,
            "above": "\n".join(" | ".join(line) for line in spec.get("above", ())),
            "target": target,
            "rows": rows,
            "fields": [
                (key, label)
                for key, label in field_labels(target).items()
                if key in offered
            ],
            "filters": filters,
            "file_types": [("csv", "CSV"), ("xlsx", "Excel")],
            "empty_rules": [(rule, w[f"empty_{rule}"]) for rule in EMPTY_RULES],
            "dates": [
                (key, date(2026, 1, 31).strftime(p)) for key, p in DATE_PATTERNS.items()
            ],
            "formats": list(EXCEL_FORMATS.items()),
            "blank_columns": 0 if rows else 1,
            "preview": preview,
            "previewed": previewed,
            "changes": changes or [],
            "save_url": surface_path(caller.request, "layout_save"),
            "publish_url": surface_path(caller.request, "layout_publish"),
            "retired": retired,
            "retire_url": surface_path(caller.request, "layout_retire"),
            "back_url": surface_path(caller.request, "layouts"),
        },
    )


@router.get("/layouts/edit", name="layout_edit", response_model=None)
def layout_edit(
    code: str = "", data: str = "", caller: _Caller = Depends(_manager)
) -> HTMLResponse:
    if not code:
        blank = {"data": data, "file_type": "csv", "heading": True, "delimiter": ","}
        return _editor(caller, code="", name="", spec=blank)
    try:
        view = layouts.get_layout(
            caller.db, scope=caller.scope, viewer=caller.viewer, code=code
        )
    except ReportingNotFound:
        return _unavailable(caller)
    return _editor(
        caller,
        code=view.code,
        name=view.name,
        spec=view.draft,
        existing=True,
        retired=view.retired_on is not None,
        seen=layouts.draft_stamp(view.draft),
    )


@router.post("/layouts/retire", name="layout_retire", response_model=None)
def layout_retire(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_manager)
) -> Response:
    """Retire, or bring back where ``retired`` is not "true"."""
    try:
        with caller.db.begin_nested():
            layouts.retire(
                caller.db,
                scope=caller.scope,
                viewer=caller.viewer,
                code=form.get("code", ""),
                retired=form.get("retired") == "true",
                now=caller.now().astimezone(UTC),
            )
    except ReportingNotFound:
        return _unavailable(caller)
    except ReportingRefused as refused:
        return layouts_page(caller, str(refused))
    return RedirectResponse(surface_path(caller.request, "layouts"), status_code=303)


@router.post("/layouts/copy", name="layout_copy", response_model=None)
def layout_copy(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_manager)
) -> Response:
    """A draft from an example, opened in the editor."""
    code = form.get("code", "").strip()
    try:
        with caller.db.begin_nested():
            layouts.copy_example(
                caller.db,
                scope=caller.scope,
                viewer=caller.viewer,
                example=form.get("example", ""),
                code=code,
                name=form.get("name", ""),
            )
    except ReportingRefused as refused:
        return layouts_page(caller, str(refused))
    return RedirectResponse(
        _href(caller, "layout_edit", {"code": code}), status_code=303
    )


@router.post("/layouts/save", name="layout_save", response_model=None)
def layout_save(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_manager)
) -> HTMLResponse:
    """Saves the draft; with ``preview`` also writes it from the examples."""
    code, name = form.get("code", "").strip(), form.get("name", "")
    db, scope, viewer = caller.db, caller.scope, caller.viewer
    existing = form.get("existing") == "true"
    spec: Mapping[str, Any] = {"data": form.get("data", "")}
    try:
        spec = spec_of(form, layouts.find_target(form.get("data", "")))
        if not existing and any(
            v.code == code for v in layouts.list_layouts(db, scope=scope, viewer=viewer)
        ):
            raise LayoutRefused("a layout of that code exists", "code")
        with db.begin_nested():
            view = layouts.save_draft(
                db,
                scope=scope,
                viewer=viewer,
                code=code,
                name=name,
                spec=spec,
                # the editor of an existing layout says what it drew
                seen=form.get("seen", "") if existing else None,
            )
        shown = None
        previewed, changes = "", []
        if form.get("preview"):
            with db.begin_nested():
                made, previewed = layouts.preview(
                    db, scope=scope, viewer=viewer, code=code
                )
            shown = made.lines
            target = layouts.find_target(view.data)
            changes = differences(
                view.published,
                view.draft,
                target,
                caller.words,
                hidden=_hidden(target, viewer),
            )
    except ReportingRefused as refused:
        # Told of another's save, saving again is a choice; any other refusal
        # still compares with what this editor drew.
        seen = form.get("seen", "")
        if isinstance(refused, ReportingConflict):
            held = layouts.get_layout(db, scope=scope, viewer=viewer, code=code)
            seen = layouts.draft_stamp(held.draft)
        return _editor(
            caller,
            code=code,
            name=name,
            spec=spec,
            error=str(refused),
            at=getattr(refused, "at", ""),
            existing=existing,
            seen=seen,
        )
    return _editor(
        caller,
        code=view.code,
        name=view.name,
        spec=view.draft,
        preview=shown,
        previewed=previewed,
        changes=changes,
        existing=True,
        seen=layouts.draft_stamp(view.draft),
    )


@router.post("/layouts/publish", name="layout_publish", response_model=None)
def layout_publish(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_manager)
) -> Response:
    db, scope, viewer = caller.db, caller.scope, caller.viewer
    code = form.get("code", "")
    try:
        with db.begin_nested():
            layouts.publish(
                db,
                scope=scope,
                viewer=viewer,
                code=code,
                previewed=form.get("previewed", ""),
                now=caller.now().astimezone(UTC),
            )
    except ReportingNotFound:
        return _unavailable(caller)
    except ReportingRefused as refused:
        view = layouts.get_layout(db, scope=scope, viewer=viewer, code=code)
        return _editor(
            caller,
            code=view.code,
            name=view.name,
            spec=view.draft,
            error=str(refused),
            at=getattr(refused, "at", ""),
            existing=True,
            seen=layouts.draft_stamp(view.draft),
        )
    return RedirectResponse(surface_path(caller.request, "layouts"), status_code=303)


@router.get("/layouts/history", name="layout_history", response_model=None)
def layout_history(code: str = "", caller: _Caller = Depends(_caller)) -> HTMLResponse:
    try:
        versions = layouts.history(
            caller.db, scope=caller.scope, viewer=caller.viewer, code=code
        )
    except ReportingNotFound:
        return _unavailable(caller)
    names = _people(caller, [v.published_by for v in versions])
    target = layouts.find_target(versions[0].spec["data"]) if versions else None
    rows = [
        {
            "version": item.version,
            "by": names.get(item.published_by, caller.words["removed_account"]),
            "at": item.published_at,
            "changes": differences(
                versions[place + 1].spec if place + 1 < len(versions) else None,
                item.spec,
                target,
                caller.words,
                hidden=_hidden(target, caller.viewer),
            ),
        }
        for place, item in enumerate(versions)
    ]
    return render(
        caller.request,
        _T + "layout_history.html",
        {
            "words": caller.words,
            "rows": rows,
            "back_url": surface_path(caller.request, "files"),
        },
    )


# -- making a file ------------------------------------------------------------


@router.get("/files", name="files", response_model=None)
def files_page(caller: _Caller = Depends(_caller)) -> HTMLResponse:
    found = layouts.offered(caller.db, scope=caller.scope, viewer=caller.viewer)
    return render(
        caller.request,
        _T + "files.html",
        {
            "words": caller.words,
            "rows": [
                {
                    "name": view.name,
                    "for": _data_label(view.data),
                    "version": view.version,
                    "at": view.published_at,
                    "url": _href(caller, "file_form", {"code": view.code}),
                    "history_url": _href(caller, "layout_history", {"code": view.code}),
                }
                for view in found
            ],
            "back_url": surface_path(caller.request, "list"),
        },
    )


def _data_label(code: str) -> str:
    target = layouts.find_target(code)
    return target.label if target else code


def _file_page(
    caller: _Caller,
    code: str,
    values: Mapping[str, str],
    error: str | None = None,
    warnings: tuple[str, ...] = (),
    shown: Mapping[str, Any] | None = None,
) -> HTMLResponse:
    db, scope, viewer = caller.db, caller.scope, caller.viewer
    view = next(
        (
            item
            for item in layouts.offered(db, scope=scope, viewer=viewer)
            if item.code == code
        ),
        None,
    )
    if view is None:
        return _unavailable(caller)
    versions = layouts.history(db, scope=scope, viewer=viewer, code=code)
    seen = layouts.last_seen(db, scope=scope, viewer=viewer, code=code)
    # From what this person confirmed; else from the first version, so that
    # nothing in between is passed over.
    before = next((v for v in versions if v.version == seen), None)
    if before is None:
        before = versions[-1] if len(versions) > 1 else None
    elif before.version == view.version:
        before = versions[1] if len(versions) > 1 else None
    target = layouts.find_target(view.data)
    names = _people(caller, [view.published_by] if view.published_by else [])
    sources = layouts.sources_of(view.data, viewer)
    copy = values.get("copy", "")
    if copy:
        sources = tuple(x for x in sources if x.code == values.get("data"))
    return render(
        caller.request,
        _T + "file_make.html",
        {
            **_title(caller, "file_form"),
            "words": caller.words,
            "error": error,
            "warnings": warnings,
            "shown": shown,
            "view": view,
            "by": names.get(view.published_by, "") if view.published_by else "",
            "for_label": _data_label(view.data),
            "changes": differences(
                before.spec if before else None,
                versions[0].spec,
                target,
                caller.words,
                hidden=_hidden(target, viewer),
            ),
            "must_confirm": layouts.needs_seen(
                db, scope=scope, viewer=viewer, code=code
            ),
            "sources": [(item.code, item.label) for item in sources],
            "dated": not copy and any(item.dated for item in sources),
            "copy": copy,
            "values": values,
            "make_url": surface_path(caller.request, "file_make"),
            "seen_url": surface_path(caller.request, "file_seen"),
            "back_url": surface_path(caller.request, "files"),
        },
    )


@router.get("/files/make", name="file_form", response_model=None)
def file_form(
    code: str = "",
    copy: str = "",
    data: str = "",
    caller: _Caller = Depends(_caller),
) -> HTMLResponse:
    return _file_page(caller, code, {"copy": copy, "data": data} if copy else {})


@router.post("/files/seen", name="file_seen", response_model=None)
def file_seen(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    code = form.get("code", "")
    try:
        layouts.confirm_seen(
            caller.db,
            scope=caller.scope,
            viewer=caller.viewer,
            code=code,
            version=int(form.get("version", "0")),
            now=caller.now().astimezone(UTC),
        )
    except ReportingNotFound:
        return _unavailable(caller)
    except (ReportingRefused, ValueError) as refused:
        return _file_page(caller, code, {}, str(refused))
    return RedirectResponse(_href(caller, "file_form", {"code": code}), status_code=303)


@router.post("/files/make", name="file_make", response_model=None)
def file_make(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    """Without ``shown``: the number of lines and the totals. With it: the file,
    refused if the records are no longer those."""
    return _make(form, caller)


def _make(
    form: Mapping[str, str], caller: _Caller, error: str | None = None
) -> Response:
    db, scope = caller.db, caller.scope
    code, token = form.get("code", ""), form.get("shown", "")
    # A refusal's audit line stays. A file that was only counted, or whose
    # warnings nobody accepted, never left: it and its line are undone.
    attempt = db.begin_nested()
    try:
        start, end = (
            date.fromisoformat(form[key]) if form.get(key) else None
            for key in ("from", "to")
        )
        made = layouts.make_file(
            db,
            scope=scope,
            viewer=caller.viewer,
            code=code,
            version=int(form.get("version", "0")),
            dataset_code=form.get("data", ""),
            snapshot=lambda: exports._ports().snapshot(scope.tenant_id),
            now=caller.now().astimezone(UTC),
            period_start=start,
            period_end=end,
            expected=layouts.read_token(token) if token else None,
            copy_id=UUID(form["copy"]) if form.get("copy") else None,
        )
    except ReportingNotFound:
        attempt.commit()  # the refusal's line
        return _unavailable(caller)
    except ExportChanged as refused:
        attempt.commit()
        if token:  # show what the file would hold now
            return _make({**form, "shown": ""}, caller, str(refused))
        return _file_page(caller, code, form, str(refused))
    except (ReportingRefused, ExportRefused) as refused:
        attempt.commit()
        return _file_page(caller, code, form, str(refused))
    except ValueError:
        attempt.rollback()
        return _file_page(caller, code, form, caller.words["period_needs_both"])
    result = made.result
    if not token or (made.warnings and form.get("accept_warnings") != "true"):
        attempt.rollback()
        target = layouts.find_target(
            next(
                view.data
                for view in layouts.offered(db, scope=scope, viewer=caller.viewer)
                if view.code == code
            )
        )
        dataset = find_dataset(form.get("data", ""), caller.viewer)
        labels = dict(_labels(target))
        labels.update(
            {c.name: c.label or c.name for c in (dataset.columns if dataset else ())}
        )
        shown = {
            "token": layouts.shown_token(result),
            "lines": result.row_count,
            "totals": [
                (f"{labels.get(name, name)} {currency}".strip(), format(total, ",f"))
                for name, currency, total in result.totals
            ],
        }
        return _file_page(caller, code, form, error, made.warnings, shown)
    attempt.commit()
    return Response(content=result.body, headers=dict(result.headers))


__all__ = ["form_of", "router", "spec_of"]

"""The import pages: the list, a new import, the matching, and one run.

Every page needs a signed-in person; what they may see and do is decided by the
engine, which asks each right again. A run a person may not open answers "not
found", like one that does not exist.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

from dotmac_files import FileError
from dotmac_kernel.audit_record import audience_asking
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.errors import NotFoundError
from dotmac_kernel.models import Tenant
from dotmac_kernel.person_now import person_now
from dotmac_kernel.templating import render
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_deps import require_web_auth
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from dotmac_imports import pages
from dotmac_imports.access import ImportCaller, PeopleResolver
from dotmac_imports.contracts import (
    ChoiceRefused,
    ImportMode,
    ImportRefused,
    ImportRunNotFound,
    ImportRunView,
    ImportsError,
    RowStatus,
    RunState,
    UnknownImportKind,
)
from dotmac_imports.host import the_host
from dotmac_imports.kinds import ImportKind, get_kind
from dotmac_imports.layouts import layouts_of
from dotmac_imports.reading import earlier_imports, get_run, get_run_rows, list_runs
from dotmac_imports.values import Formats
from dotmac_imports.workbook import MAX_FILE_BYTES

_NS = "imports/admin/imports/"
_PAGE = 25
_PROBLEMS = 50
STATE_WORDS: dict[RunState, tuple[str, str]] = {
    RunState.WAITING: ("Waiting", "neutral"),
    RunState.CHECKING: ("Checking", "info"),
    RunState.READY: ("Ready", "positive"),
    RunState.NOTHING_TO_SAVE: ("Nothing to save", "warning"),
    RunState.REFUSED: ("Refused", "negative"),
    RunState.SAVING: ("Saving", "info"),
    RunState.FINISHED: ("Finished", "positive"),
    RunState.FINISHED_ROWS_LEFT_OUT: ("Finished, rows left out", "warning"),
    RunState.CANCELLED: ("Cancelled", "neutral"),
    RunState.STOPPED_RIGHT_REMOVED: ("Stopped, right removed", "negative"),
    RunState.STOPPED: ("Stopped", "negative"),
    RunState.NO_PROGRESS: ("No progress", "warning"),
    RunState.IMPORTED: ("Imported", "positive"),
}
_MOVING = frozenset({RunState.WAITING, RunState.CHECKING, RunState.SAVING})
_MATCH_WORDS = {"name": "Column", "choice": "Field", "blank": "Not imported"}
_DATE_ORDERS = (
    ("dmy", "Day-month-year"),
    ("mdy", "Month-day-year"),
    ("iso", "Year-month-day"),
)
_DECIMAL_SIGNS = (("point", "1,234.50"), ("comma", "1.234,50"))


def template_dir() -> Path:
    return Path(__file__).resolve().parent / "templates"


def _as(audience: str | None) -> PeopleResolver:
    """Who people are now, as the audience the work is asked in."""
    return partial(person_now, audience=audience)


def _person(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict[str, Any] = Depends(require_web_auth),
) -> pages.Person:
    host = the_host()
    party = auth["party"]
    return pages.Person(
        db,
        host,
        ImportCaller(tenant.id, party.id, _as(audience_asking(db))),
        party.display_name,
    )


@dataclass(frozen=True, slots=True)
class Posted:
    fields: dict[str, str]
    #: Unread: it is read once the person is known.
    file: UploadFile | None

    def upload(self) -> pages.Upload | None:
        if self.file is None:
            return None
        content = self.file.file.read(MAX_FILE_BYTES + 1)
        return pages.Upload(str(self.file.filename), content)


async def _posted(request: Request) -> Posted:
    """The request body; touches no database, so handlers stay plain ``def``."""
    data = await request.form()
    fields = {k: v for k, v in data.items() if isinstance(v, str)}
    item = data.get("file")
    chosen = item if isinstance(item, UploadFile) and item.filename else None
    return Posted(fields, chosen)


def _hidden(call: Callable[[], Any]) -> Any:
    """What a person may not open is not found."""
    try:
        return call()
    except (ImportRunNotFound, UnknownImportKind, ImportRefused):
        raise NotFoundError("not found") from None


def _said(exc: Exception) -> str:
    return str(getattr(exc, "message", "") or exc)


def _to(request: Request, route: str, **params: object) -> RedirectResponse:
    return RedirectResponse(surface_path(request, route, **params), status_code=303)


def _url(request: Request, route: str, **query: str) -> str:
    return f"{surface_path(request, route)}?{urlencode(query)}"


def _page(
    request: Request, name: str, context: dict[str, Any], status: int = 200
) -> HTMLResponse:
    return render(
        request,
        _NS + name,
        {"active_nav": "imports.runs", **context},
        status_code=status,
    )


def _who(at: pages.Person, created_by: str | None) -> str:
    try:
        person = at.caller.people(at.db, at.tenant_id, UUID(str(created_by)))
    except ValueError:
        return ""
    return person.display_name if person else ""


def _kind_name(code: str) -> str:
    try:
        return get_kind(code).name
    except UnknownImportKind:
        return code


def _badge(state: RunState) -> dict[str, str]:
    label, tone = STATE_WORDS[state]
    return {"label": label, "tone": tone}


def _list_page(request: Request, at: pages.Person) -> HTMLResponse:
    asked = request.query_params
    state = asked.get("state", "")
    kind = asked.get("kind", "")
    number = asked.get("page", "1")
    page = max(1, int(number)) if number.isdigit() and len(number) < 7 else 1
    found = _hidden(
        lambda: list_runs(
            at.db,
            at.caller,
            states=(RunState(state),) if state in set(RunState) else (),
            kind=kind or None,
            limit=_PAGE,
            offset=(page - 1) * _PAGE,
        )
    )
    rows = []
    for line in found.lines:
        run = line.imported or line.check
        if run is None:
            continue
        rows.append(
            {
                "href": surface_path(request, "run", run_id=run.id),
                "file": run.file_name or "File",
                "kind": _kind_name(run.kind),
                "who": _who(at, run.created_by),
                "at": run.created_at,
                "state": _badge(line.state),
                "saved": "" if run.dry_run else run.ok_rows,
                "skipped": run.skipped_rows,
                "refused": run.failed_rows,
            }
        )
    here = {k: v for k, v in (("state", state), ("kind", kind)) if v}
    return _page(
        request,
        "list.html",
        {
            "rows": rows,
            "state": state,
            "kind": kind,
            "states": [(s.value, STATE_WORDS[s][0]) for s in RunState],
            "kinds": [(k.code, k.name) for k in pages.usable_kinds(at)],
            "closed": [
                {"kind": name, "why": why} for name, why in pages.closed_for(at)
            ],
            "here": surface_path(request, "list"),
            "previous": _url(request, "list", page=str(page - 1), **here)
            if page > 1
            else None,
            "next": _url(request, "list", page=str(page + 1), **here)
            if page * _PAGE < found.total
            else None,
        },
    )


def _new_page(
    request: Request,
    at: pages.Person,
    code: str,
    *,
    form: Mapping[str, str] | None = None,
    error: tuple[str, str] | None = None,
) -> HTMLResponse:
    kinds = _hidden(lambda: pages.usable_kinds(at))
    if not kinds:
        raise NotFoundError("not found")
    kind = next((k for k in kinds if k.code == code), kinds[0])
    given = dict(form or {})
    formats = pages.default_formats(at)
    choices = []
    for choice in kind.choices:
        choices.append(
            {
                "name": "choice_" + choice.name,
                "label": choice.label,
                "required": choice.required,
                "value": given.get("choice_" + choice.name, ""),
                "options": list(choice.options(at.db, at.tenant_id))
                if choice.options
                else None,
            }
        )
    return _page(
        request,
        "new.html",
        {
            "kind": kind,
            "kinds": [
                {
                    "name": k.name,
                    "href": _url(request, "new", kind=k.code),
                    "on": k.code == kind.code,
                }
                for k in kinds
            ],
            "choices": choices,
            "layouts": [
                (one.key, one.name)
                for one in layouts_of(at.db, at.tenant_id, kind.code)
            ],
            "layout": given.get("layout", ""),
            "mode": given.get("mode", ImportMode.ALL_OR_NOTHING.value),
            "modes": [
                (ImportMode.ALL_OR_NOTHING.value, "All or nothing"),
                *(
                    [(ImportMode.GOOD_ROWS.value, "Only the good rows")]
                    if kind.good_rows_permitted
                    else []
                ),
            ],
            "date_order": given.get("date_order", formats.date_order),
            "decimal_sign": given.get("decimal_sign", formats.decimal_sign),
            "date_orders": _DATE_ORDERS,
            "decimal_signs": _DECIMAL_SIGNS,
            "sheet": given.get("sheet", ""),
            "heading_row": given.get("heading_row", "1"),
            "error": {error[0]: error[1]} if error else {},
            "action": surface_path(request, "upload"),
            "template_csv": _url(request, "template", kind=kind.code, format="csv"),
            "template_xlsx": _url(request, "template", kind=kind.code, format="xlsx"),
            "back": surface_path(request, "list"),
        },
    )


def _row_said(outcome: Any, sheet: str) -> str:
    """The row by its own sheet where there is one."""
    if outcome.source_part_row is not None:
        sheet, row = outcome.source_part, outcome.source_part_row
    else:
        row = outcome.source_row or outcome.row_number
    return f"{sheet} row {row}" if sheet else str(row)


def _run_context(request: Request, at: pages.Person, run_id: UUID) -> dict[str, Any]:
    run: ImportRunView = _hidden(lambda: get_run(at.db, at.caller, run_id=run_id))
    kind = _hidden(lambda: get_kind(run.kind))
    state = run.state
    mine = pages.sent_by_me(at, run)
    offset = request.query_params.get("from", "0")
    offset_n = int(offset) if offset.isdigit() and len(offset) < 7 else 0
    problems = _hidden(
        lambda: get_run_rows(
            at.db,
            at.caller,
            run_id=run_id,
            outcome=RowStatus.ERROR,
            limit=_PROBLEMS,
            offset=offset_n,
        )
    )
    buttons: list[dict[str, str]] = []
    will_from = request.query_params.get("will", "0")
    will_n = int(will_from) if will_from.isdigit() and len(will_from) < 7 else 0
    will = None
    if run.dry_run and kind.tells is not None:
        will = _hidden(
            lambda: get_run_rows(
                at.db,
                at.caller,
                run_id=run_id,
                outcome=RowStatus.OK,
                limit=_PROBLEMS,
                offset=will_n,
            )
        )

    def button(label: str, route: str, tone: str = "", leave_out: int = 0) -> None:
        buttons.append(
            {
                "label": label,
                "action": surface_path(request, route, run_id=run.id),
                "tone": tone,
                "leave_out": leave_out,
            }
        )

    # a checked file whose only fault is whole documents: offered, never done
    out = pages.may_leave_out(at, run.id) if state == RunState.REFUSED else 0
    pressable = state == RunState.READY or out
    clocked = pages.clocked_rules(at, run.kind) if pressable else ()
    named = pages.readable_rules(at, clocked)
    links: list[dict[str, str]] = []
    unmatched = run.status == "pending" and run.dry_run and run.work_id is None
    if state == RunState.READY:
        good = run.ok_rows
        label = (
            f"Import {good}, leave out {run.failed_rows}"
            if run.failed_rows
            else f"Import {good}"
        )
        button(label, "import", "primary")
    if out:
        button(f"Import {run.ok_rows} rows", "import", "primary", out)
    if state == RunState.NO_PROGRESS and not unmatched:
        button("Start again", "again", "primary")
    if state in _MOVING | {RunState.READY, RunState.NO_PROGRESS} and not (
        state == RunState.SAVING and run.mode == ImportMode.ALL_OR_NOTHING
    ):
        button("Cancel", "cancel")
    if run.dry_run and mine and run.files_released_at is None:
        if unmatched:
            links.append(
                {
                    "label": "Match columns",
                    "href": surface_path(request, "match", run_id=run.id),
                }
            )
        elif state in (RunState.READY, RunState.REFUSED, RunState.NOTHING_TO_SAVE):
            links.append(
                {
                    "label": "Change columns",
                    "href": surface_path(request, "match", run_id=run.id),
                }
            )
    if pages.may_take_rejected(at, run):
        links.append(
            {
                "label": "Rejected rows",
                "href": surface_path(request, "rejected", run_id=run.id),
            }
        )
    undone, undone_words = pages.undo_state(at, run.id)
    taking, late = pages.undo_open(at, run.id)
    more, dropped = pages.undo_more(at, run.id)
    if (
        kind.take_back is not None
        and not run.dry_run
        and run.ok_rows
        and state not in _MOVING
        and more
        and not taking
        and not late
    ):
        here_undo = surface_path(request, "run", run_id=run.id)
        links.append({"label": "Undo", "href": f"{here_undo}?undo=1"})
    if state not in _MOVING:
        links.append(
            {"label": "New import", "href": _url(request, "new", kind=run.kind)}
        )
    earlier = []
    loaded_before = False
    if state in (RunState.READY, RunState.WAITING, RunState.CHECKING):
        found = _hidden(lambda: earlier_imports(at.db, at.caller, run_id=run_id))
        loaded_before = found.loaded_before
        earlier = [
            {
                "href": surface_path(request, "run", run_id=one.run_id),
                "file": one.file_name or "File",
                "at": one.completed_at,
            }
            for one in found.earlier
        ]
    here = surface_path(request, "run", run_id=run.id)
    shown = offset_n + len(problems.rows)
    return {
        "run": run,
        "kind_name": kind.name,
        "title": run.file_name or kind.name,
        "badge": _badge(state),
        "figures": [
            ("Rows", run.total_rows),
            ("Good" if run.dry_run else "Saved", run.ok_rows),
            ("Skipped", run.skipped_rows),
            ("Refused", run.failed_rows),
            *([("Undone", undone_words)] if undone else []),
            *([("Undo", "Under way")] if taking else []),
        ],
        "problems": [
            {
                "row": _row_said(p, run.sheet),
                "field": p.error_field or "",
                "message": p.error_message or p.error_code or "",
            }
            for p in problems.rows
        ],
        "more": f"{here}?from={shown}" if shown < problems.total else None,
        "will": [
            {"row": _row_said(p, run.sheet), "message": p.error_message or ""}
            for p in (will.rows if will else ())
            if p.error_message
        ],
        "will_more": f"{here}?will={will_n + len(will.rows)}"
        if will and will_n + len(will.rows) < will.total
        else None,
        "buttons": buttons,
        "rules": [
            {"name": rule.name, "reach": _reach(rule, run.ok_rows)} for rule in named
        ],
        "rules_on": bool(clocked),
        "rules_unseen": len(clocked) - len(named),
        "daily": kind.daily,
        "rules_key": pages.rules_key(clocked),
        "links": links,
        "loaded_before": loaded_before,
        "earlier": earlier,
        "poll": surface_path(request, "status", run_id=run.id)
        if (state in _MOVING and not unmatched) or taking
        else None,
        "left": pages.left_by_undo(at, run.id),
        **_refused_documents(at, run, kind),
        "undo_dropped": dropped,
        "back": surface_path(request, "list"),
    }


def _refused_documents(
    at: pages.Person, run: ImportRunView, kind: ImportKind
) -> dict[str, object]:
    """The refused documents a run's page names, how many more there are, and the
    numbers that keep them from being left out."""
    if not (kind.leaves_out and run.failed_rows):
        return {"left_out": [], "left_out_more": 0, "split": ()}
    named = pages.left_out(at, run.id)
    return {
        "left_out": named,
        "left_out_more": pages.left_out_more(at, run.id, len(named)),
        "split": pages.split_in_file(at, run.id),
    }


def _match_page(
    request: Request, at: pages.Person, run_id: UUID, error: str = "", status: int = 200
) -> HTMLResponse:
    found = _hidden(lambda: pages.columns(at, run_id))
    mapped = {source: target for target, source in (found.run.column_mapping or [])}
    return _page(
        request,
        "match.html",
        {
            "title": found.run.file_name or found.kind.name,
            "pairs": [
                {"name": h, "choice": mapped.get(h, "")} for h in found.headings if h
            ],
            "options": [
                (f.name, f.heading + (" *" if f.required else ""))
                for f in found.kind.fields.fields
            ],
            "words": _MATCH_WORDS,
            "headings": [h for h in found.headings if h],
            "sample": found.rows,
            "ask": found.ask_apostrophe,
            "may_keep": pages.may_keep_layouts(at),
            "error": error,
            "action": surface_path(request, "match_save", run_id=run_id),
            "back": surface_path(request, "run", run_id=run_id),
        },
        status,
    )


def _reach(rule: Any, rows: int) -> str:
    if rule.every_record:
        return f"Every record this file makes ({rows} good rows)"
    return "Those meeting its conditions; how many can't be said before loading"


def _act(
    request: Request, at: pages.Person, run_id: UUID, call: Callable[[], UUID | None]
) -> Response:
    """One button of a run: done, or the run's page with why not."""
    try:
        with conflict_savepoint(at.db):
            made = call()
    except (ImportRunNotFound, UnknownImportKind, ImportRefused):
        raise NotFoundError("not found") from None
    except (ImportsError, FileError, pages.Refused) as exc:
        context = _run_context(request, at, run_id)
        return _page(request, "run.html", {**context, "error": _said(exc)}, 409)
    return _to(request, "run", run_id=made or run_id)


def build_router() -> APIRouter:
    router = APIRouter(prefix="/imports", tags=["web"])

    @router.get("", name="list", response_model=None)
    def run_list(request: Request, at: pages.Person = Depends(_person)) -> HTMLResponse:
        return _list_page(request, at)

    @router.get("/new", name="new", response_model=None)
    def new(request: Request, at: pages.Person = Depends(_person)) -> HTMLResponse:
        return _new_page(request, at, request.query_params.get("kind", ""))

    @router.post("/new", name="upload", response_model=None)
    def upload(
        request: Request,
        posted: Posted = Depends(_posted),
        at: pages.Person = Depends(_person),
    ) -> Response:
        given = posted.fields
        code = given.get("kind", "")
        row = given.get("heading_row", "1")
        try:
            with conflict_savepoint(at.db):
                begun = pages.begin(
                    at,
                    kind_code=code,
                    upload=posted.upload(),
                    mode=given.get("mode", ""),
                    sheet=given.get("sheet", ""),
                    heading_row=int(row) if row.isdigit() and len(row) < 4 else 0,
                    formats=Formats(
                        given.get("date_order", "iso"),
                        given.get("decimal_sign", "point"),
                    ),
                    layout=given.get("layout", ""),
                    choices={
                        k.removeprefix("choice_"): v
                        for k, v in given.items()
                        if k.startswith("choice_")
                    },
                )
        except (ImportRefused, UnknownImportKind):
            raise NotFoundError("not found") from None
        except ChoiceRefused as exc:
            return _new_page(
                request, at, code, form=given, error=("choice_" + exc.name, exc.message)
            )
        except (pages.Refused, ImportsError, FileError, ValueError) as exc:
            field = getattr(exc, "field", None) or "file"
            return _new_page(
                request, at, code, form=given, error=(str(field), _said(exc))
            )
        return _to(request, "match" if begun.match else "run", run_id=begun.run_id)

    @router.get("/run/{run_id}", name="run", response_model=None)
    def run_page(
        request: Request, run_id: UUID, at: pages.Person = Depends(_person)
    ) -> HTMLResponse:
        context = _run_context(request, at, run_id)
        if request.query_params.get("undo"):
            try:
                seen = pages.undo_preview(at, run_id)
            except (ImportRunNotFound, UnknownImportKind):
                raise NotFoundError("not found") from None
            except (ImportsError, pages.Refused) as exc:
                return _page(request, "run.html", {**context, "error": _said(exc)}, 409)
            context = {
                **context,
                "undo": seen,
                "undo_action": surface_path(request, "undo", run_id=run_id),
            }
        return _page(request, "run.html", context)

    @router.get("/run/{run_id}/status", name="status", response_model=None)
    def run_status(
        request: Request, run_id: UUID, at: pages.Person = Depends(_person)
    ) -> HTMLResponse:
        context = _run_context(request, at, run_id)
        return render(request, _NS + "_run.html", context)

    @router.get("/run/{run_id}/match", name="match", response_model=None)
    def match_page(
        request: Request, run_id: UUID, at: pages.Person = Depends(_person)
    ) -> HTMLResponse:
        try:
            return _match_page(request, at, run_id)
        except (pages.Refused, ImportsError, FileError) as exc:
            raise NotFoundError(_said(exc)) from None

    @router.post("/run/{run_id}/match", name="match_save", response_model=None)
    def match_save(
        request: Request,
        run_id: UUID,
        posted: Posted = Depends(_posted),
        at: pages.Person = Depends(_person),
    ) -> Response:
        given = posted.fields
        pairs = {
            value: given.get(key.removesuffix("-name") + "-choice", "")
            for key, value in given.items()
            if key.startswith("m-") and key.endswith("-name")
        }
        try:
            with conflict_savepoint(at.db):
                done = pages.match(
                    at,
                    run_id,
                    pairs=pairs,
                    apostrophe=given.get("apostrophe", ""),
                    keep_as=given.get("keep_as", ""),
                )
        except (ImportRunNotFound, UnknownImportKind, ImportRefused):
            raise NotFoundError("not found") from None
        except (pages.Refused, ImportsError, FileError) as exc:
            return _match_page(request, at, run_id, _said(exc), 422)
        return _to(request, "run", run_id=done.run_id)

    @router.post("/run/{run_id}/import", name="import", response_model=None)
    def run_import(
        request: Request,
        run_id: UUID,
        posted: Posted = Depends(_posted),
        at: pages.Person = Depends(_person),
    ) -> Response:
        seen = posted.fields.get("rules_seen", "")
        said = posted.fields.get("leave_out", "")
        out = int(said) if said.isdigit() else 0
        return _act(
            request, at, run_id, lambda: pages.import_checked(at, run_id, seen, out)
        )

    @router.post("/run/{run_id}/cancel", name="cancel", response_model=None)
    def run_cancel(
        request: Request, run_id: UUID, at: pages.Person = Depends(_person)
    ) -> Response:
        return _act(request, at, run_id, lambda: pages.cancel(at, run_id))

    @router.post("/run/{run_id}/undo", name="undo", response_model=None)
    async def run_undo(
        request: Request, run_id: UUID, at: pages.Person = Depends(_person)
    ) -> Response:
        posted = await request.form()
        said = str(posted.get("expected", ""))
        expected = int(said) if said.isdigit() else -1
        reason = str(posted.get("reason", ""))
        rest = bool(posted.get("rest"))

        def press() -> None:
            pages.undo_run(at, run_id, expected, reason, rest)

        return _act(request, at, run_id, press)

    @router.post("/run/{run_id}/again", name="again", response_model=None)
    def run_again(
        request: Request, run_id: UUID, at: pages.Person = Depends(_person)
    ) -> Response:
        return _act(request, at, run_id, lambda: pages.start_again(at, run_id))

    @router.get("/run/{run_id}/rejected", name="rejected", response_model=None)
    def rejected(
        request: Request, run_id: UUID, at: pages.Person = Depends(_person)
    ) -> Response:
        result = _hidden(lambda: pages.rejected_rows(at, run_id))
        return Response(result.body, headers=dict(result.headers))

    @router.get("/template", name="template", response_model=None)
    def template(request: Request, at: pages.Person = Depends(_person)) -> Response:
        code = request.query_params.get("kind", "")
        form = "xlsx" if request.query_params.get("format") == "xlsx" else "csv"
        body = _hidden(lambda: pages.template(at, code, form))
        media = (
            "text/csv"
            if form == "csv"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        return Response(
            body,
            media_type=media,
            headers={"Content-Disposition": f'attachment; filename="template.{form}"'},
        )

    return router


staff_router = build_router()

__all__ = ["STATE_WORDS", "build_router", "staff_router", "template_dir"]

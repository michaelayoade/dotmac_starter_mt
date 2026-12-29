"""Draws a declared ``Steps`` page.

Each step but the last is checked and kept as the person's own draft. The last
step checks every answer again and runs ``finish`` in one savepoint with the
removal of the draft: all of it is saved, or nothing and the draft stays."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

from dotmac_kernel import page_drafts
from dotmac_kernel.datasets import asked_rights, installed_record
from dotmac_kernel.lists import ActionField, ListContext, action_field_options
from dotmac_kernel.page_lookups import record_choices, record_title
from dotmac_kernel.page_types import Step, Steps, StepsRefused
from dotmac_kernel.templating import render
from fastapi import Request
from fastapi.responses import HTMLResponse, Response
from markupsafe import escape
from sqlalchemy.exc import IntegrityError

from dotmac_staff_workspace.list_runtime import make_context
from dotmac_staff_workspace.page_common import Asking, asking, private, redirect
from dotmac_staff_workspace.page_settings import keep_days
from dotmac_staff_workspace.web import NO_STORE, not_available

_log = logging.getLogger(__name__)
_LONGEST = 5000


def field_error(ctx: ListContext, item: ActionField, value: str) -> str:
    """The page word for why ``value`` will not do, or empty."""
    if not value:
        return "required" if item.required else ""
    if len(value) > (item.max_length or _LONGEST) or "\x00" in value:
        return "too_long"
    if item.kind == "select":
        offered = {v for v, _ in action_field_options(ctx, item)}
        return "" if value in offered else "invalid"
    if item.kind == "checkbox":
        return "" if value == "1" else "invalid"
    if item.kind == "record":
        # A record the person may not choose answers as one that isn't there.
        return "" if record_title(ctx, item.record, value) is not None else "invalid"
    try:
        if item.kind == "date" or item.value_type == "date":
            date.fromisoformat(value)
        elif item.kind == "number" or item.value_type in (
            "integer",
            "decimal",
            "money",
        ):
            number = Decimal(value)
            places = -min(int(number.as_tuple().exponent), 0)
            if (
                not number.is_finite()
                or (item.value_type == "integer" and places)
                or (item.decimals is not None and places > item.decimals)
                or (item.min_value is not None and number < Decimal(item.min_value))
                or (item.max_value is not None and number > Decimal(item.max_value))
            ):
                return "invalid"
    except (ValueError, InvalidOperation):
        return "invalid"
    return ""


def step_errors(
    ctx: ListContext, step: Step, values: Mapping[str, str]
) -> dict[str, str]:
    errors = {
        f.name: error
        for f in step.fields
        if (error := field_error(ctx, f, values.get(f.name, "")))
    }
    for amount, unit in step.currencies.items():
        # An amount never stands without its currency.
        if values.get(amount) and not values.get(unit):
            errors[unit] = "required"
    return errors


def _typed(step: Step, form: Mapping[str, Any]) -> dict[str, str]:
    """What was typed into this step's own fields; nothing else is read."""
    return {
        f.name: value.strip() if isinstance(value := form.get(f.name, ""), str) else ""
        for f in step.fields
    }


def _context(who: Asking, db: Any, tenant: Any, party: Any, page: Steps) -> ListContext:
    codes = {page.read}
    for step in page.steps:
        for item in step.fields:
            data = installed_record(item.record) if item.kind == "record" else None
            if data is not None:
                codes |= asked_rights(data) | {data.permission}
    return make_context(db, tenant.id, party, who.holds, codes)


def _options(ctx: ListContext, item: ActionField, value: str) -> list[tuple[str, str]]:
    if item.kind == "select":
        return list(action_field_options(ctx, item))
    if item.kind != "record":
        return []
    offered = list(record_choices(ctx, item.record))
    if value and value not in {v for v, _ in offered}:
        title = record_title(ctx, item.record, value)
        if title is not None:
            offered.insert(0, (value, title))
    return offered


def _draw(
    request: Request,
    page: Steps,
    who: Asking,
    ctx: ListContext,
    index: int,
    reached: int,
    values: Mapping[str, str],
    errors: Mapping[str, str] | None = None,
    said: str = "",
    status: int = 200,
) -> Response:
    step = page.steps[index]
    steps = [
        {
            "label": who.label(s.title),
            "state": "current" if i == index else "done" if i < reached else "upcoming",
            "href": f"{who.path}?{urlencode({'step': s.code})}",
        }
        for i, s in enumerate(page.steps)
    ]
    fields = [
        {
            "name": f.name,
            "label": who.label(f.label),
            # a typed amount is text: a number box refuses decimals by itself
            "kind": "text" if f.value_type in ("decimal", "money") else f.kind,
            "required": f.required,
            "value": values.get(f.name, f.default),
            "error": who.words[errors[f.name]] if errors and f.name in errors else "",
            "options": _options(ctx, f, values.get(f.name, f.default)),
        }
        for f in step.fields
    ]
    return private(
        render(
            request,
            "staff_workspace/steps.html",
            {
                "title": who.label(page.title),
                "words": who.words,
                "address": who.path,
                "steps": steps,
                "step": step.code,
                "fields": fields,
                "last": index == len(page.steps) - 1,
                "back": steps[index - 1]["href"] if index else "",
                "started": reached > 0,
                "said": who.words.get(said, said),
            },
            status_code=status,
        )
    )


def _index(steps: Sequence[Step], code: str | None, otherwise: int) -> int:
    return next((i for i, s in enumerate(steps) if s.code == code), otherwise)


def _choose(request: Request, page: Steps, ctx: ListContext, name: str) -> Response:
    """The options of one record box whose title holds the typed words."""
    item = next((f for s in page.steps for f in s.fields if f.name == name), None)
    if item is None or item.kind != "record":
        return not_available()
    words = request.query_params.get("q", "").replace("\x00", "").strip()[:100]
    found = [("", ""), *record_choices(ctx, item.record, words)]
    return HTMLResponse(
        "".join(
            f'<option value="{escape(value)}">{escape(title)}</option>'
            for value, title in found
        ),
        headers=dict(NO_STORE),
    )


def get(request: Request, page: Steps, db: Any, tenant: Any, party: Any) -> Response:
    who = asking(request, db, tenant, party, page)
    if who is None:
        return not_available()
    ctx = _context(who, db, tenant, party, page)
    if name := request.query_params.get("choose"):
        return _choose(request, page, ctx, name)
    draft = page_drafts.load(db, tenant.id, party.id, page.code)
    reached = min(draft.reached, len(page.steps) - 1) if draft else 0
    # Taken up where it was left; only a step already reached may be asked for.
    index = min(_index(page.steps, request.query_params.get("step"), reached), reached)
    said = "saved" if request.query_params.get("done") and not draft else ""
    answers = draft.answers if draft else {}
    return _draw(request, page, who, ctx, index, reached, answers, said=said)


def post(
    request: Request, page: Steps, db: Any, tenant: Any, party: Any, form: Any
) -> Response:
    who = asking(request, db, tenant, party, page)
    if who is None:
        return not_available()
    if form.get("discard"):
        page_drafts.discard(db, tenant.id, party.id, page.code)
        return redirect(who.path)
    ctx = _context(who, db, tenant, party, page)
    last = len(page.steps) - 1
    index = _index(page.steps, form.get("step"), -1)
    # Locked, so that two sends of the last step save once.
    draft = page_drafts.load(db, tenant.id, party.id, page.code, lock=True)
    reached = draft.reached if draft else 0
    if index < 0 or index > reached:
        return redirect(who.path)
    step = page.steps[index]
    answers = dict(draft.answers) if draft else {}
    typed = _typed(step, form)
    shown = {**answers, **typed}
    if errors := step_errors(ctx, step, typed):
        return _draw(request, page, who, ctx, index, reached, shown, errors, status=422)
    if index < last:
        # The last step's answers are never stored.
        page_drafts.save(
            db,
            tenant.id,
            party.id,
            page.code,
            page_drafts.Draft(max(reached, index + 1), shown),
            keep_days=keep_days(db, tenant.id),
        )
        address = urlencode({"step": page.steps[index + 1].code})
        return redirect(f"{who.path}?{address}")
    values: dict[str, str] = {}
    for position, earlier in enumerate(page.steps):
        # Rights and choices may have changed since the step was kept.
        part = typed if position == last else _typed(earlier, answers)
        if step_errors(ctx, earlier, part):
            return redirect(f"{who.path}?{urlencode({'step': earlier.code})}")
        values.update(part)
    try:
        with db.begin_nested():
            page_drafts.discard(db, tenant.id, party.id, page.code)
            page.finish(ctx, values)
    except StepsRefused as refused:
        said = who.label(refused.word)
        return _draw(
            request, page, who, ctx, index, reached, shown, said=said, status=422
        )
    except IntegrityError:
        _log.warning("steps %s refused by the database", page.code, exc_info=True)
        return _draw(
            request, page, who, ctx, index, reached, shown, said="refused", status=422
        )
    return redirect(f"{who.path}?done=1")

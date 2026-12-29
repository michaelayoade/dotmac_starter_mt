"""The automations page: the rules, one rule's form with its trial, its runs."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from dotmac_kernel.automation_port import RuleExample, effects, rule_examples
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.lists import list_slot
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_workflow_runtime import automation_again, ready_sets
from dotmac_workflow_runtime import automations as rules
from dotmac_workflow_runtime.automation_conditions import rows_of_tree, tree_of
from dotmac_workflow_runtime.automation_models import (
    EVENTS,
    AutomationRule,
    AutomationRun,
)
from dotmac_workflow_runtime.record_line import LIST as LINE_LIST
from dotmac_workflow_runtime.record_line import ROUTE as LINE_ROUTE

router = APIRouter(prefix="/automations", tags=["web"])
# before the rule's own address, which would take the words for a rule's id
list_slot(
    router,
    LINE_LIST.code,
    name=LINE_ROUTE,
    path="/on-a-record",
    permission=LINE_LIST.read,
)

_NS = "workflow/admin/automations/"
_EVENT_WORDS = {
    "made": "A record is made",
    "changed": "A record is changed",
    "status": "A status is reached",
    "date": "A date is reached",
    "schedule": "On a schedule",
}
_OPERATOR_WORDS = {
    "is": "is",
    "is_not": "is not",
    "contains": "contains",
    "greater": "is after or above",
    "less": "is before or below",
    "empty": "is empty",
    "not_empty": "is filled in",
}


def template_dir() -> Path:
    return Path(__file__).resolve().parent / "templates"


async def read_form(request: Request) -> dict[str, str]:
    form = await request.form()
    return {k: v for k, v in form.multi_items() if isinstance(v, str)}


def _given(form: dict[str, str]) -> rules.RuleInput:
    rows = []
    at = 0
    while f"field{at}" in form:
        if form[f"field{at}"]:
            rows.append(
                {
                    "field": form[f"field{at}"],
                    "op": form.get(f"op{at}", "is"),
                    "value": form.get(f"value{at}", "").strip(),
                    "was": form.get(f"was{at}", ""),
                    "negate": form.get(f"negate{at}", ""),
                    "group": form.get(f"group{at}", "").strip(),
                }
            )
        at += 1
    effect = form.get("effect", "")
    mine = f"{effect}:"
    values = {
        k.removeprefix(mine): v.strip() for k, v in form.items() if k.startswith(mine)
    }

    def number(name: str, default: int) -> int:
        try:
            return int(form.get(name, "") or default)
        except ValueError:
            raise rules.RuleError("Give a whole number.") from None

    event = form.get("event", "")
    return rules.RuleInput(
        name=form.get("name", ""),
        record_kind=form.get("record_kind", ""),
        event=event,
        event_value=form.get(f"value_of_{event}", ""),
        offset_days=number("offset_days", 0),
        conditions=tree_of(form.get("match", "all"), rows),
        effect=effect,
        values=values,
        position=number("position", 100),
        stop_others="stop_others" in form,
        at_time=form.get("at_time", "").strip(),
        once="once" in form,
    )


def _people(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    found = db.execute(
        select(Party.id, Party.display_name)
        .where(Party.tenant_id == tenant_id)
        .order_by(Party.display_name)
        .limit(500)
    )
    return [(str(row.id), row.display_name) for row in found]


def _versions(db: Session, tenant_id: UUID, rule_id: UUID) -> list[dict[str, Any]]:
    found = rules.versions_of(db, tenant_id, rule_id)
    names = dict(_people(db, tenant_id))
    return [
        {
            "version": v.version,
            "saved_by": names.get(str(v.saved_by), ""),
            "saved_at": v.saved_at,
            "published_by": names.get(str(v.published_by), ""),
            "published_at": v.published_at,
        }
        for v in found
    ]


def _form_page(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    given: rules.RuleInput,
    *,
    rule: AutomationRule | None,
    problem: str = "",
    trial: rules.Trial | None = None,
    preview: rules.Preview | None = None,
    back: rules.LookBack | None = None,
    status: int = 200,
) -> HTMLResponse:
    """The choices are those of this person: fields they see, actions they may
    do and the definition opens to rules."""
    kinds = rules.resources()
    item = kinds.get(given.record_kind)
    match, rows = rows_of_tree(given.conditions)
    context: dict[str, Any] = {
        "active_nav": "workflow.automations",
        "rule": rule,
        "given": given,
        "problem": problem,
        "trial": trial,
        "preview": preview,
        "back": back,
        "days": back.days if back else 7,
        "may_do": "",
        "withheld": [],
        "match": match,
        "matches": [("all", "All of them"), ("any", "Any of them")],
        "latest": 0 if rule is None else rules.latest_version(db, tenant.id, rule.id),
        "versions": [] if rule is None else _versions(db, tenant.id, rule.id),
        "past": [],
        "kinds": sorted(
            (code, one.model.__kind__.name)
            for code, one in kinds.items()
            if rules.holds(db, tenant.id, party.id, one.model.__kind__.read)
        ),
        "events": [(e, _EVENT_WORDS[e]) for e in EVENTS],
        "operators": list(_OPERATOR_WORDS.items()),
        "periods": [(p, f"Every {p}") for p in rules.PERIODS],
        "item": None,
    }
    if item is not None and given.record_kind in dict(context["kinds"]):
        ctx = rules._context(db, tenant.id, party.id, item, datetime.now(UTC))
        offered = rules.fields_offered(ctx, item)
        table = item.model.__table__
        kind = item.model.__kind__
        effects = rules.effects_offered(ctx)
        does = dict(
            [
                *(
                    (f"action:{code}", label)
                    for code, label in rules.actions_offered(ctx, item).items()
                ),
                *((code, effect.label) for code, effect in effects.items()),
            ]
        )
        context.update(
            may_do=does.get(given.effect, ""),
            withheld=rules.actions_withheld(ctx, item),
            item=item,
            fields=list(offered.items()),
            statuses=[
                (s, s.replace("_", " ").capitalize())
                for s in getattr(table.columns[kind.lifecycle.column].type, "enums", ())
            ]
            if kind.lifecycle.column in table.columns
            else [],
            dates=[
                (name, label)
                for name, label in offered.items()
                if name in table.columns
                and table.columns[name].type.python_type.__name__
                in ("date", "datetime")
            ],
            actions=[
                *(
                    (f"action:{code}", label)
                    for code, label in rules.actions_offered(ctx, item).items()
                ),
                *((code, effect.label) for code, effect in effects.items()),
            ],
            effects=list(effects.values()),
            rows=[*rows, {}, {}],
            past=[
                (str(e.id), f"{e.when:%Y-%m-%d %H:%M} {e.title}")
                for e in rules.past_events(db, tenant.id, party.id, given)
            ],
            people=_people(db, tenant.id)
            if any(f.kind == "person" for e in effects.values() for f in e.fields)
            else [],
        )
    return render(request, _NS + "form.html", context, status_code=status)


def _examples(db: Session, tenant: Tenant, party: Party) -> list[RuleExample]:
    """The ready rules this person could make here: the kind is loaded and
    theirs to read, and what it does is offered to them."""
    kinds = rules.resources()
    found = []
    for example in rule_examples():
        item = kinds.get(example.record_kind)
        effect = effects().get(example.effect)
        if (
            item is not None
            and effect is not None
            and rules.holds(db, tenant.id, party.id, item.model.__kind__.read)
            and rules.holds(db, tenant.id, party.id, effect.right)
        ):
            found.append(example)
    return found


@router.get("", name="list", response_model=None)
def automations_list(
    request: Request,
    put_away: str = Query(""),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.READ)),
) -> HTMLResponse:
    found = db.scalars(
        select(AutomationRule)
        .where(
            AutomationRule.tenant_id == tenant.id,
            AutomationRule.archived_at.is_not(None)
            if put_away
            else AutomationRule.archived_at.is_(None),
        )
        .order_by(
            AutomationRule.record_kind, AutomationRule.position, AutomationRule.name
        )
    ).all()
    kinds = rules.resources()
    dropped = dict(
        db.execute(
            select(AutomationRun.rule_id, func.count())
            .where(
                AutomationRun.tenant_id == tenant.id,
                AutomationRun.outcome == rules.STOPPED_OUTCOME,
            )
            .group_by(AutomationRun.rule_id)
        ).all()
    )
    rows = [
        {
            "id": rule.id,
            "dropped": dropped.get(rule.id, 0),
            "name": rule.name,
            "kind": kinds[rule.record_kind].model.__kind__.name
            if rule.record_kind in kinds
            else rule.record_kind,
            "event": _EVENT_WORDS[rule.event],
            "order": rule.position,
            "state": "Put away"
            if rule.archived_at is not None
            else rule.paused_reason
            or (
                "Draft"
                if rule.published_version is None
                else ("On" if rule.enabled else "Off")
            ),
        }
        for rule in found
    ]
    manage = rules.holds(db, tenant.id, party.id, rules.MANAGE)
    return render(
        request,
        _NS + "index.html",
        {
            "active_nav": "workflow.automations",
            "rows": rows,
            "manage": manage,
            "examples": _examples(db, tenant, party) if manage else [],
            "stopped": rules.stopped(db, tenant.id),
            "put_away": bool(put_away),
        },
    )


@router.get("/new", name="new", response_model=None)
def automations_new(
    request: Request,
    record_kind: str = Query(""),
    example: str = Query(""),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse:
    given = rules.RuleInput("", record_kind, "made", "")
    ready = next((e for e in _examples(db, tenant, party) if e.code == example), None)
    if ready is not None:
        given = rules.RuleInput(
            ready.label,
            ready.record_kind,
            ready.event,
            ready.effect,
            event_value=ready.event_value,
            values=dict(ready.values),
            offset_days=ready.offset_days,
            conditions=[
                {"field": name, "op": op, "value": value}
                for name, op, value in ready.conditions
            ],
        )
    return _form_page(request, db, tenant, party, given, rule=None)


def _sets_page(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    problem: str = "",
) -> HTMLResponse:
    manage = rules.holds(db, tenant.id, party.id, rules.MANAGE)
    found = ready_sets.states(db, tenant.id)
    offered = effects()
    asked = {
        f"{one.delivered.code}/{state.step.code}": offered[state.step.effect].fields
        for one in found
        for state in one.steps
        if state.step.effect in offered
    }
    return render(
        request,
        _NS + "sets.html",
        {
            "active_nav": "workflow.automations",
            "sets": found,
            "fields": asked,
            "manage": manage,
            "problem": problem,
            "people": _people(db, tenant.id) if manage else [],
        },
        status_code=400 if problem else 200,
    )


@router.get("/sets", name="sets", response_model=None)
def automations_sets(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.READ)),
) -> HTMLResponse:
    return _sets_page(request, db, tenant, party)


@router.post("/sets/{set_code}/step/{step_code}", name="step", response_model=None)
def automations_step(
    request: Request,
    set_code: str,
    step_code: str,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse | RedirectResponse:
    try:
        if form.get("on") == "1":
            ready_sets.switch_on(db, tenant.id, party.id, set_code, step_code, form)
        else:
            ready_sets.switch_off(db, tenant.id, party.id, set_code, step_code)
    except rules.RuleError as refusal:
        return _sets_page(request, db, tenant, party, str(refusal))
    return RedirectResponse(surface_path(request, "sets"), status_code=303)


@router.post("/sets/{set_code}/take-over", name="take_over", response_model=None)
def automations_take_over(
    request: Request,
    set_code: str,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse | RedirectResponse:
    try:
        ready_sets.take_over(db, tenant.id, party.id, set_code)
    except rules.RuleError as refusal:
        return _sets_page(request, db, tenant, party, str(refusal))
    return RedirectResponse(surface_path(request, "sets"), status_code=303)


@router.get("/{rule_id}", name="edit", response_model=None)
def automations_edit(
    request: Request,
    rule_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse:
    rule = rules.rule_of(db, tenant.id, rule_id)
    given = rules.draft_of(db, tenant.id, rule)
    return _form_page(request, db, tenant, party, given, rule=rule)


def _submit(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    form: dict[str, str],
    rule_id: UUID | None,
) -> HTMLResponse | RedirectResponse:
    rule = None if rule_id is None else rules.rule_of(db, tenant.id, rule_id)
    given = rules.RuleInput("", form.get("record_kind", ""), "made", "")
    try:
        given = _given(form)
        if "look_back" in form:
            back = rules.look_back(
                db,
                tenant.id,
                party.id,
                given,
                int(form.get("days") or 7) if form.get("days", "7").isdigit() else 0,
            )
            return _form_page(request, db, tenant, party, given, rule=rule, back=back)
        if "trial" in form:
            found = rules.trial(db, tenant.id, party.id, given)
            return _form_page(request, db, tenant, party, given, rule=rule, trial=found)
        if "preview" in form:
            seen = rules.preview(
                db, tenant.id, party.id, given, form.get("past_event", "")
            )
            return _form_page(
                request, db, tenant, party, given, rule=rule, preview=seen
            )
        version = form.get("version", "")
        saved = rules.save_rule(
            db,
            tenant.id,
            party.id,
            given,
            rule_id=rule_id,
            seen_version=int(version) if version.isdigit() else None,
        )
    except rules.RuleError as refusal:
        return _form_page(
            request,
            db,
            tenant,
            party,
            given,
            rule=rule,
            problem=str(refusal),
            status=400,
        )
    return RedirectResponse(
        surface_path(request, "edit", rule_id=saved.id), status_code=303
    )


@router.post("/new", name="create", response_model=None)
def automations_create(
    request: Request,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse | RedirectResponse:
    return _submit(request, db, tenant, party, form, None)


@router.post("/{rule_id}", name="save", response_model=None)
def automations_save(
    request: Request,
    rule_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse | RedirectResponse:
    return _submit(request, db, tenant, party, form, rule_id)


@router.post("/{rule_id}/publish", name="publish", response_model=None)
def automations_publish(
    request: Request,
    rule_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse | RedirectResponse:
    version = form.get("version", "")
    try:
        rules.publish(
            db,
            tenant.id,
            party.id,
            rule_id,
            int(version) if version.isdigit() else 0,
        )
    except rules.RuleError as refusal:
        return _refused(request, db, tenant, party, rule_id, refusal)
    return RedirectResponse(surface_path(request, "list"), status_code=303)


@router.post("/{rule_id}/switch", name="switch", response_model=None)
def automations_switch(
    request: Request,
    rule_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse | RedirectResponse:
    try:
        rules.switch(db, tenant.id, party.id, rule_id, on=form.get("on") == "1")
    except rules.RuleError as refusal:
        return _refused(request, db, tenant, party, rule_id, refusal)
    return RedirectResponse(surface_path(request, "list"), status_code=303)


@router.post("/{rule_id}/put-away", name="put_away", response_model=None)
def automations_put_away(
    request: Request,
    rule_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse | RedirectResponse:
    act = rules.bring_back if form.get("back") == "1" else rules.archive
    try:
        act(db, tenant.id, party.id, rule_id)
    except rules.RuleError as refusal:
        return _refused(request, db, tenant, party, rule_id, refusal)
    return RedirectResponse(surface_path(request, "list"), status_code=303)


def _refused(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    rule_id: UUID,
    refusal: Exception,
) -> HTMLResponse:
    rule = rules.rule_of(db, tenant.id, rule_id)
    return _form_page(
        request,
        db,
        tenant,
        party,
        rules.draft_of(db, tenant.id, rule),
        rule=rule,
        problem=str(refusal),
        status=400,
    )


@router.get("/{rule_id}/runs", name="runs", response_model=None)
def automations_runs(
    request: Request,
    rule_id: UUID,
    again: str = Query(""),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.READ)),
) -> HTMLResponse:
    return _runs_page(request, db, tenant, party, rule_id, again)


@router.post("/{rule_id}/runs/{run_id}/again", name="again", response_model=None)
def automations_again(
    request: Request,
    rule_id: UUID,
    run_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(rules.MANAGE)),
) -> HTMLResponse | RedirectResponse:
    try:
        automation_again.try_again(db, tenant.id, party.id, rule_id, run_id)
    except rules.RuleError as refusal:
        return _runs_page(request, db, tenant, party, rule_id, "", str(refusal))
    return RedirectResponse(
        surface_path(request, "runs", rule_id=rule_id), status_code=303
    )


def _runs_page(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    rule_id: UUID,
    again: str,
    problem: str = "",
) -> HTMLResponse:
    rule = rules.rule_of(db, tenant.id, rule_id)
    found = db.scalars(
        select(AutomationRun)
        .where(AutomationRun.tenant_id == tenant.id, AutomationRun.rule_id == rule.id)
        .order_by(AutomationRun.made_at.desc())
        .limit(100)
    ).all()
    # the outcome may repeat a record's title: only for who may see the records
    item = rules.resources().get(rule.record_kind)
    may_see = item is not None and rules.holds(
        db, tenant.id, party.id, item.model.__kind__.read
    )
    titles = {}
    if may_see and item is not None:
        ctx = rules._context(db, tenant.id, party.id, item, datetime.now(UTC))
        seen = rules.rows_of(ctx, item, list({run.record_id for run in found}))
        title = item.model.__kind__.title
        titles = {key: row.get(title) for key, row in seen.items()}
    manage = may_see and rules.holds(db, tenant.id, party.id, rules.MANAGE)
    tried = automation_again.tried(db, tenant.id, rule.id)
    names = dict(_people(db, tenant.id))
    rows = [
        {
            "id": run.id,
            "when": run.made_at,
            "record": titles.get(str(run.record_id)) or str(run.record_id),
            "status": run.status,
            "outcome": run.outcome if may_see else "",
            "asked_by": names.get(str(run.asked_by), ""),
            "tried": str(run.id) in tried,
            "may_again": manage and run.status == "failed" and str(run.id) not in tried,
        }
        for run in found
    ]
    preview, run_id = None, None
    if again and manage:
        try:
            run_id = UUID(again)
            preview = automation_again.preview(
                db, tenant.id, party.id, rule.id, run_id
            )
        except ValueError:
            problem = "There is no such run."
        except rules.RuleError as refusal:
            problem = str(refusal)
    return render(
        request,
        _NS + "runs.html",
        {
            "active_nav": "workflow.automations",
            "rule": rule,
            "rows": rows,
            "preview": preview,
            "run_id": run_id,
            "problem": problem,
        },
        status_code=400 if problem else 200,
    )


__all__ = ["router", "template_dir"]

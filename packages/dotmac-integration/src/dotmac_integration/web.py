"""The connection page: one for every kind of connection.

Thin adapters over :mod:`dotmac_integration.connections` and
:mod:`dotmac_integration.flows`. A refused form is drawn again with what was
typed, except a password, which no page ever carries.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import other_work, staff_sign_in
from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.config import in_production
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import list_slot
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_versions import require_same, stamp
from dotmac_kernel.records import RECORD_SLOT_ATTR
from dotmac_kernel.resource_api import open_fields
from dotmac_kernel.templating import render, titled
from dotmac_kernel.web_deps import require_web_party, require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from dotmac_integration import (
    checks,
    connections,
    copying,
    failed,
    flows,
    mapping,
    messages,
    record_telling,
    source_marks,
    telling_address,
    uses,
)
from dotmac_integration.admission import PAUSED_WORDS
from dotmac_integration.callbacks import PREFIX as CALLBACK_PREFIX
from dotmac_integration.connection_test import (
    CHANGED,
    TASK,
    idle,
    untested_reason,
)
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.differences import DIFFERENCES_LIST
from dotmac_integration.ingress import PAUSED
from dotmac_integration.lifecycle import LIVE_STATES
from dotmac_integration.local import second_sender
from dotmac_integration.models import TenantOutsideFault
from dotmac_integration.operations import health_report
from dotmac_integration.outstanding import (
    NotHeld,
    dont_send,
    retired_with_work,
    waiting,
)
from dotmac_integration.outward import NOT_REAL
from dotmac_integration.poll_schedule import resume_flow
from dotmac_integration.visitors import WEBSITES, websites_of

READ = "integration.connections.read"
MANAGE = "integration.connections.manage"
_PAGES = "integration/admin/connections/"

router = APIRouter(prefix="/connections", tags=["web"])
# before the routes of one connection, so its address is not read as one
list_slot(
    router,
    DIFFERENCES_LIST.code,
    name=DIFFERENCES_LIST.route,
    path="/differences",
    permission=READ,
)


def template_dir() -> Path:
    return Path(__file__).resolve().parent / "templates"


async def read_form(request: Request) -> dict[str, str]:
    """Posted text fields; the last one of a repeated name wins (switches)."""
    form = await request.form()
    return {k: v for k, v in form.multi_items() if isinstance(v, str)}


viewing = require_web_permission(READ)
changing = require_web_permission(MANAGE, READ)


def _may_change(db: Session, tenant: Tenant, party: Party) -> bool:
    return authorize_party(db, tenant=tenant, party=party, code=MANAGE)


def _found(db: Session, tenant: Tenant, connection_id: UUID) -> Any:
    found = connections.get(db, tenant.id, connection_id)
    if found is None:
        raise HTTPException(status_code=404)
    return found


def _go(request: Request, connection_id: UUID) -> RedirectResponse:
    return RedirectResponse(
        surface_path(request, "detail", connection_id=connection_id), status_code=303
    )


def _passed(config: Mapping[str, Any]) -> dict[str, str]:
    """What the test counted, where it counted: a list of websites reaches
    nothing outside, so "passed" alone would say more than was looked at."""
    if not isinstance(config.get(WEBSITES), list):
        return {"label": "Test passed", "tone": "positive"}
    count = len(websites_of(config))
    if not count:
        return {"label": "No website listed: nobody is answered", "tone": "warning"}
    word = "website" if count == 1 else "websites"
    return {"label": f"Test passed: {count} {word} listed", "tone": "positive"}


def _state(installation: Any, revision: Any) -> list[dict[str, str]]:
    on = installation.state == "enabled"
    badges = [{"label": "On" if on else "Off", "tone": "positive" if on else "neutral"}]
    if installation.state in ("quarantined", "retired"):
        label = installation.state.capitalize()
        badges = [{"label": label, "tone": "negative"}]
    elif (
        revision is not None
        and (revision.config_json or {}).get("source_application")
        and not revision.secret_refs
    ):
        badges.append({"label": "Key missing", "tone": "warning"})
    status = None if revision is None else revision.validation_status
    if status == "valid" and revision.validation_errors == [connections.NOT_TESTED]:
        badges.append({"label": "Saved, not tested", "tone": "warning"})
    elif status == "valid":
        badges.append(_passed(revision.config_json or {}))
    elif status == "invalid" and revision.validation_errors == [CHANGED]:
        badges.append(
            {
                "label": "Not turned on: changed during the test, test again",
                "tone": "warning",
            }
        )
    elif status == "invalid" and revision.validation_errors == ["no_flow_declared"]:
        label = "Not turned on: nothing in this application uses this connection"
        badges.append({"label": label, "tone": "warning"})
    elif status == "invalid":
        codes = ", ".join(revision.validation_errors or ())
        badges.append(
            {
                "label": f"Test failed: {codes.replace('_', ' ')}",
                "tone": "negative",
            }
        )
    else:
        badges.append({"label": "Not tested", "tone": "warning"})
    return badges + _connector_says(installation, revision)


def _connector_says(installation: Any, revision: Any) -> list[dict[str, str]]:
    """Why it was not tested, and that nothing here uses it."""
    registry = connector_registry()
    key = installation.connector_key
    if revision is None or key not in registry.keys:
        return []
    plugin, config = registry.plugin(key), dict(revision.config_json or {})
    said = []
    if revision.validation_errors == [connections.NOT_TESTED]:
        if reason := untested_reason(plugin, config):
            said.append({"label": reason, "tone": "neutral"})
    if revision.validation_status == "valid" and idle(plugin, key, config):
        label = "Nothing in this application uses it"
        said.append({"label": label, "tone": "warning"})
    return said


def _list_state(found: Any) -> list[dict[str, str]]:
    """What one list is doing: paused and why, behind, failing, last read."""
    if found is None:
        return [{"label": "Not read yet", "tone": "neutral"}]
    badges = []
    if found.paused_code:
        reason = found.paused_code.replace("_", " ")
        badges.append({"label": f"Paused: {reason}", "tone": "negative"})
    elif found.success_due_by and found.success_due_by < datetime.now(UTC):
        badges.append({"label": "Behind", "tone": "negative"})
    if found.attempt_count and found.last_failure_code:
        reason = found.last_failure_code.replace("_", " ")
        badges.append({"label": f"Last read failed: {reason}", "tone": "warning"})
    if found.last_success_at:
        when = found.last_success_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        badges.append({"label": f"Last read {when}", "tone": "neutral"})
    else:
        badges.append({"label": "Not read yet", "tone": "neutral"})
    return badges


def _record_state(db: Session, tenant: Tenant, connection_id: UUID) -> list[Any]:
    report = health_report(db, tenant_id=tenant.id, installation_id=connection_id)
    counted = (
        (report.records_failing, "Records failing", "warning"),
        (report.records_given_up, "Records given up", "negative"),
    )
    return [
        {"label": f"{label}: {count}", "tone": tone}
        for count, label, tone in counted
        if count
    ]


def _refused_calls(
    db: Session, tenant: Tenant, connection_id: UUID
) -> list[dict[str, str]]:
    """A provider is answered before its key is checked and may not send again,
    so a wrong key is said on the connection itself."""
    last = db.scalar(
        sa.select(sa.func.max(TenantOutsideFault.last_at)).where(
            TenantOutsideFault.tenant_id == tenant.id,
            TenantOutsideFault.installation_id == connection_id,
            TenantOutsideFault.code == "signature_rejected",
        )
    )
    if last is None:
        return []
    when = last.strftime("%Y-%m-%d %H:%M UTC")
    return [{"label": f"Call refused {when}: wrong key", "tone": "negative"}]


def _unconfirmed(installation: Any) -> list[dict[str, str]]:
    """What the connector's writers couldn't settle from the provider's pages.
    Shown until the connector says otherwise."""
    plugin = connector_registry().plugin(installation.connector_key)
    named = tuple(getattr(plugin, "unconfirmed", ()))
    if not named:
        return []
    badges = [{"label": f"Unconfirmed: {what}", "tone": "warning"} for what in named]
    first = "Check the first figures and leads against the provider's own"
    return [*badges, {"label": first, "tone": "warning"}]


def _shown_range(revision: Any) -> str:
    targets = [] if revision is None else revision.network_targets_json or []
    return str(targets[0]["cidr"]) if targets else ""


def _typed_config(manifest: Any, config: Mapping[str, object]) -> dict[str, str]:
    values = {}
    for item in connections.fields_of(manifest):
        value = config.get(item.name)
        if item.kind == "boolean":
            values[item.name] = "on" if value else ""
        elif isinstance(value, list | tuple):
            values[item.name] = "\n".join(str(word) for word in value)
        else:
            values[item.name] = "" if value is None else str(value)
    return values


def _form_context(plugin: Any, values: Mapping[str, str]) -> dict[str, Any]:
    manifest = plugin.manifest
    # what a connector's range is for, where it is not the connection's address
    label, note = getattr(plugin, "range_words", ("Allowed address range", ""))
    return {
        "range_label": label,
        "range_note": note,
        "fields": connections.fields_of(manifest),
        "secrets": manifest.secrets_asked,
        "has_range": bool(manifest.fleet_port_ranges),
        "values": values,
    }


def _test_mark(installation: Any) -> list[dict[str, str]]:
    if in_production() or installation.environment not in NOT_REAL:
        return []
    return [{"label": "Test", "tone": "warning"}]


def _sends(db: Session, installation: Any) -> dict[str, Any] | None:
    """What this connection sends, for a connector that sends messages."""
    plugin = connector_registry().plugin(installation.connector_key)
    served = messages.channels_of(plugin)
    if not served:
        return None
    kinds, rest = messages.used_for(db, installation)
    return {
        "channels": sorted(served),
        "kinds": ", ".join(kinds),
        "rest": rest,
        "seen": stamp({"kinds": kinds, "rest": rest}),
    }


def _answers(db: Session, installation: Any) -> list[tuple[str, bool]]:
    """``(capability, this connection answers it)``."""
    plugin = connector_registry().plugin(installation.connector_key)
    held = checks.providers(db, installation.tenant_id)
    return [
        (capability, held.get(capability) == str(installation.id))
        for capability in checks.checks_of(plugin)
    ]


def _templates(db: Session, installation: Any) -> dict[str, object] | None:
    plugin = connector_registry().plugin(installation.connector_key)
    if not hasattr(plugin, "template_list_capability"):
        return None
    kinds, rest = messages.used_for(db, installation)
    held = messages.templates_of(db, installation.tenant_id)
    listed = [
        f"{item['name']}/{item['language']}"
        for item in messages.available_templates(db, installation)
    ]
    rows = []
    for kind in (*kinds, *((messages.ANY_KIND,) if rest else ())):
        chosen = held.get(f"{installation.id}:{kind}")
        value = f"{chosen['name']}/{chosen['language']}" if chosen else ""
        options = [value, *listed] if value and value not in listed else listed
        rows.append(
            {
                "kind": kind,
                "label": "All other kinds" if kind == messages.ANY_KIND else kind,
                "value": value,
                "options": [("", "Plain text"), *((o, o) for o in options)],
            }
        )
    shown = {row["kind"]: row["value"] for row in rows}
    return {"rows": rows, "seen": stamp(shown)}


def _left_behind(db: Session, installation: Any) -> list[dict[str, str]]:
    return [
        {
            "label": "All other kinds: no template here"
            if kind == messages.ANY_KIND
            else f"{kind}: no template here",
            "tone": "warning",
        }
        for kind in messages.templates_left_behind(db, installation)
    ]


def _held_notices(db: Session, installation: Any) -> list[dict[str, str]]:
    """A paused connection still takes these, and holds them."""
    if installation.state != "disabled" or installation.state_reason != PAUSED:
        return []
    receiving = connections.receiving(db, installation, registry=connector_registry())
    if not any(has_address for _, has_address in receiving):
        return []
    label = "Payment and delivery notices still come in and wait for Apply"
    return [{"label": label, "tone": "warning"}]


def _detail(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    installation: Any,
    *,
    typed: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
    flow_errors: Mapping[str, Mapping[str, str]] | None = None,
    flow_typed: Mapping[str, Mapping[str, str]] | None = None,
    address: str | None = None,
) -> HTMLResponse:
    registry = connector_registry()
    if installation.connector_key not in registry.keys:
        return render(
            request,
            _PAGES + "index.html",
            {"rows": [], "actions": [], "faults": registry.faults},
        )
    revision = connections.current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    plugin = registry.plugin(installation.connector_key)
    manifest = plugin.manifest
    values = _typed_config(manifest, config)
    if installation.connector_key == record_telling.CONNECTOR_KEY:
        values["address"] = telling_address.masked(values.get("address", ""))
    values["allowed_range"] = _shown_range(revision)
    if typed is not None:
        values = {
            **values,
            **{k[2:]: v for k, v in typed.items() if k.startswith("c_")},
            "allowed_range": typed.get("allowed_range", ""),
        }
    rows = []
    lists = connections.lists_of(db, installation)
    for flow in flows.flows_of(
        installation.connector_key,
        config,
        connections.capabilities_of(db, installation),
    ):
        held = flows.flow_settings(db, tenant.id, installation.id, flow.code)
        rows.append(
            {
                "flow": flow,
                "source": config.get("source_application", ""),
                "confirm": source_marks.shown(
                    db,
                    tenant.id,
                    str(config.get("source_application") or ""),
                    installation.id,
                ),
                "seen": source_marks.waiting_for(
                    db, tenant.id, str(config.get("source_application") or "")
                ),
                "compare": source_marks.compared_wait(
                    db, tenant.id, str(config.get("source_application") or "")
                ),
                "second": flow.one_connection
                and bool(second_sender(db, tenant.id, installation.id, flow.code)),
                "comparison": copying.comparison(db, installation, flow),
                "settings": flows.FLOW_SETTINGS,
                "values": (flow_typed or {}).get(flow.code) or held,
                "version": flows.version(held),
                "errors": (flow_errors or {}).get(flow.code, {}),
                "state": _list_state(lists.get(flow.resource)),
                "paused": bool(getattr(lists.get(flow.resource), "paused_as", None)),
            }
        )
    return render(
        request,
        _PAGES + "detail.html",
        {
            "connection": installation,
            "badges": _state(installation, revision)
            + _test_mark(installation)
            + _record_state(db, tenant, installation.id)
            + _refused_calls(db, tenant, installation.id)
            + _unconfirmed(installation)
            + _left_behind(db, installation)
            + _held_notices(db, installation),
            "errors": errors or {},
            "needed": uses.of(db, tenant.id, installation.id),
            "takeovers": []
            if installation.state == "retired"
            else mapping.takeovers(db, tenant_id=tenant.id, installation=installation),
            "flow_rows": rows,
            "failed": failed.listed(db, installation),
            "waiting": ([], None)
            if installation.state == "enabled"
            else waiting(db, installation),
            # also on a retired connection, where nothing else can be changed
            "may_close": _may_change(db, tenant, party),
            "receiving": connections.receiving(
                db, installation, registry=connector_registry()
            ),
            "callback_address": address,
            "sends": _sends(db, installation),
            "answers": (answered := _answers(db, installation)),
            "answers_seen": stamp(dict(answered)),
            "templates": _templates(db, installation),
            "may_change": _may_change(db, tenant, party)
            and installation.state != "retired",
            "live": installation.state in LIVE_STATES,
            "version": connections.stamp(db, installation),
            "staff_use": str(installation.id) in staff_sign_in.on_codes(db, tenant.id),
            **titled(request, installation.name),
            **_form_context(plugin, values),
        },
    )


@router.get("", name="list", response_model=None)
def index(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(viewing),
) -> HTMLResponse:
    rows = []
    for installation in [
        *connections.listed(db, tenant.id),
        *retired_with_work(db, tenant.id),
    ]:
        revision = connections.current_revision(db, installation)
        rows.append(
            {
                "connection": installation,
                "kind": installation.connector_key.replace("_", " ").capitalize(),
                "badges": _state(installation, revision)
                + _test_mark(installation)
                + (
                    [{"label": "Records differ", "tone": "warning"}]
                    if copying.differs(db, installation)
                    else []
                )
                + (
                    []
                    if installation.connector_key in connector_registry().keys
                    else [{"label": "Connector not working", "tone": "danger"}]
                ),
            }
        )
    actions = []
    if _may_change(db, tenant, party):
        for key in sorted(connector_registry().keys):
            actions.append(
                {
                    "label": f"Add {key.replace('_', ' ')}",
                    "href": f"{surface_path(request, 'new_form')}?kind={key}",
                    "variant": "primary",
                }
            )
    if copying.declared():
        actions.append(
            {
                "label": "Offered data",
                "href": surface_path(request, "offered"),
                "variant": "secondary",
            }
        )
    return render(
        request,
        _PAGES + "index.html",
        {"rows": rows, "actions": actions, "faults": connector_registry().faults},
    )


def _new_page(
    request: Request,
    kind: str,
    typed: Mapping[str, str],
    errors: Mapping[str, str],
) -> HTMLResponse:
    registry = connector_registry()
    if kind not in registry.keys:
        raise HTTPException(status_code=404)
    values = {k[2:]: v for k, v in typed.items() if k.startswith("c_")}
    if not typed:
        # A switch starts as the connector says (certificate checking is on),
        # and so does a required setting that has a default.
        fields = connections.fields_of(registry.plugin(kind).manifest)
        values = {
            item.name: "on"
            for item in fields
            if item.kind == "boolean" and item.rule.get("default") is True
        }
        values.update(
            (item.name, str(item.rule["default"]))
            for item in fields
            if item.required and item.kind != "boolean" and "default" in item.rule
        )
    values["allowed_range"] = typed.get("allowed_range", "")
    values["name"] = typed.get("name", "")
    return render(
        request,
        _PAGES + "new.html",
        {
            "kind": kind,
            "errors": errors,
            **titled(request, "New connection"),
            "asks_reaches": connections.asks_reaches(registry.plugin(kind).manifest),
            "reaches": typed.get("reaches", ""),
            **_form_context(registry.plugin(kind), values),
        },
    )


@router.get("/new", name="new_form", response_model=None)
def new_form(
    request: Request, kind: str, _party: Party = Depends(changing)
) -> HTMLResponse:
    return _new_page(request, kind, {}, {})


def _save(
    db: Session,
    tenant: Tenant,
    party: Party,
    form: Mapping[str, str],
    connection_id: UUID | None,
) -> Any:
    try:
        return connections.save(
            db,
            tenant_id=tenant.id,
            registry=connector_registry(),
            connection_id=connection_id,
            connector_key=form.get("kind", ""),
            name=form.get("name", ""),
            given={k[2:]: v for k, v in form.items() if k.startswith("c_")},
            allowed_range=form.get("allowed_range", ""),
            passwords={k[2:]: v for k, v in form.items() if k.startswith("p_")},
            actor_party_id=party.id,
            seen=form.get("version"),
            same_account=form.get("same_account") == "on",
            reaches=form.get("reaches", ""),
        )
    except LookupError:
        raise HTTPException(status_code=404) from None


@router.post("/new", name="create", response_model=None)
def create(
    request: Request,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    try:
        installation = _save(db, tenant, party, form, None)
    except connections.ConnectionRefused as refused:
        return _new_page(request, form.get("kind", ""), form, refused.errors)
    return _go(request, installation.id)


def _hold_choices(db: Session, tenant_id: UUID) -> None:
    """One save of the choices all connections share at a time, until it ends:
    what the form drew is compared with what is stored by then."""
    key = f"integration.choices:{tenant_id}"
    db.execute(
        sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0)))
    )


def _changed(shown: Mapping[str, object], form: Mapping[str, str]) -> bool:
    """Whether what the form was drawn from is no longer what is stored."""
    try:
        require_same(stamp(shown), form.get("seen", ""))
    except ConflictError:
        return True
    return False


def _published_page(
    request: Request, db: Session, tenant: Tenant, party: Party, error: str = ""
) -> HTMLResponse:
    lists = []
    for item in copying.declared():
        chosen = copying.offered(db, tenant.id, item)
        lists.append(
            {
                "code": item.code,
                "seen": stamp({"chosen": sorted(chosen)}),
                "fields": [
                    (name, name in chosen) for name in sorted(open_fields(item.columns))
                ],
            }
        )
    return render(
        request,
        _PAGES + "offered.html",
        {
            "lists": lists,
            "stopped": copying.restore_state(db, tenant.id)[1],
            "may_change": _may_change(db, tenant, party),
            "error": error,
            **titled(request, "Offered data"),
        },
    )


@router.get("/offered", name="offered", response_model=None)
def offered_page(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(viewing),
) -> HTMLResponse:
    return _published_page(request, db, tenant, party)


@router.post("/offered/{code}", name="save_offered", response_model=None)
def save_offered(
    request: Request,
    code: str,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse:
    found = next((item for item in copying.declared() if item.code == code), None)
    if found is None:
        raise HTTPException(status_code=404)
    _hold_choices(db, tenant.id)
    held = copying.offered(db, tenant.id, found)
    if _changed({"chosen": sorted(held)}, form):
        return _published_page(request, db, tenant, party, connections.STALE)
    copying.set_offered(
        db,
        tenant.id,
        found,
        chosen=[n for n in open_fields(found.columns) if form.get(f"f_{n}") == "on"],
        actor_party_id=party.id,
    )
    return _published_page(request, db, tenant, party)


@router.get("/{connection_id}", name="detail", response_model=None)
def detail(
    request: Request,
    connection_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(viewing),
) -> HTMLResponse:
    return _detail(request, db, tenant, party, _found(db, tenant, connection_id))


def _staff_refusal(
    db: Session,
    tenant: Tenant,
    party: Party,
    connection_id: UUID,
    form: Mapping[str, str],
) -> str:
    """A connection staff sign in with is changed only by whoever manages
    users, with their own code."""
    return staff_sign_in.change_refusal(
        db, tenant, party, str(connection_id), form.get("own_code", "")
    )


@router.post("/{connection_id}", name="save", response_model=None)
def save(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    if refused_staff := _staff_refusal(db, tenant, party, installation.id, form):
        errors = {"": refused_staff}
        return _detail(request, db, tenant, party, installation, errors=errors)
    try:
        _save(db, tenant, party, form, installation.id)
    except connections.ConnectionStale as stale:
        return _detail(request, db, tenant, party, installation, errors=stale.errors)
    except connections.ConnectionRefused as refused:
        return _detail(
            request,
            db,
            tenant,
            party,
            installation,
            typed=form,
            errors=refused.errors,
        )
    return _go(request, installation.id)


@router.post("/{connection_id}/test", name="test", response_model=None)
def test_connection(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    from dotmac_durable_timers import TaskError, enqueue_task

    installation = _found(db, tenant, connection_id)
    if outside_paused(db):
        errors = {"": PAUSED_WORDS}
        return _detail(request, db, tenant, party, installation, errors=errors)
    activate = form.get("activate") == "on"
    if activate and (
        refused_staff := _staff_refusal(db, tenant, party, installation.id, form)
    ):
        errors = {"": refused_staff}
        return _detail(request, db, tenant, party, installation, errors=errors)
    connections.lock(db, installation)
    if installation.state not in LIVE_STATES:
        return _detail(
            request,
            db,
            tenant,
            party,
            installation,
            errors={"": f"This connection is {installation.state}"},
        )
    revision = connections.current_revision(db, installation)
    if revision is None:
        raise HTTPException(status_code=404)
    chosen, reason = "", ""
    if activate and installation.state != "enabled":
        # What waits would leave at once, however old: a person says which.
        count = sum(n for _, n in waiting(db, installation)[0])
        chosen = form.get("waiting", "")
        reason = form.get("reason", "").strip()[:200]
        refused = ""
        if count and chosen not in ("send", "drop"):
            refused = f"{count} wait: send them or not"
        elif count and chosen == "drop" and not reason:
            refused = "Say why they are not sent"
        if refused:
            errors = {"": refused}
            return _detail(request, db, tenant, party, installation, errors=errors)
    asked = connections.stamp(db, installation)
    try:
        enqueue_task(
            db,
            tenant_id=tenant.id,
            task=TASK,
            args={
                "connection": str(installation.id),
                "activate": activate,
                "stamp": asked,
                "drop_reason": reason if chosen == "drop" else "",
                "drop_by": str(party.id) if chosen == "drop" else None,
            },
            dedupe_key=(
                f"connection_test:{installation.id}:{int(activate)}:{chosen}"
                f":{asked[:16]}"
            ),
        )
    except TaskError:
        return _detail(
            request,
            db,
            tenant,
            party,
            installation,
            errors={"": "No worker is set up to run the test"},
        )
    if installation.state != "enabled":
        revision.validation_status = "pending"
        revision.validation_errors = None
    return _go(request, installation.id)


@router.post("/{connection_id}/pause", name="pause", response_model=None)
def pause(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    if refused_staff := _staff_refusal(db, tenant, party, installation.id, form):
        errors = {"": refused_staff}
        return _detail(request, db, tenant, party, installation, errors=errors)
    try:
        connections.pause(db, installation, actor_party_id=party.id)
    except connections.ConnectionRefused as refused:
        return _detail(request, db, tenant, party, installation, errors=refused.errors)
    return _go(request, connection_id)


@router.post("/{connection_id}/retire", name="retire", response_model=None)
def retire(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    if refused_staff := _staff_refusal(db, tenant, party, installation.id, form):
        errors = {"": refused_staff}
        return _detail(request, db, tenant, party, installation, errors=errors)
    try:
        if form.get("for_good") != "on":
            raise connections.ConnectionRefused({"retire": "Say that it is for good."})
        connections.retire(db, installation, actor_party_id=party.id)
    except connections.ConnectionRefused as refused:
        return _detail(request, db, tenant, party, installation, errors=refused.errors)
    return _go(request, connection_id)


@router.post("/{connection_id}/take-over", name="take_over", response_model=None)
def take_over_links(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    if refused_staff := _staff_refusal(db, tenant, party, installation.id, form):
        errors = {"": refused_staff}
        return _detail(request, db, tenant, party, installation, errors=errors)
    try:
        if form.get("same_app") != "on":
            raise connections.ConnectionRefused(
                {"links": "Say that it is the same installation of the other app."}
            )
        mapping.take_over(
            db,
            tenant=tenant,
            party=party,
            installation=installation,
            old_id=UUID(form.get("old_id", "")),
            kind=form.get("kind", ""),
        )
    except connections.ConnectionRefused as refused:
        return _detail(request, db, tenant, party, installation, errors=refused.errors)
    except mapping.MappingNotPermitted:
        raise HTTPException(status_code=403) from None
    except (mapping.MappingError, ValueError):
        return _detail(
            request,
            db,
            tenant,
            party,
            installation,
            errors={"links": "Nothing was taken over: see the conflicts."},
        )
    return _go(request, connection_id)


@router.post("/{connection_id}/flows/{code}", name="save_flow", response_model=None)
def save_flow(
    request: Request,
    connection_id: UUID,
    code: str,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    revision = connections.current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    carried = flows.flows_of(
        installation.connector_key,
        config,
        connections.capabilities_of(db, installation),
    )
    if code not in {flow.code for flow in carried}:
        raise HTTPException(status_code=404)  # no module declares it here
    # Posted names carry the flow, so two flows never share a control's id.
    given: dict[str, Any] = {
        name: form.get(f"{code}__{name}", "") for name in flows.FLOW_SETTINGS
    }
    given["enabled"] = form.get(f"{code}__enabled") == "on"
    connections.lock(db, installation)
    if installation.state == "retired":
        raise HTTPException(status_code=404)
    held = flows.flow_settings(db, tenant.id, installation.id, code)
    if form.get(f"{code}__version") != flows.version(held):
        return _detail(
            request,
            db,
            tenant,
            party,
            installation,
            flow_errors={code: {"": connections.STALE}},
        )
    try:
        flows.set_flow_settings(
            db,
            tenant_id=tenant.id,
            connection_id=installation.id,
            flow_code=code,
            given=given,
            actor_party_id=party.id,
        )
        connections.ready_lists(db, installation, registry=connector_registry())
    except flows.FlowSettingRefused as refused:
        return _detail(
            request,
            db,
            tenant,
            party,
            installation,
            flow_errors={code: refused.errors},
            flow_typed={code: given},
        )
    return _go(request, installation.id)


def _flow(db: Session, installation: Any, code: str) -> Any:
    revision = connections.current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    for flow in flows.flows_of(
        installation.connector_key,
        config,
        connections.capabilities_of(db, installation),
    ):
        if flow.code == code:
            return flow
    raise HTTPException(status_code=404)


@router.post(
    "/{connection_id}/flows/{code}/compare", name="compare", response_model=None
)
def compare(
    request: Request,
    connection_id: UUID,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    if outside_paused(db):
        errors = {"": PAUSED_WORDS}
        return _detail(request, db, tenant, party, installation, errors=errors)
    copying.compare(
        db, installation, _flow(db, installation, code), actor_party_id=party.id
    )
    return _go(request, installation.id)


@router.post(
    "/{connection_id}/flows/{code}/again", name="read_again", response_model=None
)
def read_again(
    request: Request,
    connection_id: UUID,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    if outside_paused(db):
        errors = {"": PAUSED_WORDS}
        return _detail(request, db, tenant, party, installation, errors=errors)
    copying.read_again(
        db, installation, _flow(db, installation, code), actor=str(party.id)
    )
    return _go(request, installation.id)


@router.post("/{connection_id}/flows/{code}/confirm", name="confirm_source")
def confirm_source(
    request: Request,
    connection_id: UUID,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
    form: dict[str, str] = Depends(read_form),
) -> RedirectResponse:
    installation = _found(db, tenant, connection_id)
    _flow(db, installation, code)
    revision = connections.current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    source_marks.confirm(
        db,
        tenant.id,
        str(config.get("source_application") or ""),
        connection_id=installation.id,
        actor_party_id=party.id,
        seen=form.get("seen", ""),
    )
    return _go(request, installation.id)


@router.post("/{connection_id}/flows/{code}/compared", name="compare_ready")
def compare_ready(
    request: Request,
    connection_id: UUID,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
    form: dict[str, str] = Depends(read_form),
) -> RedirectResponse:
    installation = _found(db, tenant, connection_id)
    _flow(db, installation, code)
    revision = connections.current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    source_marks.compared(
        db,
        tenant.id,
        str(config.get("source_application") or ""),
        actor_party_id=party.id,
        seen=form.get("seen", ""),
    )
    return _go(request, installation.id)


@router.post("/{connection_id}/flows/{code}/resume", name="resume", response_model=None)
def resume(
    request: Request,
    connection_id: UUID,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> RedirectResponse:
    installation = _found(db, tenant, connection_id)
    revision = connections.current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    lists = connections.lists_of(db, installation)
    for flow in flows.flows_of(
        installation.connector_key,
        config,
        connections.capabilities_of(db, installation),
    ):
        if flow.code == code and flow.resource in lists:
            resume_flow(
                db,
                tenant_id=tenant.id,
                checkpoint_id=lists[flow.resource].id,
                actor=str(party.id),
            )
            return _go(request, installation.id)
    raise HTTPException(status_code=404)


@router.post(
    "/{connection_id}/callbacks/{binding_id}",
    name="callback_address",
    response_model=None,
)
def callback_address(
    request: Request,
    connection_id: UUID,
    binding_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse:
    """The page is drawn here, not after a redirect: the address is shown once."""
    installation = _found(db, tenant, connection_id)
    try:
        key = connections.new_callback_key(
            db,
            installation,
            binding_id,
            registry=connector_registry(),
            actor_party_id=party.id,
        )
    except LookupError:
        raise HTTPException(status_code=404) from None
    except connections.ConnectionRefused as refused:
        return _detail(request, db, tenant, party, installation, errors=refused.errors)
    address = f"{str(request.base_url).rstrip('/')}{CALLBACK_PREFIX}/{key}"
    response = _detail(request, db, tenant, party, installation, address=address)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/{connection_id}/failed/{kind}/{row_id}", name="send_again", response_model=None
)
def send_again(
    request: Request,
    connection_id: UUID,
    kind: str,
    row_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    try:
        failed.send_again(
            db,
            installation,
            kind=kind,
            row_id=row_id,
            actor_party_id=party.id,
            may_arrive_twice=form.get(f"may_arrive_twice_{row_id}") == "on",
        )
    except LookupError:
        raise HTTPException(status_code=404) from None
    except connections.ConnectionRefused as refused:
        return _detail(request, db, tenant, party, installation, errors=refused.errors)
    return _go(request, installation.id)


@router.post("/{connection_id}/held/dont-send", name="dont_send", response_model=None)
def dont_send_held(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    """The ticked sends, each closed or left on its own."""
    installation = _found(db, tenant, connection_id)
    reason = form.get("reason", "").strip()[:200]
    if not reason:
        errors = {"reason": "Say why"}
        return _detail(request, db, tenant, party, installation, errors=errors)
    left = 0
    for name, ticked in form.items():
        if not name.startswith("held_") or ticked != "on":
            continue
        try:
            dont_send(
                db,
                installation,
                UUID(name.removeprefix("held_")),
                reason=reason,
                actor_party_id=party.id,
            )
        except (LookupError, ValueError, NotHeld):  # refused before any write
            left += 1
    if left:
        errors = {"": f"{left} no longer waiting"}
        return _detail(request, db, tenant, party, installation, errors=errors)
    return _go(request, installation.id)


_KIND = re.compile(r"[a-z0-9_.:-]{1,80}")


@router.post("/{connection_id}/sends", name="save_sends", response_model=None)
def save_sends(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    _hold_choices(db, tenant.id)
    if _sends(db, installation) is None:
        raise HTTPException(status_code=404)
    kinds, rest = messages.used_for(db, installation)
    if _changed({"kinds": kinds, "rest": rest}, form):
        errors = {"": connections.STALE}
        return _detail(request, db, tenant, party, installation, errors=errors)
    typed = form.get("kinds", "").replace(",", " ").split()
    if any(_KIND.fullmatch(kind) is None for kind in typed):
        return _detail(
            request,
            db,
            tenant,
            party,
            installation,
            errors={"": "A kind of message is a short lowercase name"},
        )
    messages.set_used_for(
        db,
        installation,
        kinds=typed,
        rest=form.get("rest") == "on",
        actor_party_id=party.id,
    )
    return _go(request, installation.id)


@router.post(
    "/{connection_id}/templates/read", name="read_templates", response_model=None
)
def read_templates(
    request: Request,
    connection_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    if _templates(db, installation) is None:
        raise HTTPException(status_code=404)
    try:
        messages.read_templates(db, installation, actor_party_id=party.id)
    except checks.CheckRefused as refused:
        return _detail(
            request, db, tenant, party, installation, errors={"": str(refused)}
        )
    return _go(request, installation.id)


@router.post("/{connection_id}/templates", name="save_templates", response_model=None)
def save_templates(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    _hold_choices(db, tenant.id)
    offered = _templates(db, installation)
    if offered is None:
        raise HTTPException(status_code=404)
    if _changed({row["kind"]: row["value"] for row in offered["rows"]}, form):
        errors = {"": connections.STALE}
        return _detail(request, db, tenant, party, installation, errors=errors)
    messages.set_templates(
        db,
        installation,
        chosen={
            row["kind"]: form.get(f"template_{row['kind']}", "")
            for row in offered["rows"]
        },
        actor_party_id=party.id,
    )
    return _go(request, installation.id)


@router.post("/{connection_id}/answers", name="save_answers", response_model=None)
def save_answers(
    request: Request,
    connection_id: UUID,
    form: dict[str, str] = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(changing),
) -> HTMLResponse | RedirectResponse:
    installation = _found(db, tenant, connection_id)
    _hold_choices(db, tenant.id)
    held = _answers(db, installation)
    offered = [capability for capability, _ in held]
    if not offered:
        raise HTTPException(status_code=404)
    if _changed(dict(held), form):
        errors = {"": connections.STALE}
        return _detail(request, db, tenant, party, installation, errors=errors)
    checks.set_answers(
        db,
        installation,
        offered=offered,
        chosen=[c for c in offered if form.get(f"answers_{c}") == "on"],
        actor_party_id=party.id,
    )
    return _go(request, installation.id)


@router.get("/work/{kind}/{record_id}", name="open_work", response_model=None)
def open_work(
    request: Request,
    kind: str,
    record_id: UUID,
    party: Party = Depends(require_web_party),
) -> RedirectResponse:
    """The link another application builds to a job named there: on to the
    record's own page, which asks its own rights."""
    what = other_work.findable().get(kind)
    code = "" if what is None else what.model.__kind__.code
    for route in iter_effective_routes(request.app.routes):
        endpoint = getattr(route.original, "endpoint", None)
        if code and getattr(endpoint, RECORD_SLOT_ATTR, None) == code:
            if isinstance(route.name, str):
                page = request.url_for(route.name, record_id=str(record_id)).path
                return RedirectResponse(page, status_code=303)
    raise HTTPException(status_code=404, detail="Not found")

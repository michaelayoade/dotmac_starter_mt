"""The operator's screens: apps, one environment, one order, versions, servers.

The kernel's `platform_admin` facet signs the person in and checks the CSRF
proof. Every query and rule is the module's; what the app supplies (versions,
the second sign-in step, the order public key) comes through `host`. No route ends a
transaction: a refused press rolls back its own savepoint.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import web_surfaces
from dotmac_kernel.audit import write_platform_audit_event
from dotmac_kernel.deps import get_platform_db
from dotmac_kernel.facet_principal import require_facet_principal
from dotmac_kernel.models_platform import PlatformAdmin
from dotmac_kernel.settings_resolver import resolve, upsert_by_key
from dotmac_kernel.templating import render
from dotmac_kernel.web_surfaces import (
    BrowserSecurityPlane,
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebSurfaceContribution,
)
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_deployment_control import enrolment, facts, service, settings
from dotmac_deployment_control.host import Release, deploy_host
from dotmac_deployment_control.ports import (
    SECOND_STEP_ACTIONS,
    DeploymentControlError,
    DesiredDeployment,
)

SURFACE_CODE: Final[str] = "deployments"
TEMPLATE_NAMESPACE: Final[str] = "deployment_control"
_PAGE_SIZE: Final[int] = 50


def _moment(value: datetime | None) -> str:
    """UTC and says so, or nothing.

    Not the kernel's `local_datetime`: that reads per-tenant display settings,
    and this is the platform plane, where servers report from many places. A
    naive value is UTC, which is what the module stores.
    """
    if value is None:
        return ""
    moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%d %b %H:%M:%S UTC")


router = APIRouter(tags=["deployment-control-web"])
Db = Annotated[Session, Depends(get_platform_db)]
Field = Annotated[str, Form()]
BASE = "/platform/deployments"
_DEPLOYS = ("deploy", "try_again", "go_back")
_ACTIVE = ("ordered", "running")
_WORDS = {
    "report": "Read running version",
    "prepare": "Prepare",
    "deploy": "Deploy",
    "try_again": "Try again",
    "go_back": "Go back",
    "restore": "Restore backup",
    "succeeded": "Succeeded",
    "failed_unchanged": "Failed, nothing changed",
    "went_back": "Failed, went back",
    "needs_choice": "Failed, waiting for your choice",
    "proposed": "Not started",
    "ordered": "Ordered",
    "running": "Running",
    "refused": "Refused",
    "cancelled": "Cancelled",
    "expired": "Expired",
    "abandoned": "Abandoned",
}
_TONES = {
    "succeeded": "positive",
    "ordered": "info",
    "running": "info",
    "needs_choice": "warning",
    "failed_unchanged": "warning",
    "went_back": "warning",
    "refused": "negative",
}


class Refused(DeploymentControlError):
    """Something the person asked for that cannot be done as stated."""


def _actor(request: Request) -> str:
    principal = require_facet_principal(request, plane=BrowserSecurityPlane.PLATFORM)
    return f"platform-admin:{principal.subject_id}"


def _render(request: Request, name: str, **context: Any) -> HTMLResponse:
    """The single place `moment` enters a template context."""
    return render(
        request,
        f"{TEMPLATE_NAMESPACE}/{name}.html",
        {
            "words": _WORDS,
            "tones": _TONES,
            "command": uuid4().hex,
            "moment": _moment,
            **context,
        },
        status_code=409 if context.get("error") else 200,
    )


def _act(
    db: Session, work: Callable[[], str], again: Callable[[str], Response]
) -> Response:
    """One press: redirect on success, the same page with the reason if not."""
    try:
        with db.begin_nested():
            to = work()
    except ValueError as refused:
        return again(str(refused))
    except IntegrityError:
        return again("That already exists.")
    return RedirectResponse(f"{BASE}{to}", status_code=303)


def _releases(db: Session, app: str | None = None) -> list[Release]:
    releases = deploy_host().releases
    return [] if releases is None else list(releases.listed(db, app))


def _labels(db: Session) -> dict[str, str]:
    return {row.image: row.version for row in _releases(db)}


def _label(labels: dict[str, str], image: str | None) -> str:
    if image is None:
        return "Not known"
    return labels.get(image) or image.rsplit(":", 1)[-1][:12]


def _state(history: tuple[facts.DeploymentView, ...]) -> str:
    for row in history:
        if row.operation not in (*_DEPLOYS, "restore") or row.order_number is None:
            continue
        if row.status == "needs_choice":
            return "Closed"
        if row.status == "running" and row.closes_app and row.reopened_at is None:
            return "Closing for a deploy"
        return "Open"
    return "Not known"


def _target(db: Session, target_id: UUID) -> facts.TargetView:
    target = service.get_target(db, target_id)
    if target is None:
        raise Refused("That environment does not exist.")
    return target


def _server_of(db: Session, target: facts.TargetView) -> facts.ServerView:
    server = (
        None if target.server_id is None else service.get_server(db, target.server_id)
    )
    if server is None:
        raise Refused("That environment has no server.")
    return server


def _run(db: Session, run_id: UUID) -> facts.DeploymentView:
    run = service.get_deployment(db, run_id)
    if run is None or run.target_id is None:
        raise Refused("That order does not exist.")
    return run


def _waits_for_another(
    run: facts.DeploymentView, target: facts.TargetView, actor: str
) -> bool:
    return (
        target.second_person
        and run.operation in SECOND_STEP_ACTIONS
        and run.requested_by == actor
    )


def _start(
    db: Session,
    run: facts.DeploymentView,
    target: facts.TargetView,
    actor: str,
    command: str,
) -> None:
    done = deploy_host().second_step(
        environments=[target.environment],
        names=[target.target_ref, _server_of(db, target).name],
    )
    service.start_deployment(
        db,
        service.StartDeploymentCommand(
            f"{command}-start",
            run.id,
            run.record_version,
            actor_ref=actor,
            second_step_done=done,
        ),
    )


# ── Apps ────────────────────────────────────────────────────────────────────


def _apps(request: Request, db: Session, error: str = "") -> HTMLResponse:
    labels = _labels(db)
    servers = {row.id: row for row in service.list_servers(db)}
    rows = []
    for target in service.list_targets(db, facts.TargetFilter(page_size=200)).targets:
        if target.status == "decommissioned":
            continue
        history = service.history(db, target.id, limit=20)
        running = service.running_image(db, target.id)
        newest = _releases(db, target.product_code)[:1]
        last = next((r for r in history if r.operation in (*_DEPLOYS, "restore")), None)
        server = servers.get(target.server_id) if target.server_id else None
        rows.append(
            {
                "id": target.id,
                "app": target.product_code,
                "name": target.target_ref,
                "environment": target.environment,
                "server": server.name if server else "",
                "version": _label(labels, running),
                "state": _state(history),
                "last": last,
                "when": _moment(last.ordered_at) if last else "",
                "newer": newest[0].version
                if newest and running and newest[0].image != running
                else "",
            }
        )
    return _render(
        request,
        "targets",
        rows=rows,
        error=error,
        environments=[(e, e) for e in deploy_host().environments],
        servers=[(str(s.id), s.name) for s in servers.values() if s.status == "active"],
    )


@router.get("/deployments", response_class=HTMLResponse, name="targets")
def apps(request: Request, db: Db) -> HTMLResponse:
    return _apps(request, db)


@router.post("/deployments", name="add_environment")
def add_environment(
    request: Request,
    db: Db,
    command: Field,
    app: Field,
    name: Field,
    customer: Field,
    environment: Field,
    server_id: Field,
) -> Response:
    def work() -> str:
        actor = _actor(request)
        server = service.get_server(db, UUID(server_id))
        if server is None:
            raise Refused("That server does not exist.")
        done = deploy_host().second_step(
            environments=[environment], names=[name, server.name]
        )
        target = service.register_target(
            db,
            service.RegisterTargetCommand(
                f"{command}-add",
                name.strip(),
                customer.strip(),
                app.strip(),
                environment,
                actor_ref=actor,
            ),
        )
        target = service.set_desired_state(
            db,
            service.SetDesiredStateCommand(
                f"{command}-values",
                target.id,
                DesiredDeployment(release_ref=app.strip(), spec={}),
                actor_ref=actor,
            ),
        )
        service.assign_server(
            db,
            service.AssignServerCommand(
                f"{command}-assign",
                target.id,
                server.id,
                target.record_version,
                actor_ref=actor,
                second_step_done=done,
            ),
        )
        return f"/{target.id}"

    return _act(db, work, lambda error: _apps(request, db, error))


def _environment(
    request: Request, db: Session, target_id: UUID, error: str = ""
) -> HTMLResponse:
    target = _target(db, target_id)
    labels = _labels(db)
    history = service.history(db, target.id, limit=30)
    running = service.running_image(db, target.id)
    server = (
        None if target.server_id is None else service.get_server(db, target.server_id)
    )
    return _render(
        request,
        "target_detail",
        target=target,
        server=server,
        running=running,
        version=_label(labels, running),
        state=_state(history),
        releases=[
            (row.image, row.version) for row in _releases(db, target.product_code)
        ],
        values="\n".join(f"{k}={v}" for k, v in sorted(target.desired_spec.items())),
        history=[
            (row, _label(labels, row.image), _moment(row.ordered_at)) for row in history
        ],
        error=error,
    )


@router.get(
    "/deployments/{target_id:uuid}", response_class=HTMLResponse, name="target_detail"
)
def environment_page(request: Request, target_id: UUID, db: Db) -> HTMLResponse:
    return _environment(request, db, target_id)


@router.post("/deployments/{target_id}/values", name="values")
def put_values(
    request: Request,
    target_id: UUID,
    db: Db,
    command: Field,
    values: Annotated[str, Form()] = "",
) -> Response:
    def work() -> str:
        spec: dict[str, str] = {}
        for line in values.splitlines():
            if not line.strip():
                continue
            name, mark, value = line.partition("=")
            if not mark:
                raise Refused("Each line is NAME=value.")
            spec[name.strip()] = value.strip()
        target = _target(db, target_id)
        deploy_host().second_step(
            environments=[target.environment], names=[target.target_ref]
        )
        service.set_desired_state(
            db,
            service.SetDesiredStateCommand(
                f"{command}-values",
                target_id,
                DesiredDeployment(release_ref=target.product_code, spec=spec),
                actor_ref=_actor(request),
            ),
        )
        return f"/deployments/{target_id}"

    return _act(db, work, lambda error: _environment(request, db, target_id, error))


def _order_now(
    request: Request,
    db: Session,
    target_id: UUID,
    command: str,
    propose: Callable[[facts.TargetView, str], facts.DeploymentView],
    *,
    start: bool = True,
) -> Response:
    def work() -> str:
        actor = _actor(request)
        target = _target(db, target_id)
        run = propose(target, actor)
        if start and not _waits_for_another(run, target, actor):
            _start(db, run, target, actor, command)
        return f"/runs/{run.id}"

    return _act(db, work, lambda error: _environment(request, db, target_id, error))


@router.post("/deployments/{target_id}/report", name="report")
def report(request: Request, target_id: UUID, db: Db, command: Field) -> Response:
    return _order_now(
        request,
        db,
        target_id,
        command,
        lambda target, actor: service.propose_deployment(
            db,
            service.ProposeDeploymentCommand(
                f"{command}-report", target.id, "report", None, actor_ref=actor
            ),
        ),
    )


@router.post("/deployments/{target_id}/prepare", name="prepare")
def prepare(
    request: Request, target_id: UUID, db: Db, command: Field, image: Field
) -> Response:
    def propose(target: facts.TargetView, actor: str) -> facts.DeploymentView:
        release = next(
            (r for r in _releases(db, target.product_code) if r.image == image),
            None,
        )
        if release is None:
            raise Refused("That version is not listed for this app.")
        return service.propose_deployment(
            db,
            service.ProposeDeploymentCommand(
                f"{command}-prepare",
                target.id,
                "prepare",
                release.image,
                actor_ref=actor,
                source_commit=release.commit,
            ),
        )

    return _order_now(request, db, target_id, command, propose)


@router.post("/deployments/{target_id}/go-back", name="go_back")
def go_back(request: Request, target_id: UUID, db: Db, command: Field) -> Response:
    return _order_now(
        request,
        db,
        target_id,
        command,
        lambda target, actor: service.go_back(
            db, service.GoBackCommand(f"{command}-back", target.id, actor_ref=actor)
        ),
        start=False,
    )


@router.post("/deployments/{target_id}/rules", name="rules")
def put_rules(
    request: Request,
    target_id: UUID,
    db: Db,
    command: Field,
    second_person: Field,
    confirm_minutes: Field,
) -> Response:
    def work() -> str:
        if not confirm_minutes.strip().isdigit():
            raise Refused("Minutes are a whole number.")
        target = _target(db, target_id)
        done = deploy_host().second_step(
            environments=[target.environment], names=[target.target_ref]
        )
        service.set_environment_rules(
            db,
            service.SetEnvironmentRulesCommand(
                f"{command}-rules",
                target.id,
                second_person == "yes",
                int(confirm_minutes.strip()),
                target.record_version,
                actor_ref=_actor(request),
                second_step_done=done,
            ),
        )
        return f"/{target.id}"

    return _act(db, work, lambda error: _environment(request, db, target_id, error))


# ── One order ───────────────────────────────────────────────────────────────


def _waiting(run: facts.DeploymentView, server: facts.ServerView | None) -> str:
    name = server.name if server else "the server"
    if run.status == "proposed":
        return "Waiting for you to start it"
    if run.status == "ordered" and run.signed_at is None:
        return "Waiting to be signed"
    if run.status == "ordered":
        last = _moment(server.last_contact_at) if server else ""
        return f"Waiting for {name} to take it (last contact {last or 'never'})"
    if run.status == "running":
        step = next((s.name for s in reversed(run.steps) if s.state == "started"), "")
        return f"Waiting for {name}: {step.replace('_', ' ') or 'starting'}"
    if run.status == "needs_choice":
        return "Waiting for your choice"
    return ""


def _changes(
    db: Session,
    run: facts.DeploymentView,
    target: facts.TargetView,
    history: tuple[facts.DeploymentView, ...],
    was: str,
    new: str,
) -> list[str]:
    """What approving this order does, in words."""
    place = f"{target.product_code} on {target.target_ref}"
    if run.operation in ("deploy", "try_again"):
        said = [f"{place} changes from version {was} to {new}."]
        prepared = next(
            (
                r
                for r in history
                if r.operation == "prepare"
                and r.status == "succeeded"
                and r.image == run.image
            ),
            None,
        )
        closes = run.closes_app if prepared is None else prepared.closes_app
        if closes:
            said.append("The app is closed to its users while this runs.")
        elif closes is False:
            said.append("The app stays open.")
        if target.desired_spec:
            said.append(f"Settings sent: {', '.join(sorted(target.desired_spec))}.")
        if target.confirm_minutes:
            said.append(
                f"It goes back by itself unless confirmed within "
                f"{target.confirm_minutes} minutes."
            )
        return said
    if run.operation == "go_back":
        return [
            f"{place} runs version {new} again instead of {was}.",
            "The database stays as it is.",
        ]
    if run.operation == "restore":
        source = next((r for r in history if r.id == run.source_deployment_id), None)
        since = _moment(source.backup_at) if source else ""
        return [
            f"The database of {place} is put back as it was {since}.",
            "Everything entered since then is lost.",
            f"The app then runs version {new}.",
        ]
    return []


def _person(db: Session, ref: str | None) -> str:
    found = (ref or "").removeprefix("platform-admin:")
    try:
        admin = db.get(PlatformAdmin, UUID(found))
    except ValueError:
        return ref or ""
    return admin.email if admin else ref or ""


def _order_page(
    request: Request, db: Session, run_id: UUID, error: str = ""
) -> HTMLResponse:
    run = _run(db, run_id)
    if run.target_id is None:
        raise Refused("That order has no environment.")
    target = _target(db, run.target_id)
    server = service.get_server(db, run.server_id)
    labels = _labels(db)
    history = service.history(db, target.id, limit=30)
    newest = next((r for r in history if r.operation != "report"), None)
    return _render(
        request,
        "run",
        run=run,
        target=target,
        waiting=_waiting(run, server),
        active=run.status in _ACTIVE,
        newest=newest is not None and newest.id == run.id,
        was=_label(labels, run.expected_running_image),
        new=_label(labels, run.image) if run.image else "",
        now=_label(labels, run.running_image),
        backup=_moment(run.backup_at),
        changes=_changes(
            db,
            run,
            target,
            history,
            _label(labels, run.expected_running_image),
            _label(labels, run.image) if run.image else "",
        )
        if run.status == "proposed"
        else [],
        asked_by=_person(db, run.requested_by),
        approved_by=_person(db, run.ordered_by),
        error=error,
    )


@router.get("/deployments/runs/{run_id}", response_class=HTMLResponse, name="run")
def run_page(request: Request, run_id: UUID, db: Db) -> HTMLResponse:
    return _order_page(request, db, run_id)


def _from_run(
    request: Request,
    db: Session,
    run_id: UUID,
    command: str,
    propose: Callable[
        [facts.DeploymentView, facts.TargetView, str], facts.DeploymentView
    ],
    *,
    start: bool = False,
) -> Response:
    """A proposal shows what it changes and waits there for its approval."""

    def work() -> str:
        actor = _actor(request)
        run = _run(db, run_id)
        if run.target_id is None:
            raise Refused("That order has no environment.")
        target = _target(db, run.target_id)
        made = propose(run, target, actor)
        # The press on the order's own page is the approval.
        if made.id == run.id or (start and not _waits_for_another(made, target, actor)):
            _start(db, made, target, actor, command)
        return f"/runs/{made.id}"

    return _act(db, work, lambda error: _order_page(request, db, run_id, error))


@router.post("/deployments/runs/{run_id}/start", name="start")
def start(request: Request, run_id: UUID, db: Db, command: Field) -> Response:
    return _from_run(request, db, run_id, command, lambda run, target, actor: run)


@router.post("/deployments/runs/{run_id}/deploy", name="deploy")
def deploy(request: Request, run_id: UUID, db: Db, command: Field) -> Response:
    def propose(
        run: facts.DeploymentView, target: facts.TargetView, actor: str
    ) -> facts.DeploymentView:
        if run.operation != "prepare" or run.status != "succeeded":
            raise Refused("Only a successful prepare can be deployed.")
        return service.propose_deployment(
            db,
            service.ProposeDeploymentCommand(
                f"{command}-deploy",
                target.id,
                "deploy",
                run.image,
                actor_ref=actor,
                source_commit=run.source_commit,
            ),
        )

    return _from_run(request, db, run_id, command, propose)


@router.post("/deployments/runs/{run_id}/confirm", name="confirm")
def confirm(request: Request, run_id: UUID, db: Db, command: Field) -> Response:
    return _from_run(
        request,
        db,
        run_id,
        command,
        lambda run, target, actor: service.confirm_deployment(
            db,
            service.ConfirmDeploymentCommand(
                f"{command}-confirm", target.id, actor_ref=actor
            ),
        ),
        start=True,
    )


@router.post("/deployments/runs/{run_id}/withdraw", name="withdraw")
def withdraw(request: Request, run_id: UUID, db: Db, command: Field) -> Response:
    def work() -> str:
        run = _run(db, run_id)
        service.withdraw_deployment(
            db,
            service.DeploymentCommand(
                f"{command}-withdraw",
                run.id,
                run.record_version,
                actor_ref=_actor(request),
            ),
        )
        return f"/runs/{run.id}"

    return _act(db, work, lambda error: _order_page(request, db, run_id, error))


@router.post("/deployments/runs/{run_id}/try-again", name="try_again")
def try_again(request: Request, run_id: UUID, db: Db, command: Field) -> Response:
    return _from_run(
        request,
        db,
        run_id,
        command,
        lambda run, target, actor: service.try_again(
            db, service.TryAgainCommand(f"{command}-again", target.id, actor_ref=actor)
        ),
    )


@router.post("/deployments/runs/{run_id}/restore", name="restore")
def restore(
    request: Request,
    run_id: UUID,
    db: Db,
    command: Field,
    confirm_environment: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
) -> Response:
    return _from_run(
        request,
        db,
        run_id,
        command,
        lambda run, target, actor: service.restore(
            db,
            service.RestoreCommand(
                f"{command}-restore",
                run.id,
                confirm_environment,
                actor_ref=actor,
                reason=reason,
            ),
        ),
    )


@router.post("/deployments/runs/{run_id}/abandon", name="abandon")
def abandon(
    request: Request,
    run_id: UUID,
    db: Db,
    command: Field,
    reason: Annotated[str, Form()] = "",
) -> Response:
    """Stop waiting for a server that will not report the end."""

    def work() -> str:
        run = _run(db, run_id)
        target = _target(db, run.target_id) if run.target_id else None
        done = deploy_host().second_step(
            environments=[target.environment] if target else [],
            names=[target.target_ref] if target else [],
        )
        service.abandon_deployment(
            db,
            service.AbandonCommand(
                f"{command}-abandon",
                run.id,
                run.record_version,
                reason,
                actor_ref=_actor(request),
                second_step_done=done,
            ),
        )
        return f"/runs/{run.id}"

    return _act(db, work, lambda error: _order_page(request, db, run_id, error))


@router.post("/deployments/{target_id}/remove", name="remove_environment")
def remove_environment(
    request: Request,
    target_id: UUID,
    db: Db,
    command: Field,
    name: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
) -> Response:
    """Stop managing an installation. Nothing on its server is touched."""

    def work() -> str:
        target = _target(db, target_id)
        if not reason.strip():
            raise Refused("Say why it is removed.")
        if name.strip() != target.target_ref:
            raise Refused("Type the installation's name to remove it.")
        deploy_host().second_step(
            environments=[target.environment], names=[target.target_ref]
        )
        service.decommission_target(
            db,
            service.TargetTransitionCommand(
                f"{command}-remove",
                target.id,
                expected_version=target.record_version,
                reason=reason.strip(),
                actor_ref=_actor(request),
            ),
        )
        return ""

    return _act(db, work, lambda error: _environment(request, db, target_id, error))


# ── Backups ─────────────────────────────────────────────────────────────────


@router.get("/deployments/backups", response_class=HTMLResponse, name="backups")
def backups(request: Request, db: Db) -> HTMLResponse:
    """The servers' nightly check, and the backups and restores of orders."""
    rows = []
    for target in service.list_targets(db, facts.TargetFilter(page_size=200)).targets:
        if target.status == "decommissioned":
            continue
        history = service.history(db, target.id, limit=200)
        taken = next((r for r in history if r.backup_at), None)
        restored = next(
            (r for r in history if r.operation == "restore" and r.ordered_at), None
        )
        server = (
            None
            if target.server_id is None
            else service.get_server(db, target.server_id)
        )
        night = (server.backup_state or {}).get(target.target_ref) if server else None
        rows.append(
            {
                "id": target.id,
                "name": f"{target.product_code} / {target.target_ref}",
                "nightly": _moment(datetime.fromtimestamp(night["checked_at"], UTC))
                if night
                else "",
                "problems": "; ".join(
                    f"{name}: {', '.join(codes)}"
                    for name, codes in sorted(night["datasets"].items())
                    if codes
                )
                if night
                else "",
                "backup": _moment(taken.backup_at) if taken else "",
                "restore": restored,
                "restored": _moment(restored.finished_at) if restored else "",
            }
        )
    return _render(request, "backups", rows=rows, error="")


# ── Setup ───────────────────────────────────────────────────────────────────


def _setup(request: Request, db: Session, error: str = "") -> HTMLResponse:
    def read(spec: Any) -> Any:
        return resolve(db, spec, tenant_id=None)

    public = read(settings.ORDER_PUBLIC_KEY)
    return _render(
        request,
        "setup",
        error=error,
        environments=read(settings.ENVIRONMENTS),
        agent_address=read(settings.AGENT_ADDRESS),
        silent=read(settings.SILENT_MINUTES),
        disk=read(settings.DISK_WARN_GB),
        backup_hours=read(settings.BACKUP_HOURS),
        door_set=bool(read(settings.AGENT_DOOR_HASH)),
        fingerprint=enrolment.fingerprint(base64.b64decode(public)) if public else "",
    )


def _saved(db: Session, request: Request, values: list[tuple[Any, object]]) -> None:
    for spec, value in values:
        upsert_by_key(db, settings.DOMAIN, spec.key, value, tenant_id=None)
    write_platform_audit_event(
        db,
        actor_admin_id=None,
        action="deployment.setup.changed",
        entity_type="deployment_setup",
        entity_id="control-plane",
        details={"by": _actor(request), "changed": [s.key for s, _ in values]},
    )


@router.get("/deployments/setup", response_class=HTMLResponse, name="setup")
def setup(request: Request, db: Db) -> HTMLResponse:
    return _setup(request, db)


@router.post("/deployments/setup", name="save_setup")
def save_setup(
    request: Request,
    db: Db,
    environments: Field,
    silent: Field,
    disk: Field,
    backup_hours: Field,
    agent_address: Annotated[str, Form()] = "",
    door_secret: Annotated[str, Form()] = "",
) -> Response:
    def work() -> str:
        if not all(v.strip().isdigit() for v in (silent, disk, backup_hours)):
            raise Refused("Minutes, GB and hours are whole numbers.")
        deploy_host().second_step()
        values: list[tuple[Any, object]] = [
            (settings.ENVIRONMENTS, environments.strip()),
            (settings.AGENT_ADDRESS, agent_address.strip()),
            (settings.SILENT_MINUTES, int(silent)),
            (settings.DISK_WARN_GB, int(disk)),
            (settings.BACKUP_HOURS, int(backup_hours)),
        ]
        # Empty leaves the stored one; only its hash is kept.
        if door_secret:
            if len(door_secret) < 32:
                raise Refused("The front door secret has at least 32 characters.")
            values.append(
                (settings.AGENT_DOOR_HASH, sha256(door_secret.encode()).hexdigest())
            )
        _saved(db, request, values)
        return "/setup"

    return _act(db, work, lambda error: _setup(request, db, error))


# ── Versions ────────────────────────────────────────────────────────────────


def _versions(request: Request, db: Session, error: str = "") -> HTMLResponse:
    return _render(request, "versions", rows=_releases(db), error=error)


@router.get("/deployments/versions", response_class=HTMLResponse, name="versions")
def versions(request: Request, db: Db) -> HTMLResponse:
    return _versions(request, db)


@router.post("/deployments/versions", name="add_version")
def add_version(
    request: Request, db: Db, app: Field, version: Field, image: Field, commit: Field
) -> Response:
    def work() -> str:
        releases = deploy_host().releases
        if releases is None:
            raise Refused("This control plane keeps no versions.")
        if not re.fullmatch(r"[0-9a-f]{40}", commit.strip()):
            raise Refused("The commit is 40 characters, 0-9 and a-f.")
        releases.add(db, app.strip(), version.strip(), image.strip(), commit.strip())
        return "/versions"

    return _act(db, work, lambda error: _versions(request, db, error))


# ── Servers ─────────────────────────────────────────────────────────────────


def _servers(
    request: Request, db: Session, error: str = "", added: dict[str, str] | None = None
) -> HTMLResponse:
    rows = []
    for server in service.list_servers(db):
        if server.status == "removed":
            continue
        presented = None
        if server.status == "pending":
            key = enrolment.presented_key(db, server.id)
            if key is not None:
                presented = enrolment.fingerprint(base64.b64decode(key))
        rows.append(
            {
                "server": server,
                "presented": presented,
                "disk": ""
                if server.free_disk_bytes is None
                else f"{server.free_disk_bytes / 1024**3:.0f} GB free",
            }
        )
    return _render(request, "servers", rows=rows, error=error, added=added)


@router.get("/deployments/servers", response_class=HTMLResponse, name="servers")
def servers(request: Request, db: Db) -> HTMLResponse:
    return _servers(request, db)


@router.post("/deployments/servers", name="add_server")
def add_server(request: Request, db: Db, command: Field, name: Field) -> Response:
    """Answers the page itself: the code is shown once and kept only as a hash."""
    try:
        public = deploy_host().order_public
        if public is None:
            raise Refused("This control plane has no order key.")
        with db.begin_nested():
            server = service.register_server(
                db,
                service.RegisterServerCommand(
                    f"{command}-server",
                    name.strip(),
                    actor_ref=_actor(request),
                    second_step_done=deploy_host().second_step(names=[name]),
                ),
            )
            code = enrolment.issue_code(db, server.id)
    except ValueError as refused:
        return _servers(request, db, str(refused))
    except IntegrityError:
        return _servers(request, db, "That already exists.")
    added = {
        "name": server.name,
        "code": code,
        "key": enrolment.fingerprint(public),
        "address": deploy_host().agent_address,
    }
    response = _servers(request, db, added=added)
    response.headers["Cache-Control"] = "no-store"
    return response


def _server_names(db: Session, server: facts.ServerView) -> tuple[list[str], list[str]]:
    held = [
        target
        for target in service.list_targets(
            db, facts.TargetFilter(page_size=200)
        ).targets
        if target.server_id == server.id
    ]
    return (
        [target.environment for target in held],
        [server.name, *(target.target_ref for target in held)],
    )


def _server(db: Session, server_id: UUID) -> facts.ServerView:
    server = service.get_server(db, server_id)
    if server is None:
        raise Refused("That server does not exist.")
    return server


@router.post("/deployments/servers/{server_id}/confirm", name="confirm_server")
def confirm_server(
    request: Request, server_id: UUID, db: Db, command: Field, printed: Field
) -> Response:
    def work() -> str:
        server = _server(db, server_id)
        key = enrolment.compared_key(db, server_id, printed)
        environments, names = _server_names(db, server)
        done = deploy_host().second_step(environments=environments, names=names)
        service.confirm_server(
            db,
            service.ConfirmServerCommand(
                f"{command}-confirm",
                server_id,
                key,
                server.record_version,
                actor_ref=_actor(request),
                second_step_done=done,
            ),
        )
        return "/servers"

    return _act(db, work, lambda error: _servers(request, db, error))


@router.post("/deployments/servers/{server_id}/remove", name="remove_server")
def remove_server(
    request: Request,
    server_id: UUID,
    db: Db,
    command: Field,
    name: Field,
    reason: Annotated[str, Form()] = "",
) -> Response:
    def work() -> str:
        server = _server(db, server_id)
        if not reason.strip():
            raise Refused("Say why it is removed.")
        if name.strip() != server.name:
            raise Refused("Type the server's name to remove it.")
        environments, names = _server_names(db, server)
        done = deploy_host().second_step(environments=environments, names=names)
        service.remove_server(
            db,
            service.RemoveServerCommand(
                f"{command}-remove",
                server_id,
                server.record_version,
                reason.strip(),
                actor_ref=_actor(request),
                second_step_done=done,
            ),
        )
        return "/servers"

    return _act(db, work, lambda error: _servers(request, db, error))


# ── The composed contribution ───────────────────────────────────────────────

#: Where the packaged templates live, resolved by PACKAGE PATH. An installed
#: wheel lives outside any assembly's working directory, so a relative lookup
#: would find nothing; `pyproject.toml` ships this directory as package data and
#: `scripts/artifact_canaries.py` proves it against the built artifact rather
#: than against this tree.
_TEMPLATE_ROOT = TemplatePackage(
    namespace=TEMPLATE_NAMESPACE,
    root=Path(__file__).resolve().parent / "templates",
)


def _page_declarations() -> dict[str, Any]:
    """Name each GET page with the kernel's own `WebPage` where the kernel has
    it. No published kernel does yet, so the floor is not raised for it."""
    page = getattr(web_surfaces, "WebPage", None)
    if page is None:
        return {}
    return {
        "pages": tuple(
            page(route, LocalizedText(f"deployment_control.page.{route}", title))
            for route, title in (
                ("targets", "Apps"),
                ("target_detail", "Environment"),
                ("run", "Order"),
                ("versions", "Versions"),
                ("servers", "Servers"),
                ("backups", "Backups"),
                ("setup", "Setup"),
            )
        )
    }


_PAGES = _page_declarations()


def _nav(code: str, label: str, route: str, order: int) -> WebNavItem:
    return WebNavItem(
        code=f"deployment_control.{code}",
        region="primary",
        # A kernel with `WebPage` takes the name from the page and refuses a
        # second one here.
        label=None
        if _PAGES
        else LocalizedText(f"deployment_control.nav.{code}", label),
        route_name=route,
        order=order,
    )


DEPLOYMENT_CONTROL_SURFACE = WebSurfaceContribution(
    **_PAGES,
    code=SURFACE_CODE,
    # The kernel's existing platform facet. It owns `/platform`, the shell
    # template, the session policy and the authentication; this module supplies
    # routes and navigation and authors none of those things. Every path above
    # is facet-relative for that reason — a route that spelled the prefix would
    # be a second opinion about where these pages live.
    facet="platform_admin",
    routers=(router,),
    navigation=(
        _nav("fleet", "Apps", "targets", 40),
        _nav("versions", "Versions", "versions", 41),
        _nav("servers", "Servers", "servers", 42),
        _nav("backups", "Backups", "backups", 43),
        _nav("setup", "Setup", "setup", 44),
    ),
    templates=_TEMPLATE_ROOT,
    # UI contract 1, which is the contract `dotmac-ui` publishes today and the
    # one the kernel's own platform surface declares. It is a different axis
    # from the module contract version above: this says what the SCREENS may
    # assume about tokens and classes, and declaring a contract nobody has
    # published would refuse composition rather than gain anything.
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = [
    "DEPLOYMENT_CONTROL_SURFACE",
    "SURFACE_CODE",
    "TEMPLATE_NAMESPACE",
    "router",
]

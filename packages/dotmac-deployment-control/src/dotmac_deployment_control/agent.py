"""The four routes the deploy agent asks, behind the app's TLS front door.

No sign-in: a server proves itself with its key, checked by the app's verifier.
The front door adds a secret header, so a request that did not come through it
is answered as if nothing were here.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from dotmac_kernel.deps import get_platform_db
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from dotmac_deployment_control import enrolment, service
from dotmac_deployment_control.host import deploy_host
from dotmac_deployment_control.ports import DeploymentControlError

ORDER_DOMAIN = b"dotmac.deployment-order/v1\n"
REQUEST_DOMAIN = b"dotmac.agent-request/v1\n"
DOOR_HEADER = "x-dotmac-agent-door"
_BODY_LIMIT = 64 * 1024
_CLOCK_SECONDS = 300

router = APIRouter(prefix="/agent/v1", include_in_schema=False)
PlatformSession = Annotated[Session, Depends(get_platform_db)]
Reply = tuple[int, dict[str, Any]]


def _through_door(headers: Mapping[str, str]) -> bool:
    host = deploy_host()
    said = headers.get(DOOR_HEADER, "")
    if host.agent_door_hash:
        # Only the hash is stored: the plain value is the front door's.
        found = hashlib.sha256(said.encode()).hexdigest()
        return hmac.compare_digest(host.agent_door_hash, found)
    secret = host.agent_door_secret
    return bool(secret) and hmac.compare_digest(secret.encode(), said.encode())


def _moment(value: object) -> datetime:
    moment = datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        raise ValueError("a time has a zone")
    return moment


def _enrol(db: Session, data: dict[str, Any]) -> Reply:
    public = deploy_host().order_public
    if public is None:
        return 503, {}
    server_id = enrolment.present_key(db, str(data["code"]), str(data["public_key"]))
    return 200, {
        "server_id": str(server_id),
        "order_keys": [base64.b64encode(public).decode()],
    }


def _proven(
    db: Session, path: str, headers: Mapping[str, str], body: bytes
) -> UUID | None:
    proves = deploy_host().proves
    try:
        server_id = UUID(headers["x-dotmac-server"])
        at = int(headers["x-dotmac-time"])
        view = service.get_server(db, server_id)
        public = None if view is None else view.public_key
        public = public or enrolment.presented_key(db, server_id)
        message = (
            REQUEST_DOMAIN
            + "\n".join(
                ("POST", path, str(at), hashlib.sha256(body).hexdigest())
            ).encode()
        )
        if (
            proves is None
            or public is None
            or not proves(public, message, headers["x-dotmac-signature"])
        ):
            return None
    except (KeyError, ValueError):
        return None
    return server_id if abs(time.time() - at) < _CLOCK_SECONDS else None


def _told(db: Session, what: str, server_id: UUID, data: dict[str, Any]) -> Reply:
    view = service.get_server(db, server_id)
    if view is None or view.status != "active" or deploy_host().order_public is None:
        return 503, {}  # not confirmed yet: the agent tries again
    if what == "poll":
        service.record_server_contact(
            db,
            service.ContactReport(
                server_id=server_id,
                agent_version=data["agent_version"],
                free_disk=data["free_disk"],
                free_memory=data["free_memory"],
                running=data["running"],
                backups=data.get("backups"),
            ),
        )
        return 200, {"orders": list(service.signed_envelopes(db, server_id))}
    if what == "step":
        data["time"] = _moment(data["time"])
        service.report_step(db, service.StepReport(server_id=server_id, **data))
    else:
        for name in (
            "backup_time",
            "reopened_at",
            "restore_loses_work_since",
            "confirm_by",
        ):
            if data.get(name):
                data[name] = _moment(data[name])
        service.finish_deployment(db, service.FinishReport(server_id=server_id, **data))
    return 200, {}


def _answer(
    db: Session, what: str, path: str, headers: Mapping[str, str], body: bytes
) -> Reply:
    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            return 400, {}
        # A refusal leaves nothing behind.
        with db.begin_nested():
            if what == "enrol":
                return _enrol(db, data)
            server_id = _proven(db, path, headers, body)
            if server_id is None:
                return 401, {}
            data.pop("server_id", None)
            return _told(db, what, server_id, data)
    except DeploymentControlError:
        return 409, {}
    except (KeyError, TypeError, ValueError):
        return 400, {}


async def _body(request: Request) -> bytes | int:
    """The request body, or the status to answer with. Read here so that the
    routes are plain functions and their database work leaves the event loop."""
    if not _through_door(request.headers):
        return 404
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > _BODY_LIMIT:
            return 413
    return body


Body = Annotated[bytes | int, Depends(_body)]


def _handle(what: str, request: Request, db: Session, body: bytes | int) -> Response:
    if isinstance(body, int):
        return Response(status_code=body)
    status, reply = _answer(db, what, request.url.path, request.headers, body)
    return JSONResponse(reply, status_code=status)


@router.post("/enrol")
def enrol(request: Request, db: PlatformSession, body: Body) -> Response:
    return _handle("enrol", request, db, body)


@router.post("/poll")
def poll(request: Request, db: PlatformSession, body: Body) -> Response:
    return _handle("poll", request, db, body)


@router.post("/reports/step")
def step(request: Request, db: PlatformSession, body: Body) -> Response:
    return _handle("step", request, db, body)


@router.post("/reports/finish")
def finish(request: Request, db: PlatformSession, body: Body) -> Response:
    return _handle("finish", request, db, body)


__all__ = ["DOOR_HEADER", "ORDER_DOMAIN", "REQUEST_DOMAIN", "router"]

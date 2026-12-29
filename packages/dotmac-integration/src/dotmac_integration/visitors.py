"""The door for people who visit a website, not yet signed in to anything.

A widget on the organisation's own website asks here and is answered at once,
which a provider's callback is not. The door knows nothing of what is said: a
module contributes a :class:`VisitorDoorSpec` to :data:`VISITOR_POINT` and the
connection names a connector that declares its capability.

It is answered only while all of these hold, and otherwise exactly as a page
that does not exist: website visitors are switched on; the connection and its
capability are on; its list of websites is not empty; and the browser says it
asks from a website on that list (the widget's script itself is fetched by a
tag that sends no website, so it has the other conditions only).

A call refused for being too large, too often or uncountable is answered here,
after the same conditions, so that a shut door says nothing and a listed website
can tell its visitor in words.

What counts what, per client address:

* every widget, read and send: the kernel, by the door's own declaration
  (``visitor_pages``), in the counter all processes share, before the route runs.
  A module cannot leave it out;
* every browser's question (preflight), which is no declared page: here, in the
  process, before anything is read;
* calls already over the first limit: here too, so that beyond the same number
  they are dropped without asking the database about the connection.

What is refused at a door that is open, and a website that is not listed, is
counted in "What went wrong outside": the connection and the reason, never an
address, key or text.

Nothing here reads a cookie or a staff session, and nothing is kept in the
address but the connection's id: a visitor's key travels in a header.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import urlsplit
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.contributions import Ask, ExtensionPoint, active_contributions
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    MemoryStore,
    public_page_over_limit,
    trusted_client_address,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.open_pages import checks_visitor_key, refused
from dotmac_kernel.portal_switch import portal_open
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from dotmac_integration import connections, outside
from dotmac_integration.planes import bindings

logger = logging.getLogger(__name__)

PREFIX: Final = "/api/integrations/visitors"
KEY_HEADER: Final = "x-chat-key"
#: The name of the connection setting that lists the websites.
WEBSITES: Final = "websites"
#: The kind of outsider whose switch opens this door.
AUDIENCE: Final = "visitor"
#: The most a question or a message takes; a file has its own.
MAX_TEXT_BODY: Final = 64 * 1024
#: The most any door takes, whatever it declares.
MAX_FILE_BODY: Final = 20 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class VisitorCall:
    """One request from a website, after the door has let it in."""

    tenant_id: UUID
    connection_id: UUID
    action: str
    method: str
    #: The visitor's own key, or empty.
    key: str = field(repr=False)
    body: bytes = field(repr=False)
    #: The listed website the call came from.
    origin: str = ""
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    #: ``count(name, tries, seconds)``: counts this use and says whether it is
    #: over. ``{address}`` in the name is counted per client address. It raises
    #: when it cannot count, and the door then answers that nothing is taken.
    count: Callable[[str, int, int], bool] = lambda name, tries, seconds: True


@dataclass(frozen=True, slots=True)
class VisitorAnswer:
    status: int = 200
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class VisitorDoorSpec:
    """What a module answers visitors with, for one capability."""

    code: str
    capability_id: str
    serve: Callable[[Session, VisitorCall], VisitorAnswer]
    #: The widget's script.
    script: Callable[[], str]
    #: The largest body of the ``file`` action.
    max_file_bytes: int = 5 * 1024 * 1024


class VisitorRefused(Exception):
    """Refused, and everything the call had written is undone."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


VISITOR_POINT: Final = "integration.visitor_doors"
VISITOR_EXTENSION_POINT: Final = ExtensionPoint(
    VISITOR_POINT,
    VisitorDoorSpec,
    key="code",
    asks=(
        Ask("script", when="page"),
        Ask(
            "serve",
            when="save",
            writes=True,
            refusals=(VisitorRefused, AccountAttemptUnavailable),
        ),
    ),
)


def origin_of(value: str) -> str:
    """``https://host[:port]`` as a browser names it; anything else is none."""
    parts = urlsplit(value.strip())
    if parts.scheme != "https" or not parts.netloc:
        return ""
    return f"{parts.scheme}://{parts.netloc}".lower()


def websites_of(config: Mapping[str, Any]) -> frozenset[str]:
    listed = config.get(WEBSITES)
    if not isinstance(listed, list):
        return frozenset()
    return frozenset(filter(None, (origin_of(str(item)) for item in listed)))


def _doors() -> Mapping[str, VisitorDoorSpec]:
    return {
        entry.capability_id: entry
        for entry in active_contributions(VISITOR_POINT)
        if isinstance(entry, VisitorDoorSpec)
    }


def find_door(
    db: Session, tenant_id: UUID, connection_id: UUID
) -> tuple[VisitorDoorSpec, frozenset[str]] | None:
    """The door of a connection and the websites it serves; none if shut."""
    if not portal_open(db, tenant_id, AUDIENCE):
        return None
    installation = connections.get(db, tenant_id, connection_id)
    if installation is None or installation.state != "enabled":
        return None
    revision = connections.current_revision(db, installation)
    websites = websites_of(revision.config_json or {}) if revision else frozenset()
    if not websites:
        return None
    held = bindings(tenant_id)
    doors = _doors()
    on = db.execute(
        sa.select(held.capability_id).where(
            held.tenant_id == tenant_id,
            held.installation_id == installation.id,
            held.state == "enabled",
        )
    ).scalars()
    for capability_id in on:
        if capability_id in doors:
            return doors[capability_id], websites
    return None


def any_open(db: Session, tenant_id: UUID, capability_id: str) -> bool:
    """Whether a visitor of any website can be answered for this capability."""
    if not portal_open(db, tenant_id, AUDIENCE):
        return False
    held = bindings(tenant_id)
    ids = db.execute(
        sa.select(held.installation_id).where(
            held.tenant_id == tenant_id,
            held.capability_id == capability_id,
            held.state == "enabled",
        )
    ).scalars()
    return any(find_door(db, tenant_id, one) is not None for one in ids)


#: What the process itself counts from one address each minute, before anything
#: is read: the preflights, and separately the calls already over their limit.
FLOOR_PER_MINUTE: Final = 600
_floor: Final = MemoryStore()


def _floor_room(request: Request, what: str) -> None:
    count, _ = _floor.hit(
        f"{what}:{trusted_client_address(request)}",
        time.monotonic(),
        window_seconds=60,
        limit=FLOOR_PER_MINUTE,
    )
    if count > FLOOR_PER_MINUTE:
        raise _nothing_there()


def _preflight_room(request: Request) -> None:
    _floor_room(request, "preflight")


#: The refusals counted as something that went wrong outside.
_NOTED: Final = {429: "too_many", 503: "later"}


def _note(
    db: Session, tenant_id: UUID, connection_id: str, capability_id: str, code: str
) -> None:
    """Count it for the connection, kept though the call itself is refused.
    Counting never decides an answer: a failure here is only logged."""
    try:
        held = bindings(tenant_id)
        with db.begin_nested():
            binding = db.execute(
                sa.select(held.id).where(
                    held.tenant_id == tenant_id,
                    held.installation_id == UUID(connection_id),
                    held.capability_id == capability_id,
                )
            ).scalar()
            if binding is not None:
                outside.note(
                    db,
                    tenant_id=tenant_id,
                    binding_id=binding,
                    kind="call",
                    code=code,
                )
        db.commit()
    except Exception:
        logger.warning("a refused visitor call was not counted", exc_info=True)


def _nothing_there() -> HTTPException:
    return HTTPException(status_code=404, detail="Not Found")


def _headers(origin: str) -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": origin,
        "Vary": "Origin",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }


def _door_at(
    db: Session, tenant: Tenant, connection_id: str
) -> tuple[VisitorDoorSpec, frozenset[str]] | None:
    # read here: a malformed id must look like any other missing page
    try:
        number = UUID(connection_id)
    except ValueError:
        return None
    return find_door(db, tenant.id, number)


def _let_in(
    request: Request, db: Session, tenant: Tenant, connection_id: str
) -> tuple[VisitorDoorSpec, str]:
    status = refused(request)
    if status:
        _floor_room(request, "over")
    found = _door_at(db, tenant, connection_id)
    said = request.headers.get("origin", "")
    origin = origin_of(said)
    if found is None:
        raise _nothing_there()
    if not origin or origin not in found[1]:
        if said and not status:
            code = "website_not_listed"
            _note(db, tenant.id, connection_id, found[0].capability_id, code)
        raise _nothing_there()
    if status:
        if status in _NOTED:
            capability = found[0].capability_id
            _note(db, tenant.id, connection_id, capability, _NOTED[status])
        raise HTTPException(status_code=status, headers=_headers(origin))
    return found[0], origin


def decoded(body: bytes) -> dict[str, Any]:
    """A call's JSON object; anything else is refused."""
    try:
        value = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        raise VisitorRefused(400, "not_understood") from None
    if not isinstance(value, dict):
        raise VisitorRefused(400, "not_understood")
    return value


def _counter(request: Request) -> Callable[[str, int, int], bool]:
    def count(name: str, tries: int, seconds: int) -> bool:
        return public_page_over_limit(request, "visitor", ((name, tries, seconds),))

    return count


router = APIRouter(prefix=PREFIX, tags=["integration"])


@router.get("/{connection_id}/widget.js", response_model=None, include_in_schema=False)
def widget(
    connection_id: str,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    status = refused(request)
    if status:
        _floor_room(request, "over")
    found = _door_at(db, tenant, connection_id)
    if found is None:
        raise _nothing_there()
    if status:
        if status in _NOTED:
            capability = found[0].capability_id
            _note(db, tenant.id, connection_id, capability, _NOTED[status])
        raise HTTPException(status_code=status)
    return Response(
        found[0].script(),
        media_type="text/javascript",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.options(
    "/{connection_id}/{action}", response_model=None, include_in_schema=False
)
def preflight(
    connection_id: str,
    action: str,
    request: Request,
    # first, so that nothing is asked of the database for one too many
    _room: None = Depends(_preflight_room),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    _spec, origin = _let_in(request, db, tenant, connection_id)
    return Response(
        status_code=204,
        headers={
            **_headers(origin),
            "Access-Control-Allow-Methods": "GET, POST",
            "Access-Control-Allow-Headers": f"content-type, {KEY_HEADER}",
            "Access-Control-Max-Age": "600",
        },
    )


@dataclass(frozen=True, slots=True)
class _Admitted:
    spec: VisitorDoorSpec
    origin: str


@checks_visitor_key
def admitted(
    connection_id: str,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> _Admitted:
    return _Admitted(*_let_in(request, db, tenant, connection_id))


async def read_body(
    request: Request, action: str, door: _Admitted = Depends(admitted)
) -> bytes:
    """The bytes as sent, read only once the door has let the caller in, and
    refused as soon as they are more than are taken."""
    limit = (
        min(door.spec.max_file_bytes, MAX_FILE_BODY)
        if action == "file"
        else MAX_TEXT_BODY
    )
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(status_code=413, headers=_headers(door.origin))
    return bytes(body)


def _serve(
    request: Request,
    db: Session,
    tenant: Tenant,
    connection_id: str,
    action: str,
    door: _Admitted,
    body: bytes,
) -> Response:
    spec, origin = door.spec, door.origin
    call = VisitorCall(
        tenant_id=tenant.id,
        connection_id=UUID(connection_id),
        action=action,
        method=request.method,
        key=request.headers.get(KEY_HEADER, "")[:200],
        body=body,
        origin=origin,
        count=_counter(request),
    )
    try:
        with db.begin_nested():
            answer = spec.serve(db, call)
    except VisitorRefused as said:
        if said.status in _NOTED:
            _note(db, tenant.id, connection_id, spec.capability_id, said.code)
        return JSONResponse({"error": said.code}, said.status, _headers(origin))
    except AccountAttemptUnavailable:
        _note(db, tenant.id, connection_id, spec.capability_id, "later")
        return JSONResponse({"error": "later"}, 503, _headers(origin))
    return JSONResponse(dict(answer.data), answer.status, _headers(origin))


@router.get("/{connection_id}/{action}", response_model=None, include_in_schema=False)
def ask(
    connection_id: str,
    action: str,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    door: _Admitted = Depends(admitted),
) -> Response:
    return _serve(request, db, tenant, connection_id, action, door, b"")


@router.post("/{connection_id}/{action}", response_model=None, include_in_schema=False)
def say(
    connection_id: str,
    action: str,
    request: Request,
    # in this order: nothing is read for somebody the door does not know
    door: _Admitted = Depends(admitted),
    body: bytes = Depends(read_body),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    return _serve(request, db, tenant, connection_id, action, door, body)


__all__ = [
    "AUDIENCE",
    "KEY_HEADER",
    "MAX_FILE_BODY",
    "MAX_TEXT_BODY",
    "PREFIX",
    "VISITOR_EXTENSION_POINT",
    "VISITOR_POINT",
    "VisitorAnswer",
    "VisitorCall",
    "VisitorDoorSpec",
    "VisitorRefused",
    "any_open",
    "decoded",
    "find_door",
    "origin_of",
    "router",
    "websites_of",
]

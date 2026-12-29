"""Where providers call the app.

The web process stores the call exactly as it arrived, sealed, answers and
leaves the rest to the worker: it has no key that opens a password, so it
checks no signature (:mod:`dotmac_integration.held_calls`). The address holds
an unguessable key and is the only credential here: no session, no form token.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Final

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.middleware.observability import hide_path_below
from dotmac_kernel.models import Tenant
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from dotmac_integration import handshake
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.held_calls import MAX_HELD_BODY, hold_call
from dotmac_integration.ingress import EndpointAddress, IngressCode
from dotmac_integration.spi import IngressRequest

PREFIX: Final = "/api/integrations/callbacks"
hide_path_below(PREFIX)

router = APIRouter(prefix=PREFIX, tags=["integration"])


async def read_body(request: Request) -> bytes:
    """The bytes as sent, refused as soon as they are more than are held."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_HELD_BODY:
            raise HTTPException(status_code=413)
    return bytes(body)


@router.post("/{key}", response_model=None, include_in_schema=False)
def receive_callback(
    key: str,
    request: Request,
    body: bytes = Depends(read_body),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    @contextmanager
    def unit_of_work() -> Iterator[Any]:
        with db.begin_nested():
            yield db

    outcome = hold_call(
        unit_of_work,
        endpoint=EndpointAddress(key),
        request=IngressRequest(
            raw_body=body,
            headers=dict(request.headers),
            params=dict(request.query_params),
            received_at=datetime.now(UTC),
        ),
        registry=connector_registry(),
        tenant_id=tenant.id,
    )
    if outcome.code is not IngressCode.HELD:
        return Response(status_code=outcome.status_code)
    _wake(db, tenant)
    return Response(status_code=200)


@router.get("/{key}", response_model=None, include_in_schema=False)
def answer_question(
    key: str,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    """A provider's question before it calls: the echo, or nothing at all."""
    echo = handshake.answer(
        db,
        key=key,
        request=IngressRequest(
            raw_body=b"",
            headers=dict(request.headers),
            params=dict(request.query_params),
            received_at=datetime.now(UTC),
        ),
        registry=connector_registry(),
        tenant_id=tenant.id,
    )
    if echo is None:
        return Response(status_code=404)
    return Response(
        content=echo,
        media_type="text/plain",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def _wake(db: Session, tenant: Tenant) -> None:
    """Have it checked now; without a task runner the minute job does it."""
    from dotmac_durable_timers import TaskError

    from dotmac_integration.tasks import queue_receive

    try:
        with db.begin_nested():
            queue_receive(db, tenant_id=tenant.id)
    except TaskError:
        pass


__all__ = ["PREFIX", "router"]

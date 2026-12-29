"""Another application searches the jobs of this one: the answering route.

Its key holds find rights and nothing else, so a key taken from the other
application's web process gives this search and no list. A kind answers only
when its switch is on and the key holds its right. The words come in the body
of a POST and are written nowhere.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

from dotmac_kernel import other_work
from dotmac_kernel.deps import get_db
from dotmac_kernel.exceptions import ForbiddenError, UnauthorizedError
from dotmac_kernel.machine_auth import (
    API_KEY_HEADER,
    MachinePrincipal,
    authenticate_machine,
)
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    shared_over_limit,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.signed_in import HEADER_AUTHENTICATED_ATTR, SIGNED_IN_GUARD_ATTR
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from dotmac_integration.copying import restore_state
from dotmac_integration.operations import record_operation
from dotmac_integration.other_work import (
    CLOSED_DAYS,
    KEY_PER_HOUR,
    SHARED,
    TELLS_OF,
)

PATH: Final = "/api/integrations/work-search"
router = APIRouter()
_NO_STORE: Final = {"Cache-Control": "no-store"}


def require_find_key(
    request: Request, db: Session = Depends(get_db)
) -> MachinePrincipal:
    raw = request.headers.get(API_KEY_HEADER)
    if not raw:
        raise UnauthorizedError(f"{API_KEY_HEADER} is required")
    principal = authenticate_machine(db, raw)
    rights = {found.right for found in other_work.findable().values()}
    # one right more, and the key is refused: asked at every search
    if not principal.scopes or not principal.scopes <= rights:
        raise ForbiddenError("This key is not for searching jobs.")
    request.state.machine_principal = principal
    request.state.source_application = principal.application
    return principal


# a key in a header, never sent by a browser by itself; refuses without one
setattr(require_find_key, HEADER_AUTHENTICATED_ATTR, True)
setattr(require_find_key, SIGNED_IN_GUARD_ATTR, True)


def answer(
    db: Any, principal: MachinePrincipal, words: str, now: datetime
) -> dict[str, Any]:
    """``{"more": bool, "items": [...]}``. "None", "closed to colleagues", "too
    old" and "switched off" are one answer: nothing."""
    tenant_id = principal.tenant_id
    closed_after = now - timedelta(days=resolve(db, CLOSED_DAYS, tenant_id=tenant_id))
    hits: list[tuple[Any, Any, str]] = []
    for kind, what in other_work.findable().items():
        if not principal.has_scope(what.right):
            continue
        if not resolve(db, SHARED[kind], tenant_id=tenant_id):
            continue
        tells = resolve(db, TELLS_OF[kind], tenant_id=tenant_id)
        rows = other_work.search(
            db,
            tenant_id,
            what,
            words,
            by_title=tells == "title",
            closed_after=closed_after,
        )
        hits.extend((row, what, tells) for row in rows)
    if len(hits) > other_work.MOST:
        return {"more": True, "items": []}
    hits.sort(key=lambda hit: hit[0].created_at, reverse=True)
    items = []
    for row, what, tells in hits:
        project = ""
        if tells != "number" and what.project is not None:
            project = other_work.masked(what.project(db, tenant_id, row))
        title = (
            other_work.masked(str(getattr(row, what.title) or ""))
            if tells == "title"
            else ""
        )
        number = str(getattr(row, what.number) or "") if what.number else ""
        items.append(
            {
                "kind": what.kind,
                "id": str(row.id),
                "number": _line(number, other_work.NUMBER_WIDTH),
                "title": _line(title, other_work.NAME_WIDTH),
                "project": _line(project, other_work.NAME_WIDTH),
            }
        )
    return {"more": False, "items": items}


def _line(value: str, width: int) -> str:
    """One printable line, cut: the asker refuses anything else."""
    text = " ".join(value.split())[:width]
    return "".join(c for c in text if c.isprintable())


@router.post(PATH, name="work_search")
def work_search(
    words: str = Body(..., embed=True, max_length=200),
    db: Session = Depends(get_db),
    principal: MachinePrincipal = Depends(require_find_key),
) -> JSONResponse:
    tenant_id = principal.tenant_id
    if restore_state(db, tenant_id)[1]:
        return JSONResponse(
            {"error": "Restored: not confirmed yet"}, 503, headers=_NO_STORE
        )
    try:
        over = shared_over_limit(
            f"other_work:key:{tenant_id}:{principal.credential_id}",
            resolve(db, KEY_PER_HOUR, tenant_id=tenant_id),
            3600,
        )
    except AccountAttemptUnavailable:
        over = True  # what can't be counted is not searched
    typed = " ".join(words.replace("\x00", "").split())[:100]
    said: dict[str, Any] = {"more": False, "items": []}
    if typed and not over:
        said = answer(db, principal, typed, datetime.now(UTC))
    # returned, not raised, so that a refusal is written down too
    record_operation(
        db,
        action="other_work.answered",
        entity_type="other_work",
        entity_id=str(principal.credential_id),
        details={
            "application": principal.application,
            "outcome": "limit" if over else "more" if said["more"] else "answered",
            "count": len(said["items"]),
        },
        tenant_id=tenant_id,
    )
    if over:
        return JSONResponse({"error": "Too many searches"}, 429, headers=_NO_STORE)
    return JSONResponse(said, headers=_NO_STORE)


# what a key for a connection may carry besides the published lists' rights
work_search.__dict__["__dotmac_key_scopes__"] = lambda: tuple(
    found.right for found in other_work.findable().values()
)


__all__ = ["PATH", "answer", "require_find_key", "router"]

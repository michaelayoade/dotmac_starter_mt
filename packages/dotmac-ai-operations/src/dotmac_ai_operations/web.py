"""The assistant's page: ask, watch, read, and press what it suggests."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ai_operations import assistant, tools
from dotmac_ai_operations import assistant_settings as settings
from dotmac_ai_operations.models import AIQuestion

USE: str = "ai_operations.assistant.use"
SETTINGS_READ: str = "ai_operations.settings.read"
_TEMPLATE = "ai_operations/admin/ai_operations/page.html"
_RELEASED = "ai_operations/admin/ai_operations/released.html"

router = APIRouter(prefix="/assistant")


def template_dir() -> Path:
    return Path(__file__).resolve().parent / "templates" / "ai_operations"


def _looker(
    db: Session, tenant: Tenant, party: Party, connection: str = ""
) -> tools.Looker:
    """What this person may look at for ``connection``: a question keeps the
    one it was asked of."""
    return tools.looker(
        db,
        tenant.id,
        party,
        lambda code: authorize_party(db, tenant=tenant, party=party, code=code),
        resolve(db, settings.RELEASED, tenant_id=tenant.id),
        connection or resolve(db, settings.CONNECTION, tenant_id=tenant.id),
        resolve(db, settings.RELEASED_FREE_TEXT, tenant_id=tenant.id),
    )


def _mine(
    db: Session, tenant: Tenant, party: Party, question_id: UUID, lock: bool = False
) -> AIQuestion:
    query = select(AIQuestion).where(
        AIQuestion.tenant_id == tenant.id,
        AIQuestion.id == question_id,
        AIQuestion.person_id == party.id,
    )
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise NotFoundError("There is no such question.")
    return row


def _page(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    row: AIQuestion | None = None,
    *,
    refused: str = "",
) -> HTMLResponse:
    who = _looker(db, tenant, party, row.connection if row else "")
    recent = db.scalars(
        select(AIQuestion)
        .where(AIQuestion.tenant_id == tenant.id, AIQuestion.person_id == party.id)
        .order_by(AIQuestion.created_at.desc())
        .limit(20)
    ).all()
    return render(
        request,
        _TEMPLATE,
        {
            "off": assistant.available(db, tenant.id),
            "row": row,
            "visible": row is not None and assistant.may_still_see(who, row),
            "refused": refused,
            "recent": recent,
            "used": assistant.usage(db, tenant.id, party.id)[0],
            "limit": resolve(db, settings.PERSON_MONTHLY, tenant_id=tenant.id),
            "record": request.query_params.get("list", ""),
            "record_id": request.query_params.get("id", ""),
            "wanted": request.query_params.get("use", assistant.SUMMARY),
        },
        status_code=422 if refused else 200,
    )


def _to(request: Request, question_id: UUID) -> RedirectResponse:
    return RedirectResponse(
        surface_path(request, "question", question_id=question_id), status_code=303
    )


@router.get("", response_class=HTMLResponse, name="ask")
def ask_form(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(USE)),
) -> HTMLResponse:
    return _page(request, db, tenant, party)


@router.get("/released", response_class=HTMLResponse, name="released")
def released_page(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(SETTINGS_READ)),
) -> HTMLResponse:
    """What would be sent out, for each kind of data, and to which connection."""
    codes = resolve(db, settings.RELEASED, tenant_id=tenant.id)
    connection = resolve(db, settings.CONNECTION, tenant_id=tenant.id)
    return render(
        request,
        _RELEASED,
        {
            "connection": connection,
            "kinds": tools.what_leaves(
                codes,
                connection,
                resolve(db, settings.RELEASED_FREE_TEXT, tenant_id=tenant.id),
            ),
        },
    )


@router.post("", response_model=None, name="create")
def create(
    request: Request,
    use: str = Form(...),
    question: str = Form(""),
    record: str = Form(""),
    record_id: str = Form(""),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(USE)),
) -> HTMLResponse | RedirectResponse:
    try:
        row = assistant.start(
            _looker(db, tenant, party),
            use=use,
            question=question,
            record_code=record,
            record_id=record_id,
        )
    except assistant.Refused as exc:
        return _page(request, db, tenant, party, refused=str(exc))
    db.commit()
    return _to(request, row.id)


@router.get("/{question_id}", response_class=HTMLResponse, name="question")
def question_page(
    request: Request,
    question_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(USE)),
) -> HTMLResponse:
    return _page(request, db, tenant, party, _mine(db, tenant, party, question_id))


@router.post("/{question_id}/step", response_model=None, name="step")
def step(
    request: Request,
    question_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(USE)),
) -> RedirectResponse:
    row = _mine(db, tenant, party, question_id, lock=True)
    if not assistant.available(db, tenant.id):
        assistant.look_up(_looker(db, tenant, party, row.connection), row)
    db.commit()
    return _to(request, question_id)


@router.post("/{question_id}/proposals/{number}", response_model=None, name="press")
def press(
    request: Request,
    question_id: UUID,
    number: int,
    reason: str = Form(""),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(USE)),
) -> RedirectResponse:
    """The person presses. The action's own right and rules decide."""
    row = _mine(db, tenant, party, question_id, lock=True)
    who = _looker(db, tenant, party, row.connection)
    if not 0 <= number < len(row.proposals) or not assistant.may_still_see(who, row):
        raise NotFoundError("There is no such suggestion.")
    proposal = row.proposals[number]
    model = tools.model_of(proposal["record"])
    if model is None or proposal.get("done"):
        raise NotFoundError("There is no such suggestion.")
    carry_out(
        who.ctx,
        model,
        proposal["action"],
        UUID(proposal["id"]),
        key=Key("form", f"ai:{row.id}:{number}"),
        reason=reason,
    )
    row.proposals = [
        {**p, "done": True} if i == number else p for i, p in enumerate(row.proposals)
    ]
    db.commit()
    return _to(request, question_id)


__all__ = ["USE", "router", "template_dir"]

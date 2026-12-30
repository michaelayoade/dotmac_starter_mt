"""The pages the framework has no word for yet."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import record_type
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import record_shown
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.exceptions import BadRequestError, ConflictError, ForbiddenError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import STAFF, surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import (
    AccountConfirmation,
    BankFile,
    BankFileLine,
    BankStatementLine,
)
from dotmac_banking.private_lines import (
    PRIVATE_READ,
    carries_private,
    private_rights,
)

router = APIRouter(prefix="/banking", tags=["web"])


def template_dir() -> Path:
    return Path(__file__).resolve().parent / "templates" / "banking"


async def _form(request: Request) -> dict[str, str]:
    return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}


def _private(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    file_id: UUID,
    kind: str,
    error: str = "",
) -> HTMLResponse:
    """The names and amounts of one private source's lines in a file."""
    right = private_rights().get(kind)
    if right is None or not authorize_party(db, tenant=tenant, party=party, code=right):
        raise ForbiddenError("You do not have the right to see these lines.")
    lines = db.scalars(
        select(BankFileLine)
        .where(
            BankFileLine.tenant_id == tenant.id,
            BankFileLine.file_id == file_id,
            BankFileLine.source_kind == kind,
        )
        .order_by(BankFileLine.line_number)
    ).all()
    statements = db.scalars(
        select(BankStatementLine)
        .where(
            BankStatementLine.tenant_id == tenant.id,
            carries_private([kind]),
        )
        .order_by(BankStatementLine.transaction_date.desc())
        .limit(200)
    ).all()
    references = {line.reference for line in lines if line.reference}
    names = {line.payee_name.lower() for line in lines}
    matched = [
        item
        for item in statements
        if (item.counterparty or "").lower() in names
        or any(
            ref in (item.reference or "") or ref in item.description
            for ref in references
        )
    ]
    if lines or matched:  # who read which private lines, and when
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_type="user",
            actor_id=str(party.id),
            actor_party_id=party.id,
            action=PRIVATE_READ,
            entity_type=record_type(cast(Any, BankFile.__table__)),
            entity_id=str(file_id),
            details={
                "kind": kind,
                "lines": [str(line.id) for line in lines],
                "statement_lines": [str(item.id) for item in matched],
            },
        )

    # and, for who sees all, on each record itself
    viewer = Viewer(
        party.id,
        lambda right: authorize_party(db, tenant=tenant, party=party, code=right),
        STAFF,
    )
    scope = TenantScope(tenant.id)
    record_shown(db, scope, viewer, "bank_payment", [line.id for line in lines])
    record_shown(
        db, scope, viewer, "bank_statement_line", [item.id for item in matched]
    )

    confirmers = dict(
        db.execute(
            select(AccountConfirmation.id, AccountConfirmation.confirmed_by).where(
                AccountConfirmation.tenant_id == tenant.id,
                AccountConfirmation.id.in_([line.confirmation_id for line in lines]),
            )
        ).all()
    )

    def url(line_id: UUID, what: str) -> str:
        return surface_path(
            request,
            "private_line_said",
            file_id=file_id,
            kind=kind,
            line_id=line_id,
            what=what,
        )

    return render(
        request,
        "banking/private_lines.html",
        {
            "error": error,
            "key": str(uuid4()),
            "lines": [
                {
                    "name": line.payee_name,
                    "bank_code": line.bank_code,
                    "amount": line.amount,
                    "currency": line.currency_code,
                    "reference": line.reference,
                    "confirmed_by": (confirmers.get(line.confirmation_id, "")),
                    "status": line.status,
                    "open": line.status in ("waiting", "unknown"),
                    "paid_url": url(line.id, "paid"),
                    "not_paid_url": url(line.id, "not_paid"),
                }
                for line in lines
            ],
            "statements": [
                {
                    "date": item.transaction_date,
                    "amount": item.amount,
                    "description": item.description,
                }
                for item in matched
            ],
        },
    )


_READ_FILES = "banking.bank_file.read"


@router.get(
    "/bank-files/{file_id}/private/{kind}", name="private_lines", response_model=None
)
def private_lines_page(
    file_id: UUID,
    kind: str,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(_READ_FILES)),
) -> HTMLResponse:
    return _private(request, db, tenant, party, file_id, kind)


@router.post(
    "/bank-files/{file_id}/private/{kind}/{line_id}/{what}",
    name="private_line_said",
    response_model=None,
)
def private_line_said(
    file_id: UUID,
    kind: str,
    line_id: UUID,
    what: str,
    request: Request,
    form: dict[str, str] = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(_READ_FILES)),
) -> HTMLResponse:
    from dotmac_kernel.commands import Key
    from dotmac_kernel.lists import ListContext

    from dotmac_banking.bankfile import mark_line_not_paid, mark_line_paid

    ctx = ListContext(
        db=db,
        tenant_id=tenant.id,
        actor=party,
        actor_id=str(party.id),
        now=datetime.now(UTC),
        permissions=frozenset(),
        audience=STAFF,
    )
    key = Key("form", f"{form.get('key', '')}:{line_id}:{what}")
    attempt = db.begin_nested()
    try:
        # the commands ask the source's rights, the private one among them
        if what == "paid":
            mark_line_paid(
                ctx,
                line_id,
                day=date.fromisoformat(form.get("day", "")),
                reference=form.get("text", ""),
                key=key,
            )
        else:
            mark_line_not_paid(ctx, line_id, reason=form.get("text", ""), key=key)
    except (BadRequestError, ConflictError, ForbiddenError, ValueError) as refused:
        attempt.rollback()
        return _private(request, db, tenant, party, file_id, kind, str(refused))
    attempt.commit()
    return _private(request, db, tenant, party, file_id, kind)


__all__ = ["router", "template_dir"]

"""The two pages where one an approval waits for decides it. Everything else
is drawn from the definitions, a person's own under their own records."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from dotmac_approvals import (
    ApprovalError,
    Ballot,
    DecisionAction,
    KernelPeople,
    Lowered,
    ProcessDeclaration,
    Shown,
    StepKind,
    WaitingItem,
    decide,
    registered_processes,
    waiting_for,
)
from dotmac_kernel.booking import LedgerRefusal
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.money import currency
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebSurfaceContribution,
    surface_path,
)
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_expenses import advance_approval, claim_received
from dotmac_expenses.advance_approval import ADVANCE_PROCESS
from dotmac_expenses.approval import CLAIM_PROCESS
from dotmac_expenses.contracts import ExpensesError
from dotmac_expenses.models import CashAdvance
from dotmac_expenses.service import (
    _claim,
)

PAGE_WORDS: Final[tuple[LocalizedText, ...]] = ()
RECEIPT_USE: Final = "expenses.receipt"

router = APIRouter(prefix="/expenses", tags=["web"])


def _field(
    name: str,
    label: str,
    *,
    options: list[tuple[str, str]] | None = None,
    kind: str = "text",
    required: bool = True,
    value: str = "",
) -> dict[str, Any]:
    return {
        "name": name,
        "label": label,
        "options": options,
        "kind": kind,
        "required": required,
        "value": value,
    }


def _form(
    request: Request,
    route: str,
    title: str,
    fields: list,
    submit: str,
    upload: bool = False,
    **path: Any,
) -> dict[str, Any]:
    return {
        "action": surface_path(request, route, **path),
        "title": title,
        "fields": fields,
        "submit": submit,
        "upload": upload,
    }


def _page(request: Request, title: str, *, forms: list, tables: list) -> Response:
    return render(
        request,
        "expenses/admin/expenses/page.html",
        {
            "active_nav": "expenses",
            "title": title,
            "forms": forms,
            "tables": tables,
            "refused": request.query_params.get("refused", "")[:200],
        },
    )


def _said(form: FormData, name: str) -> str:
    return str(form.get(name, "")).strip()


def _amount(form: FormData, name: str) -> Decimal:
    try:
        return Decimal(_said(form, name))
    except InvalidOperation as exc:
        raise ValueError("Give a number.") from exc


def _lowered(approved: Decimal | None, reason: str | None) -> str:
    return f", approved {approved}: {reason}" if reason else ""


def _waiting(
    db: Session,
    tenant: Tenant,
    party: Party,
    declaration: ProcessDeclaration,
    item_id: UUID,
) -> WaitingItem:
    """This item, only while it waits for this person."""
    for item in waiting_for(
        db,
        tenant_id=tenant.id,
        person_id=party.id,
        declarations={declaration.code: declaration},
        people=KernelPeople(db, tenant.id),
    ):
        if item.subject_id == str(item_id) and item.kind != StepKind.TASK:
            return item
    raise HTTPException(status_code=404, detail="Nothing here waits for you.")


def _decision_fields(item: WaitingItem) -> list[dict[str, Any]]:
    """What was looked at goes back with the vote."""
    return [
        _field("run", "", kind="hidden", value=str(item.shown.run_id)),
        _field("digest", "", kind="hidden", value=item.shown.content_digest),
        _field("position", "", kind="hidden", value=str(item.shown.position)),
    ]


def _voting(form: FormData, item: WaitingItem) -> dict[str, Any]:
    shown = Shown(
        UUID(_said(form, "run")), _said(form, "digest"), int(_said(form, "position"))
    )
    return {
        "shown": shown,
        "vote": DecisionAction.APPROVE,
        "reason": _said(form, "reason") or None,
        "on_behalf_of": item.on_behalf_of,
    }


def _as_shown(form: FormData) -> bool:
    """The amount stands as the page showed it."""
    return _amount(form, "amount") == _amount(form, "seen")


def _claim_ballot(
    form: FormData, item: WaitingItem, claim: Any, tenant_id: UUID, person: UUID
) -> Ballot:
    lines = tuple(
        Lowered(
            str(line.id),
            _amount(form, f"amount_{line.id}"),
            _said(form, f"why_{line.id}"),
            _amount(form, f"seen_{line.id}"),
        )
        for line in claim.lines
    )
    return Ballot(
        tenant_id=tenant_id,
        subject_id=str(claim.id),
        actor_id=person,
        lowered=lines,
        **_voting(form, item),
    )


@router.get("/claims/{claim_id}", name="claim.decide", response_model=None)
def claim_decide(
    claim_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> Response:
    item = _waiting(db, tenant, party, CLAIM_PROCESS, claim_id)
    claim = _claim(db, tenant_id=tenant.id, claim_id=claim_id)
    lines = sorted(claim.lines, key=lambda line: line.sequence)
    rows = []
    for x in lines:
        rows.append(
            {
                "text": f"{x.description}: receipts {len(x.receipts)}"
                + _lowered(x.approved_amount, x.lowered_reason)
                + (f", no proof: {x.no_proof_reason}" if x.no_proof_reason else "")
            }
        )
        rows += [
            {
                "text": f"Receipt {receipt.original_filename}",
                "href": surface_path(
                    request,
                    "claim.receipt",
                    claim_id=claim_id,
                    line_id=x.id,
                    file_id=receipt.file_id,
                ),
            }
            for receipt in x.receipts
        ]
    if missing := claim_received.not_sent_of(db, tenant.id, claim_id):
        rows.insert(0, {"text": missing})
    fields = _decision_fields(item)
    process = registered_processes()[CLAIM_PROCESS.code]
    assert process.lowerable is not None
    allowed_of = {
        x.line_id: x.allowed
        for x in process.lowerable(db, tenant.id, str(claim_id), False)
    }
    for line in lines:
        allowed = allowed_of[str(line.id)]
        label = f"{line.expense_date} {line.description}, claimed {line.claimed_amount}"
        fields += [
            _field(f"seen_{line.id}", "", kind="hidden", value=str(allowed)),
            _field(f"amount_{line.id}", label, value=str(allowed)),
            _field(f"why_{line.id}", "Why, if lowered", required=False),
        ]
    fields.append(_field("reason", "Note", required=item.own_item))
    return _page(
        request,
        f"{claim.reference}: {claim.purpose}",
        tables=[
            {
                "title": f"{claim.total_claimed_amount} {claim.currency_code}",
                "rows": rows,
            }
        ],
        forms=[
            _form(
                request,
                "claim.approve",
                "Approve",
                fields,
                "Approve",
                claim_id=claim_id,
            )
        ],
    )


@router.get(
    "/claims/{claim_id}/lines/{line_id}/receipts/{file_id}",
    name="claim.receipt",
    response_model=None,
)
def claim_receipt(
    claim_id: UUID,
    line_id: UUID,
    file_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> Response:
    """A receipt of a claim that waits for this person, opened from where they
    decide it: no right to read every claim line is needed."""
    _waiting(db, tenant, party, CLAIM_PROCESS, claim_id)
    claim = _claim(db, tenant_id=tenant.id, claim_id=claim_id)
    road = record_files_road()
    if (
        road is None
        or road.staff_take is None
        or line_id not in {line.id for line in claim.lines}
    ):
        raise HTTPException(status_code=404, detail="No such receipt.")
    ctx = ListContext(
        db=db,
        tenant_id=tenant.id,
        actor=party,
        actor_id=str(party.id),
        now=datetime.now(UTC),
        permissions=frozenset(),
        audience=STAFF,
    )
    # the files module asks again who may see it, and notes that it was taken
    return road.staff_take(ctx, "expenses.claim_line", line_id, file_id)


@router.post("/claims/{claim_id}/approve", name="claim.approve")
async def claim_approve(
    claim_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> Response:
    form = await request.form()
    item = _waiting(db, tenant, party, CLAIM_PROCESS, claim_id)

    def work() -> None:
        claim = _claim(db, tenant_id=tenant.id, claim_id=claim_id)
        # the one road of every decision: what was seen and allowed is kept,
        # and the claimant is told
        decide(
            db,
            ballot=_claim_ballot(form, item, claim, tenant.id, party.id),
            people=KernelPeople(db, tenant.id),
            code=CLAIM_PROCESS.code,
        )

    target = surface_path(request, "claim.decide", claim_id=claim_id)
    try:
        with db.begin_nested():
            work()
    except (DomainError, ExpensesError, ApprovalError, LedgerRefusal, ValueError) as no:
        said = str(no)[:200] or "Not done."
        return RedirectResponse(f"{target}?refused={said}", status_code=303)
    # Voted: the item no longer waits for this person, so its page is gone.
    return RedirectResponse("/approvals", status_code=303)


@router.get("/advances/{advance_id}", name="advance.decide", response_model=None)
def advance_decide(
    advance_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> Response:
    item = _waiting(db, tenant, party, ADVANCE_PROCESS, advance_id)
    row = db.scalar(
        select(CashAdvance).where(
            CashAdvance.tenant_id == tenant.id, CashAdvance.id == advance_id
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="No such advance.")
    allowed = row.amount if row.approved_amount is None else row.approved_amount
    places = currency(row.currency_code).minor_units
    fields = [
        *_decision_fields(item),
        _field("seen", "", kind="hidden", value=f"{allowed:.{places}f}"),
        _field("amount", "Approve", value=f"{allowed:.{places}f}"),
        _field("why", "Why, if lowered", required=False),
        _field("reason", "Note", required=item.own_item),
    ]
    return _page(
        request,
        f"{row.reference}: {row.purpose}",
        tables=[
            {
                "title": "Advance",
                "rows": [
                    {
                        "text": f"{row.amount} {row.currency_code}"
                        + _lowered(row.approved_amount, row.lowered_reason)
                    }
                ],
            }
        ],
        forms=[
            _form(
                request,
                "advance.approve",
                "Approve",
                fields,
                "Approve",
                advance_id=advance_id,
            )
        ],
    )


@router.post("/advances/{advance_id}/approve", name="advance.approve")
async def advance_vote(
    advance_id: UUID,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> Response:
    form = await request.form()
    item = _waiting(db, tenant, party, ADVANCE_PROCESS, advance_id)
    target = surface_path(request, "advance.decide", advance_id=advance_id)
    try:
        with db.begin_nested():
            if _as_shown(form):
                # an advance has no lines: the one road of every decision
                decide(
                    db,
                    ballot=Ballot(
                        tenant_id=tenant.id,
                        subject_id=str(advance_id),
                        actor_id=party.id,
                        lowered=(),
                        **_voting(form, item),
                    ),
                    people=KernelPeople(db, tenant.id),
                    code=ADVANCE_PROCESS.code,
                )
            else:
                # a lowered advance keeps its own road
                advance_approval.vote(
                    db,
                    tenant_id=tenant.id,
                    advance_id=advance_id,
                    actor=party.id,
                    people=KernelPeople(db, tenant.id),
                    approved=_amount(form, "amount"),
                    lowered_reason=_said(form, "why"),
                    **_voting(form, item),
                )
    except (DomainError, ExpensesError, ApprovalError, LedgerRefusal, ValueError) as no:
        said = str(no)[:200] or "Not done."
        return RedirectResponse(f"{target}?refused={said}", status_code=303)
    return RedirectResponse("/approvals", status_code=303)


SURFACE: Final = WebSurfaceContribution(
    code="self",
    facet="staff_admin",
    routers=(router,),
    templates=TemplatePackage(
        namespace="expenses", root=Path(__file__).resolve().parent / "templates"
    ),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = ["PAGE_WORDS", "RECEIPT_USE", "SURFACE"]

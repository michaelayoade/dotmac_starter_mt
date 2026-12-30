"""The escalation policies: one for each escalation a definition declares. Who is
asked and after how long is set here; what raises it is the definition's."""

from __future__ import annotations

from pathlib import Path
from typing import Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.errors import NotFoundError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
    surface_path,
)
from dotmac_kernel.wording import audit_words
from dotmac_template_studio import role_choices
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_operational_escalations.cases import clock_of, later_after_taken
from dotmac_operational_escalations.contracts import (
    DraftPolicyVersion,
    EscalationError,
    Level,
    PolicyVersionState,
    SavePolicy,
)
from dotmac_operational_escalations.definitions import declared
from dotmac_operational_escalations.models import (
    EscalationPolicy,
    EscalationPolicyVersion,
)
from dotmac_operational_escalations.service import (
    activate_policy_version,
    deactivate_policy,
    draft_policy_version,
    reactivate_policy,
    save_policy,
)
from dotmac_operational_escalations.telling import levels_of

MANAGE: Final = "operational_escalations.policies.manage"
SAVED: Final = "operational_escalations.policy.saved"
AUDIT_ACTIONS: Final = (SAVED,)
_TITLE = LocalizedText("operational_escalations.page.policies", "Escalation policies")
WORDS: Final = (
    _TITLE,
    *audit_words({SAVED: "Escalation changed", "escalation_policy": "Escalation"}),
)


def _code(subject_type: str, trigger: str) -> str:
    return f"{subject_type}.{trigger}"


def _name(subject_type: str, trigger: str) -> str:
    return f"{subject_type.replace('_', ' ').capitalize()}: {trigger}"


def _current(db: Session, tenant_id: UUID, code: str):
    """The policy of a declaration and its active version, either may be None."""
    policy = db.scalar(
        select(EscalationPolicy).where(
            EscalationPolicy.tenant_id == tenant_id, EscalationPolicy.code == code
        )
    )
    if policy is None:
        return None, None
    version = db.scalar(
        select(EscalationPolicyVersion).where(
            EscalationPolicyVersion.tenant_id == tenant_id,
            EscalationPolicyVersion.policy_id == policy.id,
            EscalationPolicyVersion.state == PolicyVersionState.ACTIVE,
        )
    )
    return policy, version


def _words(said: str) -> list[str]:
    return [word.strip() for word in said.split(",") if word.strip()]


def _levels_shown(
    db: Session, version: EscalationPolicyVersion | None
) -> list[dict[str, str]]:
    """The levels as typed, and one empty row to add the next."""
    shown = []
    for level in levels_of(version) if version else []:
        named = db.scalars(
            select(Party.email).where(Party.id.in_([UUID(p) for p in level.people]))
        )
        shown.append(
            {
                "after": str(level.after_hours),
                "roles": ", ".join(level.roles),
                "people": ", ".join(sorted(named)),
            }
        )
    return [*shown, {"after": "", "roles": "", "people": ""}]


def _levels_asked(
    db: Session, tenant_id: UUID, after: list[str], roles: list[str], people: list[str]
) -> tuple[Level, ...] | None:
    """None: something typed is not a number, a role or a person here. A row
    with no hours is not a level."""
    known = set(role_choices(db, tenant_id))
    found = []
    for hours, role_words, person_words in zip(after, roles, people, strict=False):
        if not hours.strip():
            continue
        if not hours.strip().isdigit():
            return None
        asked_roles = _words(role_words)
        ids = []
        for address in _words(person_words):
            person = db.scalar(
                select(Party.id).where(
                    Party.tenant_id == tenant_id,
                    Party.email == address.lower(),
                    Party.is_active.is_(True),
                )
            )
            if person is None:
                return None
            ids.append(str(person))
        if set(asked_roles) - known:
            return None
        found.append(Level(int(hours), tuple(asked_roles), tuple(ids)))
    return tuple(found)


def _rows(db: Session, tenant_id: UUID) -> list[dict[str, object]]:
    rows = []
    for subject_type, trigger in declared():
        policy, version = _current(db, tenant_id, _code(subject_type, trigger))
        rows.append(
            {
                "code": _code(subject_type, trigger),
                "name": _name(subject_type, trigger),
                "levels": _levels_shown(db, version),
                "repeat": str(version.repeat_hours) if version else "24",
                "clock": clock_of(subject_type, version.clock if version else None),
                "after_taken": later_after_taken(
                    subject_type, version.after_taken if version else None
                ),
                "on": bool(version and policy and policy.active),
            }
        )
    return rows


router = APIRouter(prefix="/escalations", tags=["web"])


@router.get("", name="list", response_model=None)
def index(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(MANAGE)),
) -> Response:
    return render(
        request,
        "operational_escalations/admin/operational_escalations/index.html",
        {
            "active_nav": "escalations",
            "rows": _rows(db, tenant.id),
            "refused": request.query_params.get("refused", ""),
        },
    )


@router.post("/{code}", name="save", response_model=None)
def save(
    request: Request,
    code: str,
    after: list[str] = Form([]),
    roles: list[str] = Form([]),
    people: list[str] = Form([]),
    repeat: str = Form("24", max_length=6),
    after_taken: str = Form("", max_length=5),
    clock: str = Form("", max_length=8),
    on: str = Form("", max_length=5),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(MANAGE)),
) -> Response:
    found = next((d for d in declared() if _code(*d) == code), None)
    if found is None:
        raise NotFoundError("no such escalation")
    subject_type, trigger = found
    back = surface_path(request, "list")
    levels = _levels_asked(db, tenant.id, after, roles, people)
    if (
        levels is None
        or clock not in ("always", "working")
        or not (repeat.isdigit() and int(repeat) > 0)
    ):
        return RedirectResponse(f"{back}?refused={code}", status_code=303)
    scope = TenantScope(tenant.id)
    try:
        with db.begin_nested():
            policy, _ = _current(db, tenant.id, code)
            policy_id = save_policy(
                db,
                scope=scope,
                command=SavePolicy(code, _name(*found), subject_type, trigger),
                expected_version=None if policy is None else policy.version,
            )
            version = draft_policy_version(
                db,
                scope=scope,
                command=DraftPolicyVersion(
                    policy_id=policy_id,
                    level=1,
                    # the notice's own rule chooses channel and connection
                    channels=("notice",),
                    unresolved_after_seconds=levels[0].after_hours * 3600
                    if levels
                    else None,
                    levels=levels,
                    repeat_hours=int(repeat),
                    after_taken=bool(after_taken),
                    clock=clock,
                ),
            )
            activate_policy_version(db, scope=scope, version_id=version.id)
            switch = reactivate_policy if on else deactivate_policy
            switch(db, scope=scope, policy_id=policy_id)
    except EscalationError:
        return RedirectResponse(f"{back}?refused={code}", status_code=303)
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=party.id,
        actor_type="user",
        actor_id=str(party.id),
        action=SAVED,
        entity_type="escalation_policy",
        entity_id=str(policy_id),
        details={"code": code, "on": bool(on)},
    )
    return RedirectResponse(back, status_code=303)


SURFACE: Final = WebSurfaceContribution(
    code="policies",
    facet="staff_admin",
    routers=(router,),
    navigation=(
        WebNavItem(
            code="operational_escalations.policies",
            region="primary",
            label=None,
            route_name="list",
            order=91,
        ),
    ),
    pages=(WebPage("list", _TITLE),),
    templates=TemplatePackage(
        namespace="operational_escalations",
        root=Path(__file__).resolve().parent / "templates",
    ),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = ["AUDIT_ACTIONS", "MANAGE", "SURFACE", "WORDS"]

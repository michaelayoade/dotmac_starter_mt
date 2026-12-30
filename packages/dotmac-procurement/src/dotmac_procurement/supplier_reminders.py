"""Reminders of approvals, proofs and contracts that are about to end, by the
messages road. Who is told is the notice's rule; how early is a setting."""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.settings_resolver import resolve
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    get_rule,
    raise_notice,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_procurement.models import (
    SupplierApproval,
    SupplierApprovalProof,
    SupplierApprovalStatus,
    SupplierContract,
    SupplierContractStatus,
)
from dotmac_procurement.settings import APPROVAL_REMINDER_DAYS, CONTRACT_REMINDER_DAYS
from dotmac_procurement.supplier_rules import today

_APPROVE: Final = "procurement.supplier_approval.approve"
_VARIABLES: Final = ("supplier", "what", "ends_on")

APPROVAL_ENDING: Final = NoticeType(
    code="procurement.supplier_approval_ending",
    label="Supplier approval or proof ending",
    variables=_VARIABLES,
    sample={"supplier": "Acme", "what": "Cables", "ends_on": "2027-01-31"},
    audiences=("staff",),
    outside=(),
)
CONTRACT_ENDING: Final = NoticeType(
    code="procurement.supplier_contract_ending",
    label="Supplier contract ending",
    variables=_VARIABLES,
    sample={"supplier": "Acme", "what": "SC-1", "ends_on": "2027-01-31"},
    audiences=("staff",),
    outside=(),
)
TYPES: Final = (APPROVAL_ENDING, CONTRACT_ENDING)
TEXTS: Final = tuple(
    MessageText(
        one.code,
        f"{one.label}: {{supplier}}",
        "{what} of {supplier} ends on {ends_on}.",
    )
    for one in TYPES
)

#: An ended one is still said once, if it ended within this many days.
_LATE: Final = 30


def mark_for(ends_on: date, on: date, days: int) -> str | None:
    """Which reminder is due; each is sent once. 0 days: never."""
    left = (ends_on - on).days
    if not days or left > days or left < -_LATE:
        return None
    return "ended" if left < 0 else "soon"


def _say(
    db: Session,
    tenant_id: UUID,
    notice: NoticeType,
    about: tuple[str, UUID],
    supplier: UUID,
    what: str,
    ends_on: date,
    mark: str,
    key: str,
) -> int:
    party = db.get(Party, supplier)
    roles: tuple[str, ...] = ()
    if not get_rule(db, tenant_id, notice).roles:
        # until someone says otherwise: who may approve suppliers
        roles = tuple(active_permissions().require(_APPROVE).default_roles)
    return raise_notice(
        db,
        tenant_id,
        notice,
        key=f"{key}:{ends_on}:{mark}",
        values={
            "supplier": "" if party is None else party.display_name,
            "what": what,
            "ends_on": ends_on.isoformat(),
        },
        audiences={"staff": ()},
        roles=roles,
        about=about,
    )


def _approvals(db: Session, tenant_id: UUID, on: date) -> int:
    days = resolve(db, APPROVAL_REMINDER_DAYS, tenant_id=tenant_id)
    made = 0
    approved = {
        row.id: row
        for row in db.scalars(
            select(SupplierApproval).where(
                SupplierApproval.tenant_id == tenant_id,
                SupplierApproval.status == SupplierApprovalStatus.APPROVED,
            )
        )
    }
    latest: dict[tuple[UUID, str], Any] = {}
    for line in db.scalars(
        select(SupplierApprovalProof).where(
            SupplierApprovalProof.tenant_id == tenant_id,
            SupplierApprovalProof.supplier_approval.in_(list(approved)),
        )
    ):
        key = (line.supplier_approval, line.proof)
        if key not in latest or line.valid_until > latest[key].valid_until:
            latest[key] = line

    def renewed(row: Any, ends_on: date, proof: str | None) -> bool:
        """Another approval of the supplier carries it on."""
        others = [
            x
            for x in approved.values()
            if x.id != row.id and x.supplier == row.supplier
        ]
        if proof is None:
            return any(x.valid_to > ends_on for x in others)
        return any(
            (x.id, proof) in latest and latest[x.id, proof].valid_until > ends_on
            for x in others
        )

    ending = [
        (row, row.number, row.valid_to, f"procurement.approval:{row.id}")
        for row in approved.values()
        if not renewed(row, row.valid_to, None)
    ] + [
        (
            approved[line.supplier_approval],
            line.proof,
            line.valid_until,
            f"procurement.proof:{line.id}",
        )
        for line in latest.values()
        if not renewed(approved[line.supplier_approval], line.valid_until, line.proof)
    ]
    for row, what, ends_on, key in ending:
        if mark := mark_for(ends_on, on, days):
            made += _say(
                db,
                tenant_id,
                APPROVAL_ENDING,
                ("supplier_approval", row.id),
                row.supplier,
                what,
                ends_on,
                mark,
                key,
            )
    return made


def _contracts(db: Session, tenant_id: UUID, on: date) -> int:
    days = resolve(db, CONTRACT_REMINDER_DAYS, tenant_id=tenant_id)
    made = 0
    for row in db.scalars(
        select(SupplierContract).where(
            SupplierContract.tenant_id == tenant_id,
            SupplierContract.status == SupplierContractStatus.ACTIVE,
            SupplierContract.ends_on >= on - timedelta(days=_LATE),
        )
    ):
        if mark := mark_for(row.ends_on, on, days):
            made += _say(
                db,
                tenant_id,
                CONTRACT_ENDING,
                ("supplier_contract", row.id),
                row.supplier,
                row.number,
                row.ends_on,
                mark,
                f"procurement.contract:{row.id}",
            )
    return made


def remind(db: Session, tenant_id: UUID) -> int:
    """Raise what is due today. Raising again adds nothing."""
    on = today(db, tenant_id)
    return _approvals(db, tenant_id, on) + _contracts(db, tenant_id, on)


def reminders_job(db: Session, scope: Any, run_context: Any) -> Any:
    made = remind(db, scope.tenant_id)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="reminded", counters={"messages": made})


def with_reminders(module: ModuleManifest) -> ModuleManifest:
    """``module`` with the reminders: their notices, words and daily job."""
    return replace(
        module,
        dependencies=tuple(dict.fromkeys((*module.dependencies, "template_studio"))),
        contributions=(
            *module.contributions,
            *(Contribution(NOTICE_POINT, one) for one in TYPES),
            *(Contribution(MESSAGE_TEXTS_POINT, one) for one in TEXTS),
        ),
        jobs=(
            *module.jobs,
            JobSpec(
                code="procurement.supplier_reminders",
                handler="dotmac_procurement.supplier_reminders:reminders_job",
                plane="tenant",
                interval_seconds=86_400,
                max_interval_seconds=86_400,
                description="Remind of ending supplier approvals and contracts.",
            ),
        ),
    )

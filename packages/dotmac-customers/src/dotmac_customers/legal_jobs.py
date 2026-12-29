"""Ask customers who can sign in to accept the terms in force, and remind them.

They go on using their portal meanwhile; nothing is held back.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import acting
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.display import company_day
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from dotmac_kernel.web_surfaces import CUSTOMER
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_customers import legal
from dotmac_customers.models import CustomerAccount

REMINDER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="terms_reminder_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="Days between reminders to accept the terms",
    description="0 asks once and never reminds.",
)
register_specs([REMINDER_DAYS])
_PER_RUN = 500


def _in_force(db: Session, tenant_id: UUID) -> list[Any]:
    """The version in force of each page, where it asks to be accepted."""
    pages = db.scalars(
        select(legal.LegalVersion.page)
        .where(
            legal.LegalVersion.tenant_id == tenant_id,
            legal.LegalVersion.status == legal.LegalStatus.PUBLISHED,
        )
        .distinct()
    )
    found = (legal.current(db, tenant_id, page) for page in pages)
    return [version for version in found if version and version.asks_acceptance]


def _tell(db: Session, tenant_id: UUID, address: str, row: Any, key: str) -> None:
    subject = f"Please accept: {row.title}"
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=key,
        on_conflict="return_existing",
        channel="email",
        category="account.access",
        address=address,
        subject=subject,
        text=f"{subject}.\nSign in to your account and open Terms to read it.\n",
        template_provenance="customers:terms",
    )


def ask(db: Session, tenant_id: UUID, now: datetime) -> tuple[int, int]:
    """(newly asked, reminded)."""
    signs_in = dict(
        db.execute(
            select(CustomerAccount.id, PortalAccess.email)
            .join(
                PortalAccess,
                (PortalAccess.tenant_id == CustomerAccount.tenant_id)
                & (PortalAccess.party_id == CustomerAccount.party_id),
            )
            .where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.status != "closed",
                PortalAccess.audience == CUSTOMER,
                PortalAccess.is_active.is_(True),
            )
        ).all()
    )
    # imported here: the manifest stands on the services
    from dotmac_customers.manifest import module

    model = legal.LegalAcceptance
    waiting = legal.AcceptanceStatus.WAITING
    asked = 0
    for version in _in_force(db, tenant_id):
        had = set(
            db.scalars(
                select(model.account_id).where(
                    model.tenant_id == tenant_id, model.version_id == version.id
                )
            )
        )
        # an older version of the page no longer asks
        for older in db.scalars(
            select(legal.LegalAcceptance).where(
                model.tenant_id == tenant_id,
                model.status == waiting,
                model.read_at == f"/legal?page={version.page}",
                model.version_id != version.id,
            )
        ):
            with acting(
                db, module, legal.LegalAcceptance, "replace", cause="newer_version"
            ):
                older.status = legal.AcceptanceStatus.REPLACED
        for account_id in [a for a in signs_in if a not in had][: _PER_RUN - asked]:
            row = legal._asked_of(tenant_id, account_id, version)
            row.reminded_at = now
            db.add(row)
            db.flush()
            _tell(db, tenant_id, signs_in[account_id], row, f"terms:{row.id}")
            asked += 1
    days = int(resolve(db, REMINDER_DAYS, tenant_id=tenant_id))
    reminded = 0
    if days > 0:
        for row in db.scalars(
            select(model)
            .where(
                model.tenant_id == tenant_id,
                model.status == waiting,
                model.reminded_at <= now - timedelta(days=days),
            )
            .limit(_PER_RUN)
        ):
            if row.account_id in signs_in:
                row.reminded_at = now
                key = f"terms:{row.id}:{company_day(db, tenant_id, now).isoformat()}"
                _tell(db, tenant_id, signs_in[row.account_id], row, key)
                reminded += 1
    db.flush()
    return asked, reminded


def ask_job(db: Session, scope: Any, run_context: Any) -> Any:
    asked, reminded = ask(db, scope.tenant_id, datetime.now(UTC))
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(
        detail="asked", counters={"asked": asked, "reminded": reminded}
    )

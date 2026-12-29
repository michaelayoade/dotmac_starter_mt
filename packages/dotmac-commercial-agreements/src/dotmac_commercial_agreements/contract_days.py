"""Each day: terms that renew roll on, ended contracts end, staff are reminded."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.record_actions import after_action, carry_out
from dotmac_kernel.settings_resolver import resolve
from dotmac_template_studio import NoticeType, get_rule, message_state, raise_notice
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_commercial_agreements.contract_models import (
    ContractStatus,
    CustomerContract,
)
from dotmac_commercial_agreements.contract_rules import (
    CUSTOMER_NOTICE_DAYS,
    REMINDER_DAYS,
    TOLD_IN_TIME_DAYS,
    may_renew,
    renewal_due,
    signed,
)
from dotmac_commercial_agreements.contracts import (
    CHANGE,
    CUSTOMER_PARTY,
    RENEWS,
    renewal_key,
)

_log: Final = logging.getLogger(__name__)


def _notice(code: str, label: str) -> NoticeType:
    return NoticeType(
        code=code,
        label=label,
        variables=("number", "day"),
        audiences=("staff",),
        outside=(),
        channels=("email",),
        stale_after_hours=0,
        sample={"number": "CT-1", "day": "2027-01-31"},
    )


CONTRACT_DUE: Final = _notice(
    "commercial_agreements.contract_due", "A contract ends or renews soon"
)
CONTRACT_ENDED: Final = _notice(
    "commercial_agreements.contract_ended", "A contract has ended"
)
CONTRACT_UNTOLD: Final = _notice(
    "commercial_agreements.contract_untold", "A customer could not be told in time"
)
CONTRACT_RENEWS: Final = NoticeType(
    # a contract renews only when this was handed over in time
    may_opt_out=False,
    code=RENEWS,
    label="Your contract renews soon",
    variables=("number", "day"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "CT-1", "day": "2027-01-31"},
)
CONTRACT_NOTICE: Final = _notice(
    "commercial_agreements.contract_notice", "A customer gave notice"
)
NOTICES: Final = (
    CONTRACT_DUE,
    CONTRACT_ENDED,
    CONTRACT_RENEWS,
    CONTRACT_NOTICE,
    CONTRACT_UNTOLD,
)
TEXTS: Final = (
    MessageText(
        CONTRACT_UNTOLD.code,
        "Contract {number} won't renew: the customer wasn't told",
        "Contract {number} won't renew: the customer wasn't told in time. It ends "
        "on {day}. A new version can still be signed before then.",
    ),
    MessageText(
        CONTRACT_NOTICE.code,
        "Notice on contract {number}",
        "The customer gave notice on contract {number}. Its last day is {day}. "
        "Its services run on.",
    ),
    MessageText(
        RENEWS,
        "Contract {number} renews unless you give notice by {day}",
        "Contract {number} renews by itself. To end it, give notice by {day}.",
    ),
    MessageText(
        CONTRACT_DUE.code,
        "Contract {number} ends or renews on {day}",
        "Contract {number} ends or renews on {day}.",
    ),
    MessageText(
        CONTRACT_ENDED.code,
        "Contract {number} has ended",
        "Contract {number} ended on {day}. Its services go on until somebody "
        "ends them.",
    ),
)


def _tell(db: Session, row: CustomerContract, notice: NoticeType, on: date) -> None:
    roles: tuple[str, ...] = ()
    if not get_rule(db, row.tenant_id, notice).roles:
        roles = tuple(active_permissions().require(CHANGE).default_roles)
    raise_notice(
        db,
        row.tenant_id,
        notice,
        key=f"{notice.code}:{row.id}:{on}",
        values={"number": row.number, "day": str(on)},
        audiences={"staff": ()},
        roles=roles,
        about=("customer_contract", row.id),
    )


def _tell_customer(db: Session, row: CustomerContract, deadline: date) -> None:
    party = (
        CUSTOMER_PARTY[0](db, row.tenant_id, row.customer_id)
        if CUSTOMER_PARTY and row.customer_id
        else None
    )
    if party is None:
        return
    raise_notice(
        db,
        row.tenant_id,
        CONTRACT_RENEWS,
        key=renewal_key(row),
        values={"number": row.number, "day": str(deadline)},
        audiences={"customer": (party,)},
        about=("customer_contract", row.id),
    )


def pass_day(db: Session, tenant_id: UUID, now: datetime) -> dict[str, int]:
    today = company_day(db, tenant_id, now)
    before = int(resolve(db, REMINDER_DAYS, tenant_id=tenant_id))
    ahead = int(resolve(db, CUSTOMER_NOTICE_DAYS, tenant_id=tenant_id))
    in_time = int(resolve(db, TOLD_IN_TIME_DAYS, tenant_id=tenant_id))
    renews = may_renew(db, tenant_id)
    counts = {"renewed": 0, "ended": 0, "reminded": 0}
    rows = db.scalars(
        select(CustomerContract).where(
            CustomerContract.tenant_id == tenant_id,
            CustomerContract.status.in_(
                (ContractStatus.OPEN.value, ContractStatus.NOTICE.value)
            ),
        )
    ).all()
    ctx = ListContext(db, tenant_id, None, running_job() or "", now, audience=STAFF)
    for row in rows:
        notice = row.status == ContractStatus.NOTICE.value
        due = row.last_day if notice else row.ends_on
        if due is None or not signed(db, tenant_id, row.id):
            continue
        if not notice and renews and row.renews_months > 0 and row.told_for != due:
            deadline = due - timedelta(days=row.notice_days)
            latest = deadline - timedelta(days=in_time)
            if deadline - timedelta(days=ahead) <= today <= latest:
                _tell_customer(db, row, deadline)
                state = message_state(db, tenant_id, RENEWS, renewal_key(row))
                if state in ("accepted", "delivered"):
                    row.told_for = due  # handed over, and in time
            elif latest < today <= due:
                _tell(db, row, CONTRACT_UNTOLD, due)
        if due < today:
            if not notice and renewal_due(db, row):
                try:
                    with db.begin_nested():
                        carry_out(
                            ctx,
                            CustomerContract,
                            "renew",
                            row.id,
                            key=Key("job", f"contract-renew:{row.id}:{due}"),
                        )
                    counts["renewed"] += 1
                except DomainError as refused:
                    _log.warning("contract %s not renewed: %s", row.id, refused)
                continue
            else:
                try:
                    with db.begin_nested():
                        carry_out(
                            ctx,
                            CustomerContract,
                            "end",
                            row.id,
                            key=Key("job", f"contract-end:{row.id}:{due}"),
                        )
                        _tell(db, row, CONTRACT_ENDED, due)
                    counts["ended"] += 1
                except DomainError as refused:
                    _log.warning("contract %s not ended: %s", row.id, refused)
                continue
        if before > 0 and row.reminded_for != due and due - today <= timedelta(before):
            _tell(db, row, CONTRACT_DUE, due)
            row.reminded_for = due
            counts["reminded"] += 1
    db.flush()
    return counts


def _customer_gave(
    ctx: ListContext, model: type, code: str, record_id: UUID, key: Any
) -> None:
    if model is CustomerContract and code == "customer_notice":
        row = ctx.db.get(CustomerContract, record_id)
        if row is not None and row.last_day is not None:
            _tell(ctx.db, row, CONTRACT_NOTICE, row.last_day)


after_action(_customer_gave)


def job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        counts = pass_day(db, tenant_id, datetime.now(UTC))
    return JobOutcome(counters=counts)

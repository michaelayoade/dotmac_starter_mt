"""Use worked out or bought and not asked for, and credits for it not yet given,
told to subscriptions before an application stops charging (D-1078). A month
left out as prepaid use, or from before use was counted, is never asked and not
told.

Each group says whether somebody can still finish it. One nobody can (a month
with nothing to charge and no way to work it out, a withdrawn charge) is listed
and holds no handover up (D-1186). A credit is always finished by the run or by
a person (D-1232)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_money_flows import (
    charge_state,
    charge_stopped,
    open_charges,
    standing_charges,
)
from sqlalchemy import func, not_, or_, select
from sqlalchemy.orm import Session

from dotmac_usage_rating.charges import (
    BOUGHT_KIND,
    SOURCE_SYSTEM,
    bought_key,
    never_charged,
    payer_port,
)
from dotmac_usage_rating.models import (
    CreditState,
    MonthState,
    TopUpState,
    UsageCredit,
    UsageMonth,
    UsageTopUp,
)
from dotmac_usage_rating.periods import charged_by_others

_NEVER_ASKED = (MonthState.prepaid_left_out, MonthState.before_upgrade)
#: With these, or with an amount, a month can still be asked.
_CAN_ASK = (MonthState.part_month, MonthState.waits_for_press, MonthState.failed)

Group = tuple[str, int, str, str, bool]


def bought_open(
    db: Session, tenant_id: UUID, service_id: UUID | None = None
) -> tuple[list[UUID], list[UUID]]:
    """Ordered data: ``(still waits or was never asked, nobody can)``."""
    waits: list[UUID] = []
    stuck: list[UUID] = []
    port = payer_port()
    for row in db.scalars(
        select(UsageTopUp)
        .where(
            UsageTopUp.tenant_id == tenant_id,
            UsageTopUp.state == TopUpState.ordered,
            *(() if service_id is None else (UsageTopUp.service_id == service_id,)),
        )
        .order_by(UsageTopUp.ordered_at, UsageTopUp.id)
    ):
        key = bought_key(row.id)
        answer = charge_state(db, tenant_id, key)
        # charged by another system, taken back, or stopped by a person: nobody
        # is asked for it here any more (D-1230)
        if charged_by_others(db, tenant_id, row.service_id):
            gone = True
        elif answer is None:
            payer = None if port is None else port.payer(db, tenant_id, row.service_id)
            gone = never_charged(db, tenant_id, row, payer)
        else:
            gone = answer.state in ("withdrawn", "taken_back") or charge_stopped(
                db, tenant_id, key
            )
        (stuck if gone else waits).append(row.id)
    return waits, stuck


def _bought(db: Session, tenant_id: UUID) -> list[Group]:
    waits, stuck = bought_open(db, tenant_id)
    said = (
        ("Bought data not yet asked or paid (Bought data)", waits, True),
        (
            "Bought data that will not be charged (Bought data); it does not stop "
            "the handover",
            stuck,
            False,
        ),
    )
    return [
        (words, len(ids), "usage_bought_data", str(ids[0]), holds)
        for words, ids, holds in said
        if ids
    ]


def _asked_open(db: Session, tenant_id: UUID) -> list[Group]:
    """Extra use already asked and not finished (D-1231). Bought data is said
    in its own group."""
    keys = [
        key
        for key in open_charges(db, tenant_id, SOURCE_SYSTEM)
        if key.source_kind != BOUGHT_KIND
    ]
    if keys:
        keys = standing_charges(db, tenant_id, keys)
    if not keys:
        return []
    words = "Extra use asked and not finished (pay, withdraw or stop each)"
    return [(words, len(keys), "rated_usage", keys[0].source_fact_id, True)]


def open_months() -> tuple[tuple[Any, ...], Any]:
    """``(a month not charged that may still be, whether it can be asked)``: the
    one rule of what somebody can still finish."""
    month = UsageMonth
    return (
        (month.uncharged.is_(True), month.state.not_in(_NEVER_ASKED)),
        or_(month.amount.is_not(None), month.state.in_(_CAN_ASK)),
    )


def unasked(db: Session, tenant_id: UUID) -> list[Group]:
    """``(words, count, record kind, one record's id, holds)``."""
    month, credit = UsageMonth, UsageCredit
    open_month, askable = open_months()
    asked = (
        (
            "Months of use not charged (Months of use, tab 'Not charged')",
            "usage_month",
            month,
            month.period_start,
            (*open_month, askable),
            True,
        ),
        (
            "Months of use with nothing that can be charged as they stand (Months "
            "of use, tab 'Not charged'); they do not stop the handover",
            "usage_month",
            month,
            month.period_start,
            (*open_month, not_(askable)),
            False,
        ),
        (
            "Credits for extra use not yet given (approve or refuse each)",
            "usage_credit",
            credit,
            credit.raised_at,
            (credit.state == CreditState.waiting,),
            True,
        ),
    )
    found: list[Group] = []
    for words, record, model, order, where, holds in asked:
        rows = db.execute(
            select(model.id, func.count().over())
            .where(model.tenant_id == tenant_id, *where)
            .order_by(order)
            .limit(1)
        ).first()
        if rows is not None:
            found.append((words, int(rows[1]), record, str(rows[0]), holds))
    return [*found, *_asked_open(db, tenant_id), *_bought(db, tenant_id)]


__all__ = ["bought_open", "open_months", "unasked"]

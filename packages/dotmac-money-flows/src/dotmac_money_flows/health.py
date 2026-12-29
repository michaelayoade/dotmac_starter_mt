"""On the health page: the charges that can't be priced."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_billing import DocumentsRefused
from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

UNPRICED_URGENT_DAYS: SettingSpec[int] = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="unpriced_urgent_days",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=1,
    max_value=90,
    label="A charge that can't be priced is urgent after, days",
    description="It stops nobody and charges nothing.",
)
register_specs([UNPRICED_URGENT_DAYS])
_log = logging.getLogger(__name__)


#: How many reasons the line prices at a reading: a health section has seconds.
_PRICED: Final = 20
#: How many charges of a reason are looked at for one that answers.
_LOOKED_AT: Final = 5


def _refused_now(db: Session, tenant_id: UUID, keys: Sequence[Any]) -> bool:
    """Whether the charges of one reason can't be priced now: asked of the
    oldest that answers. One no longer asked, over, or unreadable says nothing
    of the others; where none answers, an unreadable one counts as refused, so
    that its reason stays on the line."""
    from dotmac_money_flows import charging, waiting

    unreadable = False
    for key in keys[:_LOOKED_AT]:
        try:
            charge = charging.charge_of(db, tenant_id, key)
            if charge is None:
                continue  # no longer asked: it says nothing of the others
            charging.price_of(db, TenantScope(tenant_id), charge)
        except DocumentsRefused as refused:
            if refused.code in waiting.NEVER:
                continue
            return True
        except DBAPIError:
            raise
        except Exception:
            _log.exception("a waiting charge could not be read")
            unreadable = True
            continue
        return False
    return unreadable


def unpriced_waiting(
    db: Session, tenant_id: UUID
) -> tuple[dict[str, list[datetime]], list[list[datetime]]]:
    """Of the charges in "Charges waiting" with nothing held and no money waited
    for, by the reason kept with them: (reason -> since when, for the reasons
    refused a price now (``_refused_now``); since when, for each reason
    beyond those priced). Whether it was ever asked makes no difference. A
    charge held after a restore is in the first whatever its price: it waits
    for a person, and may hold up the later periods of its service (D-1919)."""
    from dotmac_money_flows.contracts import RatedChargeKeyV1
    from dotmac_money_flows.funded_charge import charge_ref_for
    from dotmac_money_flows.invoice_setup import WaitingCharge, WaitingStatus
    from dotmac_money_flows.waiting_money import MoneyWaiting

    asked = set(
        db.scalars(
            select(MoneyWaiting.charge_ref).where(MoneyWaiting.tenant_id == tenant_id)
        )
    )
    kept = db.execute(
        select(
            WaitingCharge.source_system,
            WaitingCharge.source_kind,
            WaitingCharge.source_fact_id,
            WaitingCharge.source_fact_version,
            WaitingCharge.reason,
            WaitingCharge.since,
            WaitingCharge.asked_restore,
        )
        .where(
            WaitingCharge.tenant_id == tenant_id,
            WaitingCharge.status == WaitingStatus.waiting,
            WaitingCharge.held.is_(None),
        )
        .order_by(WaitingCharge.since, WaitingCharge.id)
    )
    # the oldest reason first, and in each its oldest charge
    reasons: dict[str, list[tuple[Any, datetime]]] = {}
    held: dict[str, list[datetime]] = {}
    for system, kind, fact, version, reason, since, restore in kept:
        if restore is not None:
            held.setdefault(str(reason), []).append(since)
            continue
        key = RatedChargeKeyV1(system, kind, fact, version)
        if charge_ref_for(key) not in asked:
            reasons.setdefault(str(reason), []).append((key, since))
    found: dict[str, list[datetime]] = {}
    for reason, charges in list(reasons.items())[:_PRICED]:
        if _refused_now(db, tenant_id, [key for key, _ in charges]):
            found[reason] = [since for _, since in charges]
    rest = [[since for _, since in c] for c in list(reasons.values())[_PRICED:]]
    return {**held, **found}, rest


def _unpriced(context: HealthContext) -> list[HealthLine]:
    db, tenant_id = context.db, context.tenant_id
    if tenant_id is None:
        return []
    found, rest = unpriced_waiting(db, tenant_id)
    if not found and not rest:
        return [HealthLine("Charges that can't be priced", "None", WORKING)]
    days = int(resolve(db, UNPRICED_URGENT_DAYS, tenant_id=tenant_id))
    urgent_from = db.scalar(select(func.now())) - timedelta(days=days)

    def line(name: str, what: str, since: datetime) -> HealthLine:
        return HealthLine(
            name,
            f"{what} since {company_day(db, tenant_id, since)}",
            NOT_WORKING if since <= urgent_from else UNKNOWN,
            since=since,
        )

    lines = [
        line(reason[:200], f"{len(since)} waiting", min(since))
        for reason, since in found.items()
    ]
    if rest:
        charges = sum(len(since) for since in rest)
        what = f"{charges} waiting for {len(rest)} more reasons"
        lines.append(line("Other reasons", what, min(map(min, rest))))
    return lines


UNPRICED = HealthSection(
    code="money_flows.unpriced_charges",
    title=LocalizedText("money_flows.health.unpriced", "Charges that can't be priced"),
    read=_unpriced,
    page="staff:money_flows_waiting_list",
    alarm="now",
)

__all__ = ["UNPRICED"]

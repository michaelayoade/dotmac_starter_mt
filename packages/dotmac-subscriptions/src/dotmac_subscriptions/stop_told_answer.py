"""What subscriptions told a customer about a prepaid stop: the warning that
the paid time ends, or that a payment went back (``money_flows.stop_told``).
Reads only."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import settings_display
from dotmac_kernel.notice_road import (
    notice_accepted_at,
    notice_state,
    notice_unreached_since,
)
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.charges import _asked, _line, line_state
from dotmac_subscriptions.models import SubscriptionContract, SubscriptionLineCharge
from dotmac_subscriptions.money import stops_without_warning
from dotmac_subscriptions.settings import PREPAID_WARN_DAYS

_ENDS: Final = "subscriptions.prepaid_ends"
_BOUNCED: Final = "subscriptions.prepaid_stop"


def stop_without_warning(db: Session, tenant_id: UUID) -> bool:
    """Whether the company chose "without warning", on the switch that is on."""
    return stops_without_warning(db, tenant_id)


def _handed(db: Session, tenant_id: UUID, code: str, key: str) -> datetime | None:
    if notice_state(db, tenant_id, code, key) not in ("accepted", "delivered"):
        return None
    return notice_accepted_at(db, tenant_id, code, key)


def _paid_end(db: Session, tenant_id: UUID, row: Any) -> date | None:
    """The day the paid time of this period ends now, the company's day."""
    state = line_state(db, tenant_id, row)
    if state is None or state.ends_at is None:
        return None
    until = state.ends_at + timedelta(days=row.moved_days)
    return until.astimezone(settings_display(db, tenant_id).timezone).date()


class _Told:
    def free_from(
        self,
        db: Session,
        tenant_id: UUID,
        service_ref: str,
        *,
        stops_on: date | None,
        since: datetime | None,
        days: int,
        unreached_days: int,
        now: datetime,
    ) -> datetime | None:
        try:
            contract_id = UUID(service_ref)
        except ValueError:
            return None
        contract = db.get(SubscriptionContract, contract_id)
        if contract is None or contract.tenant_id != tenant_id:
            return None
        lines = db.scalars(
            select(SubscriptionLineCharge.contract_line_key)
            .where(
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.contract_id == contract_id,
            )
            .distinct()
        ).all()
        warned = max(int(resolve(db, PREPAID_WARN_DAYS, tenant_id=tenant_id)), 1)
        found: list[datetime] = []

        def told(handed: datetime | None, after: int) -> None:
            if handed is None:
                return
            if handed.tzinfo is None and now.tzinfo is not None:
                handed = handed.replace(tzinfo=now.tzinfo)
            if since is None or handed >= since:
                found.append(handed + timedelta(days=after))

        for line_key in lines:
            history = _asked(db, tenant_id, line_key)
            if not history:
                continue
            newest = history[-1]
            state = line_state(db, tenant_id, newest)
            if state is None or state.state != "waiting":
                continue
            line = _line(db, tenant_id, newest.contract_version_id, line_key)
            if line is not None and line.add_on:
                continue  # an extra stops no service
            bounced = len(history) > 1 and history[-2].bounce_asked_at is not None
            # only the ordinary stop: after money went back, and after stops
            # were off (``since``), there is always a notice first
            if (
                stops_on is None
                and since is None
                and not bounced
                and stop_without_warning(db, tenant_id)
            ):
                found.append(now)
            if newest.bounce_decided_at is not None:
                told(newest.bounce_decided_at, 0)  # a person pressed
            if len(history) < 2:
                continue
            before = history[-2]
            if before.bounce_asked_at is not None:
                # after a bounce only what was said of the bounce counts
                if before.bounce_told_at is not None:
                    told(before.bounce_told_at, warned)
                elif unreached_days:
                    first = notice_unreached_since(
                        db,
                        tenant_id,
                        _BOUNCED,
                        f"bounce:{line_key}:{before.number}:",
                        since,
                    )
                    if first and first + timedelta(days=unreached_days) <= now:
                        found.append(first + timedelta(days=unreached_days))
            elif before.end_told_key and before.end_told_on == _paid_end(
                db, tenant_id, before
            ):
                told(_handed(db, tenant_id, _ENDS, before.end_told_key), warned)
        return min(found, default=None)


TOLD: Final = _Told()

__all__ = ["TOLD", "stop_without_warning"]

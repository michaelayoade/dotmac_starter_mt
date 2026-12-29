"""What the next charge run would ask, worked out as the run works it out and
saved nowhere. Shown before charging is switched on."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from sqlalchemy import func, select

from dotmac_subscriptions.charges import accounts_to_charge, charge_account
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.money import would_ask
from dotmac_subscriptions.statuses import ENDED


class _Preview:
    def would_ask(self, ctx: ListContext, from_day: date) -> Iterable[Any]:
        services: dict[str, set[UUID]] = {}
        totals: dict[str, Decimal] = {}
        oldest: dict[str, date] = {}
        activated: set[UUID] = set()
        for account in accounts_to_charge(ctx.db, ctx.tenant_id):
            report = charge_account(ctx, account, ctx.now, from_day, saving=False)
            activated.update(report.activates)
            for contract_id, charge in report.charges:
                code = charge.price.currency.code
                day = company_day(
                    ctx.db, ctx.tenant_id, charge.starts_at or charge.due_at
                )
                services.setdefault(code, set()).add(contract_id)
                totals[code] = totals.get(code, Decimal(0)) + charge.price.amount
                oldest[code] = min(day, oldest.get(code, day))
        asked = [
            would_ask(
                what="Subscriptions",
                services=len(services[code]),
                currency=code,
                total=totals[code],
                oldest=oldest[code],
            )
            for code in sorted(totals)
        ]
        if activated:
            asked.append(
                would_ask(
                    what="Waiting services that become active",
                    services=len(activated),
                )
            )
        asked.append(would_ask("Differences of plan changes", 0, counted=False))
        others = ctx.db.scalar(
            select(func.count())
            .select_from(SubscriptionContract)
            .where(
                SubscriptionContract.tenant_id == ctx.tenant_id,
                SubscriptionContract.charged_elsewhere.is_(True),
                SubscriptionContract.status.not_in(ENDED),
            )
        )
        if others:
            asked.append(would_ask("Charged elsewhere: nothing asked here", others))
        return asked


PREVIEW: Final = _Preview()

__all__ = ["PREVIEW"]

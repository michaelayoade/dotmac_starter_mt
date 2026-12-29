"""What a customer is told of a new price of a service they have. Used only
where the notices module is composed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from dotmac_kernel.display import company_day
from sqlalchemy.orm import Session

from dotmac_subscriptions import stop_warnings
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.price_changes import net


@dataclass(frozen=True, slots=True)
class Studio:
    """The notices module's part, handed over by the file that declares it is
    composed: this one may not import it."""

    raise_notice: Callable[..., Any]
    message_state: Callable[..., Any]
    message_accepted_at: Callable[..., Any]
    change: Any
    lower: Any
    off: Any


_STUDIO: list[Studio] = []


def bind_studio(studio: Studio) -> None:
    _STUDIO[:] = [studio]


def _key(row: Any) -> str:
    return f"price:{row.id}:{row.said_day}"


def _money(currency: str, value: Any) -> str:
    return f"{currency} {value.normalize():,f}"


def say(db: Session, row: Any, what: str) -> None:
    contract = db.get(SubscriptionContract, row.contract_id)
    if contract is None or not stop_warnings._PEOPLE or not _STUDIO:
        return
    studio = _STUDIO[0]
    people = stop_warnings._PEOPLE[0](db, row.tenant_id, contract.customer_id)
    values = {"service": contract.service_number or contract.description or ""}
    notice, key = studio.off, f"price-off:{row.id}"
    if what != "off":
        lower = net(row.new_price, row.quantity, row.new_discount) < net(
            row.old_price, row.quantity, row.discount_amount
        )
        notice, key = studio.lower if lower else studio.change, _key(row)
        values.update(
            old=_money(row.currency, row.old_price),
            new=_money(row.currency, row.new_price),
            day=row.said_day,
        )
    studio.raise_notice(
        db,
        row.tenant_id,
        notice,
        key=key,
        values=values,
        audiences={"customer": list(people)},
    )


def heard(db: Session, row: Any) -> date | None:
    """The day the message was accepted, the company's day; None: not yet."""
    if not _STUDIO:
        return None
    studio = _STUDIO[0]
    state = studio.message_state(db, row.tenant_id, studio.change.code, _key(row))
    if state not in ("accepted", "delivered"):
        return None
    at = studio.message_accepted_at(db, row.tenant_id, studio.change.code, _key(row))
    return company_day(db, row.tenant_id, at or datetime.now(UTC))

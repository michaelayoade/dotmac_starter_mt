"""The pay link an order's module declares, apart from the invoice's: naming it
loads neither the integrator nor anything that asks a provider. ``pay_link``
puts its two functions here as it is loaded, which the link between the two
modules does where the integrator runs; until then the page shows nothing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.access_links import LinkAct, LinkDone, LinkPurpose, LinkRefused
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

RIGHT: Final = "billing.pay_link.make"


def word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"money_flows.pay_link.{code}", english)


CUSTOMERS_PAY_IN_PORTAL: Final = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="customers_pay_in_portal",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers pay and add money in their portal",
)
NOT_MADE: Final = (
    "'Customers pay and add money in their portal' is off, so no pay link is made."
)

#: ``(show, pay, by_bank)``, put here by ``pay_link``.
ORDER_PAGE: list[tuple[Any, Any, Any]] = []


def _order_by_bank(db: Session, tenant_id: UUID, order_id: UUID) -> str:
    if not ORDER_PAGE:
        return "Paying here is switched off. Ask us how to pay by bank."
    return str(ORDER_PAGE[0][2](db, tenant_id, order_id))


def _show_order(
    db: Session, tenant_id: UUID, order_id: UUID
) -> Mapping[str, object] | None:
    return ORDER_PAGE[0][0](db, tenant_id, order_id) if ORDER_PAGE else None


def _pay_order(
    db: Session, tenant_id: UUID, order_id: UUID, values: Mapping[str, str]
) -> LinkDone:
    if not ORDER_PAGE:
        raise LinkRefused(word("not_now", "This can't be paid online now"))
    return ORDER_PAGE[0][1](db, tenant_id, order_id, values)


def order_pay_purpose(code: str, kind: str) -> LinkPurpose:
    """The pay link for an order, declared by the module that owns orders, under
    its own ``code``. Its record kind has the fields ``number`` and ``to_pay``."""
    return LinkPurpose(
        code=code,
        title=word("order_title", "Pay an order"),
        right=RIGHT,
        kind=kind,
        fields=("number", "to_pay"),
        show=_show_order,
        code_asked=False,
        follows=CUSTOMERS_PAY_IN_PORTAL,
        closed_reason=NOT_MADE,
        when_closed=_order_by_bank,
        act=LinkAct(
            word("pay", "Pay"),
            _pay_order,
            fields=(("email", word("your_email", "Your e-mail address"), "email"),),
        ),
        days=30,
    )


__all__ = [
    "CUSTOMERS_PAY_IN_PORTAL",
    "NOT_MADE",
    "ORDER_PAGE",
    "RIGHT",
    "order_pay_purpose",
    "word",
]

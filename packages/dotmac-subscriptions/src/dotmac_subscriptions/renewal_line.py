"""What a customer reads on their own service before it renews from their balance:
the day, what it needs and whether the unused money covers it.

A link of services and subscriptions that only reads, behind its own switch
(``subscriptions_renewal_line.portal_renewal_line``). Nothing is charged early.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import (
    Contribution,
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.display import said as said_value
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from dotmac_subscriptions.declared import SETTINGS_RIGHT
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.money import (
    needs_period,
    refusals,
)
from dotmac_subscriptions.plan_change import waiting_upgrade
from dotmac_subscriptions.renewal_reads import (
    NOW,
    held_for,
    next_taken,
    price_of,
    still_missing,
)

RENEWAL_LINE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("subscriptions_renewal_line"),
    key="portal_renewal_line",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers read what their next renewal needs",
)
register_specs([RENEWAL_LINE])


def _plans_change() -> bool:
    """Whether a plan change can be asked for and carried out here."""
    try:
        found: Any = active_contributions("service_changes.plans")
    except ContributionError:
        return False
    return any(getattr(entry.target, "can_change", lambda: False)() for entry in found)


def renewal(
    db: Session,
    tenant_id: UUID,
    subscription_id: UUID,
    now: datetime,
    *,
    amounts: bool,
) -> str:
    """Before a prepaid service renews: the day, what it needs and whether the
    unused money covers it. It reads only; the renewal itself takes the money on
    its day, and a prepaid customer never owes. No amount is said where the next
    period isn't the last one again, and none to anybody not allowed money
    (``amounts``)."""
    contract = db.get(SubscriptionContract, subscription_id)
    if (
        contract is None
        or contract.tenant_id != tenant_id
        or str(contract.status) != "active"
        or contract.billing_account_id is None
        or contract.planned_step == "end"
    ):
        return ""
    account = contract.billing_account_id
    try:
        if needs_period(db, tenant_id, account, now):
            return ""  # billed after use: nothing renews from the balance
    except refusals():
        return ""
    found = next_taken(db, tenant_id, contract)
    if found is None:
        return ""
    day = found[0]
    if day != NOW and day < company_day(db, tenant_id, now):
        # a bounced or late period: its day is gone, it waits
        day, found = NOW, (NOW, found[1])
    if day == NOW:
        worked = still_missing(db, tenant_id, contract, found) if amounts else None
        short = None if worked is None else worked[3]
        add = (
            f"{short.currency.code} {short.amount:,f}"
            if short is not None and short.amount
            else "money"
        )
        return f"Your renewal is waiting for money: add {add} to your account."
    said = f"Renews on {said_value(day, load_display(db, tenant_id))}"
    held = held_for(db, tenant_id, found[1])
    price = price_of(db, tenant_id, contract, found[1]) if held else None
    if price is not None and held >= price.amount:
        return said + ". The next period is paid."
    worked = still_missing(db, tenant_id, contract, found) if amounts else None
    if worked is not None:
        needs, have, before, short = worked
        code = needs.currency.code
        said += f" and needs {code} {needs.amount:,f}"
        if short is not None:  # None: an earlier renewal's amount isn't known
            covers = (
                "your balance covers it"
                if not short.amount
                else f"add {code} {short.amount:,f} to your account"
            )
            if before:
                left = max(have.amount - before, Decimal(0))
                said += (
                    f": {code} {left:,f} of your balance is left after the renewals"
                    f" that fall due before it; {covers}"
                )
            else:
                said += f": {covers}"
                if short.amount > max(needs.amount - have.amount, Decimal(0)):
                    said += ", together with what falls due before it"
    said += "."
    if (
        contract.planned_step is None
        and not waiting_upgrade(db, tenant_id, contract.id)
        and _plans_change()
    ):
        said += " You can ask for another plan from then."
    return said


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"subscriptions.renewal_line.{code}", english)


module = ModuleManifest(
    code="subscriptions_renewal_line",
    version="0.1.0",
    joins=("services", "subscriptions"),
    effects=("none",),
    switch=RENEWAL_LINE,
    setting_domains=("subscriptions_renewal_line",),
    contributions=(
        Contribution(
            "services.renewal_said", Partner("subscriptions_renewal_line", renewal)
        ),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="subscriptions.renewal_line",
            title=_word("title", "Renewal in the portal"),
            group="subscriptions",
            fields=(
                SettingsField(
                    "subscriptions_renewal_line",
                    RENEWAL_LINE.key,
                    "switch",
                    section="renewal_line",
                ),
            ),
            sections=(
                SettingsSection("renewal_line", _word("section", "What is said")),
            ),
            read=SETTINGS_RIGHT,
            manage=SETTINGS_RIGHT,
        ),
    ),
)

__all__ = ["module"]

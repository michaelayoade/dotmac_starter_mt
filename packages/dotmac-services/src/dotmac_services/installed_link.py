"""A plan that starts when installed is started by subscriptions' own command.
Runs exactly when services and subscriptions both run. Which plans do is a
setting of services, empty until somebody lists one."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day, settings_display
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import STAFF
from dotmac_subscriptions.charges import installed_start, start_installed
from dotmac_subscriptions.models import SubscriptionContract
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.ports import START_POINT, START_SAYS_POINT


def start(
    db: Session,
    tenant_id: UUID,
    subscription_id: UUID,
    job: str,
    installed_at: datetime,
) -> None:
    """Subscriptions' own rules decide: a plan that starts when installed, and
    for prepaid only once it is paid. The day counted is the day of installation,
    in the company's time, not the day this runs."""
    now = installed_at.astimezone(settings_display(db, tenant_id).timezone)
    ctx = ListContext(
        db=db,
        tenant_id=tenant_id,
        actor=None,
        actor_id=job,
        now=now,
        permissions=frozenset(),
        audience=STAFF,
    )
    start_installed(ctx, subscription_id, Key("job", f"installed:{subscription_id}"))


def says(
    db: Session, tenant_id: UUID, subscription_id: UUID, now: datetime
) -> tuple[str, ...]:
    """Shown before "Installation finished" is pressed: by subscriptions' own
    reading, so it says what the press does. Reads only."""
    contract = db.scalar(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == subscription_id,
        )
    )
    found = None if contract is None else installed_start(db, contract, now)
    if found is None:
        return ("Billing does not change: its start does not wait for installation.",)
    kind, when = found
    day = company_day(db, tenant_id, when)
    if kind == "elsewhere":
        return (f"Charged elsewhere: no money is asked first; starts {day:%d %b %Y}.",)
    if kind == "unpaid":
        return (
            "Prepaid and not paid yet: nothing is charged now. Paid time begins "
            "when it is paid.",
        )
    if kind == "prepaid":
        return (f"Prepaid and paid: paid time counts from {day:%d %b %Y}.",)
    return (f"Postpaid: billed from {day:%d %b %Y}, at the agreed price.",)


module = ModuleManifest(
    code="services_installed",
    version="0.1.0",
    joins=("services", "subscriptions"),
    effects=("none",),
    contributions=(
        Contribution(START_POINT, Partner("services_installed", start)),
        Contribution(START_SAYS_POINT, Partner("services_installed", says)),
    ),
)

__all__ = ["module", "start"]

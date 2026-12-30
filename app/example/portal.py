"""The portals and outside sign-in, as this application composes them.

A signed-in customer acts for the accounts that are their own party record. A
reseller's person reaches their reseller and its customers. A contractor's
person is let in while their supplier has a running contract, or as our own
employee, and sees only visits that name them or their contractor. Who gets
portal access is given by staff.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from dotmac_customers.points import portal_accounts
from dotmac_integration.outside_sign_in import ConnectedProviders
from dotmac_kernel.access_link_web import access_link_module
from dotmac_kernel.datasets import install_accounts
from dotmac_kernel.display import company_zone
from dotmac_kernel.external_sign_in import install_sign_in_providers
from dotmac_kernel.models import Party
from dotmac_kernel.portal_auth import let_in_by
from dotmac_kernel.portal_web import portal_mount, portal_signin_module
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER, RESELLER
from dotmac_people.employed import at_work
from dotmac_people.models import Employee
from dotmac_portal import module as portal_pages
from dotmac_procurement.portal_let_in import (
    firms,
    only_people_of,
    ticked,
    works_for_a_supplier,
)
from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

_FACETS = {
    audience: f"{audience}_portal" for audience in (CUSTOMER, INSTALLER, RESELLER)
}

modules = (
    *(portal_signin_module(who, facet=facet) for who, facet in _FACETS.items()),
    access_link_module(),
    # staff's own records on the staff pages, and the pages of each sign-in above
    portal_pages,
)
# A template name, not a process shell.
_mounts = tuple(
    portal_mount(who, shell="portal/shell.html")  # noqa: S604  # nosec B604
    for who in _FACETS
)
web_facets = tuple(facet for facet, _ in _mounts)
authentication_profiles = tuple(profile for _, profile in _mounts)


def _does_work(person_id: UUID, today: date) -> Any:
    """As our employee, a contractor of their own, or through one let in."""
    return or_(
        # our own technician, through the last working day (D-1721)
        exists().where(Employee.party_id == person_id, *at_work(today)),
        works_for_a_supplier(person_id, today),
    )


def _lets_in(db: Session, tenant_id: UUID, person_id: UUID) -> bool:
    today = datetime.now(company_zone(db, tenant_id)).date()
    asked = or_(_does_work(person_id, today), ticked(person_id).exists())
    return bool(db.scalar(select(asked)))


def _installer_records(person_id: UUID, today: date) -> Any:
    """Their own name while they do work, the contractors let in that they
    belong to, and those contractors' people who never worked for another one,
    for themselves or as our employee. With the visit setting "own",
    colleagues' visits are not among them."""
    theirs = firms(person_id, today)
    return select(Party.id).where(
        or_(
            and_(Party.id == person_id, _does_work(person_id, today)),
            Party.id.in_(theirs),
            and_(
                Party.id.in_(only_people_of(theirs)),
                # ever ours, in any standing: their visits may have been ours
                ~exists().where(Employee.party_id == Party.id),
                # with the visit setting "own", colleagues' visits are not
                ~exists().where(
                    DomainSetting.tenant_id == Party.tenant_id,
                    DomainSetting.domain == "work_orders",
                    DomainSetting.key == "installers_see",
                    DomainSetting.value_text == "own",
                    DomainSetting.is_active.is_(True),
                ),
            ),
        )
    )


def install() -> None:
    install_accounts(
        {
            **portal_accounts(),
            INSTALLER: _installer_records,
        },
        # a contract runs by the company's days, here as at the door
        dated=(INSTALLER,),
    )
    # asked on every request: a contract ended or a person taken off ends it
    let_in_by(INSTALLER, _lets_in)
    # Outside sign-in for staff, through the integrator's own connection.
    install_sign_in_providers({"staff": ConnectedProviders()})


__all__ = ["authentication_profiles", "install", "modules", "web_facets"]

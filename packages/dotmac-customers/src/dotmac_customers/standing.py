"""What still stands against a customer before their account is closed.

Each module names its own by contributing to ``customers.still_stands``,
without importing this module:

    Partner(code, target)  where target has
      label: str                what these are, in words
      right: str                who may see them one by one
      level: SettingSpec[str]   "nothing", "warn" or "block"
      money: bool (optional)    money, so it also keeps a person from retiring
      open_in(db, tenant_id, account_id)
                                -> [(words, record kind or "", record id or "")]

It is the shape of ``accounting.month_open_items``, with an account in place of
a period. The customer's page lists them with links, the preview of "Close" says
how many there are, and "Close" refuses while a kind set to block has any. A
module that is not loaded says nothing; one that cannot answer stops the close.

A second question stands before an account nobody used is closed by a job
(``close_unused``): did it ever have anything? Each module that knows customers
answers, through ``ever_in(db, tenant_id, account_id)`` of its entry above or,
where it has nothing that "stands", an entry of ``customers.ever_had``
(``label`` and ``ever_in``; ``Named`` is the usual one). Only a plain "no"
lets the account go: an entry that can't say, a fault and a list that can't be
read all keep it open.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel import standing as kernel
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.records import Entry
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)
from dotmac_kernel.standing import WARN, Standing
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_customers import pays_for
from dotmac_customers.contracts import PARTY_SYSTEM, PartyReferenceRole
from dotmac_customers.models import (
    CustomerAccount,
    CustomerPartyReference,
    PortalRole,
)
from dotmac_customers.pays_for import PaysFor

STANDING_POINT: Final = "customers.still_stands"
EVER_HAD_POINT: Final = "customers.ever_had"


class Named:
    """For ``customers.ever_had``: a row of any of these columns names the
    account, however long ago it ended. A column of text holds the id."""

    def __init__(self, label: str, *columns: Any) -> None:
        self.label = label
        self._columns = columns

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        for column in self._columns:
            text = column.type.python_type is str
            found = select(column).where(
                column.class_.tenant_id == tenant_id,
                column == (str(account_id) if text else account_id),
            )
            if db.scalar(found.limit(1)) is not None:
                return True
        return False


class _PaysFor:
    """An agreement to pay or be paid for, asked or ended."""

    label = "Paying for another customer, or being paid for"

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        found = select(PaysFor.id).where(
            PaysFor.tenant_id == tenant_id,
            or_(PaysFor.payer_id == account_id, PaysFor.customer_id == account_id),
        )
        return db.scalar(found.limit(1)) is not None


PORTAL_ROLES_LEVEL: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="close_portal_roles",
    value_type=SettingValueType.string,
    default=WARN,
    label="Portal access of others when a customer is closed",
    description="nothing, warn, or block: not closed while anyone still has it.",
    allowed={kernel.NOTHING, WARN, kernel.BLOCK},
)
PAYS_FOR_LEVEL: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="close_pays_for",
    value_type=SettingValueType.string,
    default=WARN,
    label="Agreements on paying for others when a customer is closed",
    description="nothing, warn, or block: not closed while one stands.",
    allowed={kernel.NOTHING, WARN, kernel.BLOCK},
)
register_specs([PORTAL_ROLES_LEVEL, PAYS_FOR_LEVEL])


class _PortalRoles:
    label = "People with portal access; closing ends it"
    right = "customers.portal_role.read"
    level = PORTAL_ROLES_LEVEL
    step = 90

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        found = select(PortalRole.id).where(
            PortalRole.tenant_id == tenant_id, PortalRole.account_id == account_id
        )
        return db.scalar(found.limit(1)) is not None

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        rows = db.execute(
            select(PortalRole.id, PortalRole.role, Party.display_name)
            .join(
                Party,
                (Party.tenant_id == PortalRole.tenant_id)
                & (Party.id == PortalRole.person_party_id),
            )
            .where(
                PortalRole.tenant_id == tenant_id,
                PortalRole.account_id == account_id,
                PortalRole.status == "active",
            )
            .order_by(Party.display_name, PortalRole.id)
        )
        return [
            (f"{name}: {role}", "portal_role", str(row)) for row, role, name in rows
        ]


def _sources() -> list[tuple[str, Any]]:
    """In the order a customer who leaves is seen to: a source's ``step`` (50
    where it says none). Closing the account ends the portal access, last."""
    try:
        found: Any = active_contributions(STANDING_POINT)
    except ContributionError:
        found = ()
    sources = [
        ("customers_portal_roles", _PortalRoles()),
        ("customers_pays_for", pays_for.Standing(PAYS_FOR_LEVEL)),
        *((x.target.code, kernel.source_of(STANDING_POINT, x)) for x in found),
    ]
    return sorted(sources, key=lambda one: getattr(one[1], "step", 50))


def standing(db: Session, tenant_id: UUID, account_id: UUID) -> list[Standing]:
    """Every kind with something open, less those set to "nothing"."""
    return kernel.standing(db, tenant_id, _sources(), account_id)


def depends_on(db: Session, tenant_id: UUID, account_id: UUID) -> list[str]:
    """What hangs on the account, by every source and whatever its level is set
    to: for a step nobody looks over first, such as the undo of an import."""
    return [
        source.label
        for _, source in _sources()
        if source.open_in(db, tenant_id, account_id)
    ]


def money_of_party(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    """For ``party.retiring``: the money still standing on any account of
    theirs, closed ones too, whatever the settings for closing say."""
    held = select(CustomerPartyReference.account_id).where(
        CustomerPartyReference.tenant_id == tenant_id,
        CustomerPartyReference.party_system == PARTY_SYSTEM,
        CustomerPartyReference.party_reference == str(party_id),
        CustomerPartyReference.role == PartyReferenceRole.ACCOUNT_HOLDER,
    )
    accounts = db.scalars(
        select(CustomerAccount.id).where(
            CustomerAccount.tenant_id == tenant_id,
            or_(CustomerAccount.party_id == party_id, CustomerAccount.id.in_(held)),
        )
    ).all()
    found = []
    for _, source in _sources():
        if not getattr(source, "money", False):
            continue
        if count := sum(len(source.open_in(db, tenant_id, a)) for a in accounts):
            found.append(f"{source.label} ({count})")
    return found


def why_not(db: Session, tenant_id: UUID, account_id: UUID) -> str | None:
    """The kinds that are set to stop the close and have something open."""
    return kernel.why_not(standing(db, tenant_id, account_id), "Still standing")


def _ever_sources() -> list[tuple[str, Any]]:
    """Everybody who is asked. A list that can't be read raises: unlike the
    customer's page, a close by a job must not go on without it."""
    asked = [
        (x.target.code, kernel.source_of(point, x))
        for point in (STANDING_POINT, EVER_HAD_POINT)
        for x in active_contributions(point)
    ]
    return [
        ("customers_portal_roles", _PortalRoles()),
        ("customers_pays_for", _PaysFor()),
        *asked,
    ]


def ever_had(db: Session, tenant_id: UUID, account_id: UUID) -> str | None:
    """The first kind of thing this account ever had, open or long ended; None:
    every one asked said no."""
    for _code, source in _ever_sources():
        ever = getattr(source, "ever_in", None)
        had = None if ever is None else ever(db, tenant_id, account_id)
        if had is None:
            return f"{source.label} (it can't be told)"
        if had is not False:
            return str(source.label)
    return None


def section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """On the customer's page while the account is open. Who may not see a
    kind's records sees how many there are."""
    account = ctx.db.get(CustomerAccount, UUID(str(record_id)))
    if (
        account is None
        or account.tenant_id != ctx.tenant_id
        or not ctx.can("customers.read")
        or str(getattr(account.status, "value", account.status)) == "closed"
    ):
        return []
    found = standing(ctx.db, ctx.tenant_id, account.id)
    return kernel.entries(
        found, ctx.can, ctx.now, limit=limit, offset=offset, labelled=True
    )


__all__ = [
    "EVER_HAD_POINT",
    "PORTAL_ROLES_LEVEL",
    "STANDING_POINT",
    "Named",
    "ever_had",
    "depends_on",
    "money_of_party",
    "section",
    "standing",
    "why_not",
]

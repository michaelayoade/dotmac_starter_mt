"""Customers chosen in a list become a campaign's people.

Offered only where campaigns is composed (``needs_module``); what campaigns does
with them is asked of the single point ``customers.campaigns``. Sending, consent
and the kind of message are the campaign's; there is no second road.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import partner
from dotmac_kernel.lists import (
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    ListContext,
)
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_customers.models import CustomerAccount
from dotmac_customers.offline import CustomerOffline
from dotmac_customers.points import CAMPAIGNS_POINT
from dotmac_customers.presentation import CUSTOMER_KIND
from dotmac_customers.risk import CustomerRisk

_NOT_ONE: Final = T(
    "customers.message.no_person", "This customer has nobody to write to"
)
_REFUSED: Final = T(
    "customers.message.refused",
    "Not added: the campaign can't take them, or they have no address for it",
)


def _choose(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    """One chosen customer; the list runs this for each of the selection."""
    account_id = UUID(str(record_id))
    party = None
    if ctx.can("customers.read"):
        account = ctx.db.get(CustomerAccount, account_id)
        if account is not None and account.tenant_id == ctx.tenant_id:
            party = account.party_id
    if party is None:
        raise ActionRefused(_NOT_ONE)
    campaign_id = UUID(str(values.get("campaign")))
    road = partner(CAMPAIGNS_POINT)
    if road is None:
        raise ActionRefused(_REFUSED)
    try:
        road.add(ctx, campaign_id, party, account_id)
    except ActionRefused:
        raise ActionRefused(_REFUSED) from None


MESSAGE: Final = ActionSpec(
    "message",
    T("customers.action.message", "Message"),
    "campaigns.campaign.choose",
    _choose,
    fields=(
        ActionField(
            "campaign",
            T("customers.field.campaign", "Campaign"),
            "record",
            record="campaign",
            required=True,
        ),
    ),
    bulk=True,
    confirm=T(
        "customers.action.message.effect", "Add the chosen customers to the campaign?"
    ),
    how=ActionKind.CHANGE,
    refusals=(_NOT_ONE, _REFUSED),
    needs_module="campaigns",
)


def campaigns_of(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """The campaigns this customer was made one of the people of, newest first."""
    account = ctx.db.get(CustomerAccount, UUID(str(record_id)))
    if (
        account is None
        or account.tenant_id != ctx.tenant_id
        or account.party_id is None
        or not ctx.can("campaigns.campaign.read")
    ):
        return []
    road = partner(CAMPAIGNS_POINT)
    if road is None:
        return []
    return road.of(ctx, account.party_id, limit, offset)


CAMPAIGNS_SECTION: Final = EntriesSection(
    "campaigns",
    T("customers.record.campaigns", "Campaigns"),
    campaigns_of,
    read="campaigns.campaign.read",
    needs_module="campaigns",
)


def _by_row(model: Any) -> Any:
    """Ticked rows of a list about customers: each row's own customer."""

    def run(
        ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
    ) -> None:
        row = ctx.db.get(model, UUID(str(record_id)))
        right = getattr(row, "right_code", None)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ActionRefused(_NOT_ONE)
        if right is not None and not ctx.can(right):
            raise ActionRefused(_NOT_ONE)
        _choose(ctx, str(row.account_id), values, expected)

    return run


#: The at-risk and offline lists message ticked rows by the same road.
_ROWS: Final = {
    "customers.risk": replace(MESSAGE, command=_by_row(CustomerRisk)),
    "customers.offline": replace(MESSAGE, command=_by_row(CustomerOffline)),
}


def offered(lists: Any, records: Any, customers_list: Any) -> tuple[Any, Any]:
    """``(lists, records)`` with the action on the three lists and the section on
    the customer's page."""
    return (
        tuple(
            replace(spec, actions=(*spec.actions, MESSAGE))
            if spec is customers_list
            else replace(spec, actions=(*spec.actions, _ROWS[spec.code]))
            if spec.code in _ROWS
            else spec
            for spec in lists
        ),
        tuple(
            replace(spec, sections=(*spec.sections, CAMPAIGNS_SECTION))
            if spec.kind == CUSTOMER_KIND
            else spec
            for spec in records
        ),
    )

"""Staff make the customer a reseller asked for, from the request: the boxes
filled from it, likely doubles shown first, and bound to that reseller. A
reseller never creates or changes a customer."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_customers import (
    AddressValues,
    Conflict,
    OpenCompanyAccount,
    OpenPersonAccount,
    add_address,
    open_customer,
    points,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.models import PartyType
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import (
    PartyInvariantError,
    PossibleDouble,
    Reach,
    find_doubles,
)

from dotmac_reseller_management import service
from dotmac_reseller_management.contracts import BindCustomerAccount
from dotmac_reseller_management.models import RequestKind, ResellerRequest

__all__ = ["MAKE_CUSTOMER"]

_RIGHTS: Final = (
    "reseller_management.request.change",
    "reseller_management.customer.change",
    "customers.manage",
)
_NOT_NEW: Final = T(
    "reseller_management.make_customer.not_new",
    "This request has a customer already, or asks for none",
)
_NAME: Final = T(
    "reseller_management.make_customer.name", "Give a company, or both names"
)
_DOUBLE: Final = T(
    "reseller_management.make_customer.double",
    "This may already be a customer. Tick 'Somebody else' to make it anyway",
)
_AREA: Final = T(
    "reseller_management.make_customer.area",
    "Choose the area and what the address is for, or clear the street",
)
_REFUSED: Final = T(
    "reseller_management.make_customer.refused", "The customer could not be made"
)


def _uses(ctx: ListContext) -> list[tuple[str, str]]:
    return sorted(
        (code, use.label)  # type: ignore[attr-defined]
        for code, use in points.by_code(points.ADDRESS_USES_POINT).items()
    )


def _request(ctx: ListContext, record_id: Any) -> ResellerRequest:
    row = ctx.db.get(ResellerRequest, UUID(str(record_id)))
    if ctx.audience != "staff" or row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_NEW)
    return row


def _opening(ctx: ListContext, record_id: str) -> Mapping[str, Any]:
    """The boxes as the request fills them, and who already looks like this."""
    row = _request(ctx, record_id)
    name = (row.contact_name or "").split()
    first, last = " ".join(name[:-1]), name[-1] if name else ""
    reach = tuple(
        Reach(channel, value)
        for channel, value in (
            ("phone", row.contact_phone),
            ("email", row.contact_email),
        )
        if value
    )
    found = find_doubles(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        can=ctx.can,
        kind=PartyType.person,
        name=row.contact_name or "",
        reach=reach,
    )
    uses = sorted(points.by_code(points.ADDRESS_USES_POINT))
    return {
        "address_use": uses[0] if row.address and uses else "",
        "address_area": "",
        "address_street": row.address or "",
        "address_house_number": "",
        "looks_like": "\n".join(shown for _, shown in found),
        "company": "",
        "first_name": first,
        "last_name": last,
        "phone": row.contact_phone or "",
        "email": row.contact_email or "",
        "confirmed_new": False,
    }


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _request(ctx, record_id)
    if (
        row.customer_account_ref
        or row.asks_for != RequestKind.NEW
        or row.status in ("rejected", "ended")
    ):
        raise ActionRefused(_NOT_NEW)

    def given(name: str) -> str:
        return str(values.get(name) or "").strip()

    said: dict[str, Any] = {
        "notes": f"Reseller request {row.number}. Address given: {row.address or '-'}",
        "confirmed_new": bool(values.get("confirmed_new")),
        "phone": given("phone"),
        "email": given("email"),
    }
    if given("company"):
        command: Any = OpenCompanyAccount(name=given("company"), **said)
    elif given("first_name") and given("last_name"):
        command = OpenPersonAccount(given("first_name"), given("last_name"), **said)
    else:
        raise ActionRefused(_NAME)
    scope = TenantScope(ctx.tenant_id)
    address = None
    if given("address_street"):
        try:
            area = UUID(given("address_area"))
        except ValueError:
            raise ActionRefused(_AREA) from None
        if not given("address_use"):
            raise ActionRefused(_AREA)
        address = AddressValues(
            area,
            given("address_street"),
            house_number=given("address_house_number") or None,
        )
    try:
        made = open_customer(
            ctx.db,
            scope=scope,
            actor_party_id=ctx.actor.id,
            command=command,
            can=ctx.can,
        )
        if address is not None:
            add_address(
                ctx.db,
                scope=scope,
                actor=ctx.actor.id,
                account_id=made.account.id,
                use_code=given("address_use"),
                values=address,
            )
        service.bind_customer_account(
            ctx.db,
            scope=scope,
            command=BindCustomerAccount(
                row.account_id, str(made.account.id), f"staff:{ctx.actor_id}"
            ),
            recorded_at=ctx.now,
        )
    except PossibleDouble:
        raise ActionRefused(_DOUBLE) from None
    except (PartyInvariantError, Conflict, service.Conflict, service.NotFound):
        raise ActionRefused(_REFUSED) from None
    row.customer_account_ref = str(made.account.id)
    ctx.db.flush()


MAKE_CUSTOMER: Final = record_action(
    "make_customer",
    T("reseller_management.request.make_customer", "Make the customer"),
    _RIGHTS,
    _make,
    ask=(
        ActionField(
            "looks_like",
            T("reseller_management.make_customer.looks_like", "Looks like these"),
            "textarea",
        ),
        ActionField(
            "company",
            T("reseller_management.make_customer.company", "Company, if it is one"),
        ),
        ActionField(
            "first_name",
            T("reseller_management.make_customer.first_name", "First name"),
        ),
        ActionField(
            "last_name", T("reseller_management.make_customer.last_name", "Last name")
        ),
        ActionField("phone", T("reseller_management.make_customer.phone", "Phone")),
        ActionField("email", T("reseller_management.make_customer.email", "E-mail")),
        ActionField(
            "address_use",
            T("reseller_management.make_customer.address_use", "Address is for"),
            "select",
            options=_uses,
        ),
        ActionField(
            "address_area",
            T("reseller_management.make_customer.address_area", "Area"),
            "record",
            record="place",
        ),
        ActionField(
            "address_street",
            T("reseller_management.make_customer.address_street", "Street"),
        ),
        ActionField(
            "address_house_number",
            T("reseller_management.make_customer.house_number", "House number"),
        ),
        ActionField(
            "confirmed_new",
            T("reseller_management.make_customer.new", "Somebody else"),
            "checkbox",
        ),
    ),
    now=_opening,
    refusals=(_NOT_NEW, _NAME, _DOUBLE, _AREA, _REFUSED),
)

"""The reference assembly plus every module that can be loaded."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import dotmac_brand_profiles
from dotmac_ai_operations.carrier import install_carrier as install_model_carrier
from dotmac_fx_policy.books import BOOK
from dotmac_inbox import (
    customer_link,
    escalation_link,
    ticket_link,
)
from dotmac_inbox_operations import department_link
from dotmac_integration.device_carrier import IntegratorCarrier
from dotmac_inventory.intake import STOCK_INTAKE
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.permission_provisioning import (
    RoleDefinition,
    RoleGrant,
    RoleGrantProfile,
)
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.rates import bind_rate_book
from dotmac_money_flows.jobs import bind_settle_ports
from dotmac_money_flows.provider_money import standard_settle_ports
from dotmac_reseller_management.notices import (
    module_with_notices as resellers_with_notices,
)
from dotmac_sales.follow_ups import module_with_follow_ups as sales_with_follow_ups
from dotmac_subscriptions.public_sheet import PUBLIC_PATHS as PLAN_SHEET_PATHS
from dotmac_support_flows import standard as ticket_flows
from dotmac_template_studio import OwnAddressTestMessage, configure_test_send
from dotmac_ticketing.screens import standard as ticket_standard
from dotmac_ticketing.screens.notices import (
    module_with_notices as ticketing_with_notices,
)
from sqlalchemy.orm import Session

from app.assembly import assembly as reference
from app.example import (
    bank_lines,
    issued,
    portal,
    service_wiring,
    time_billing,
    timers,
    visits,
)
from app.example.buying import install as install_buying
from app.example.buying import module as example_buying
from app.example.capabilities import install as install_capability_contracts
from app.example.devices import install as install_devices
from app.example.modules import MODULES, TENANT_ONLY, staff_workspace_fed
from app.example.pages import module as example_pages
from app.example.pay_back_ports import install as install_pay_back
from app.example.pay_back_ports import module as example_pay_back
from app.example.questionnaires import install as install_questionnaires
from app.example.radius import install as install_radius
from app.example.radius import module as example_radius


def send_own_test(db: Session, message: OwnAddressTestMessage) -> None:
    create_dispatch(
        db,
        message.tenant_id,
        idempotency_key=f"template-test:{uuid4()}",
        on_conflict="raise_if_different",
        channel=message.channel,
        category="test",
        address=message.recipient_email,
        template_provenance=f"template_studio:{message.template_slug}",
        subject=message.subject,
        text=message.text,
        html=message.html,
    )


portal.install()
issued.install()
install_devices()
# the company's rate book, for every road that books in another currency
bind_rate_book(BOOK)
install_model_carrier(IntegratorCarrier())
install_radius()
install_questionnaires()
visits.install()
service_wiring.install()
# One timer behind the modules' timer ports.
timers.install()
bank_lines.install()
install_pay_back()
bind_settle_ports(standard_settle_ports())
# The inbox's hooks: customers' names and senders, tickets, the portal's reply.
customer_link.install()
ticket_standard.install()  # tickets work with or without the inbox
ticket_link.install()
department_link.install()
escalation_link.install()
# A test of one's own message goes to oneself, by the messages road.
configure_test_send(send_own_test)
ticket_flows.install()  # after the ticket ports: deadlines, escalations, ratings


# Receipts move stock and purchasing and supplier bills know each other.
install_buying(STOCK_INTAKE)

# The reference composes some of the loaded modules already.
_extra = [m for m in MODULES if m not in reference.modules]
# ticketing with the message to a person named on a ticket
_swapped = {
    "ticketing": ticketing_with_notices,
    "sales": sales_with_follow_ups,
    "reseller_management": resellers_with_notices,
    # fed with another application's staff (app.example.modules)
    "staff_workspace": staff_workspace_fed,
}
_modules = [
    # ... and customers, whose list hands its selection to a campaign
    *(_swapped.get(getattr(m, "code", ""), m) for m in reference.modules),
    *(_swapped.get(getattr(m, "code", ""), m) for m in _extra),
    example_pages,
    example_buying,
    issued.module,
    example_radius,
    service_wiring.module,
    time_billing.module,
    example_pay_back,
    *portal.modules,
]
# what those modules ask of the outside world
install_capability_contracts(_modules)

# What the reference grants, and what each added module says its own rights are
# for (`default_roles`). Nothing is granted that neither of them says.
_grants = {
    (grant.role_code, grant.permission_code)
    for profile in reference.role_grant_profiles
    for grant in profile.grants
} | {
    (role, permission.code)
    for module in (*MODULES, example_pages)
    for permission in module.permissions
    for role in permission.default_roles
}
_known = {role.code for role in reference.role_definitions}
_new_roles = sorted({role for role, _ in _grants} - _known)

assembly = replace(
    reference,
    migration_config=Path(__file__).with_name("alembic.ini"),
    name="example_company",
    web_facets=(*reference.web_facets, *portal.web_facets),
    authentication_profiles=(
        *reference.authentication_profiles,
        *portal.authentication_profiles,
    ),
    modules=_modules,
    public_route_paths=reference.public_route_paths | PLAN_SHEET_PATHS,
    role_definitions=(
        *reference.role_definitions,
        *(RoleDefinition(code) for code in _new_roles),
    ),
    role_grant_profiles=(
        RoleGrantProfile(
            code="example.company",
            version=1,
            grants=tuple(RoleGrant(*pair) for pair in sorted(_grants)),
        ),
    ),
    module_planes=(
        *reference.module_planes,
        *(
            ModulePlaneSelection(module=code, planes=(ModulePlane.TENANT,))
            for code in TENANT_ONLY
        ),
        # its released steps always make the platform tables; they stay empty here
        ModulePlaneSelection(
            module="commercial_agreements",
            planes=(ModulePlane.TENANT, ModulePlane.PLATFORM),
        ),
    ),
    branding=dotmac_brand_profiles.brand_source(
        product_defaults=dotmac_brand_profiles.BrandDefaults(
            display_name="Example Company",
            tagline="Every module, made-up company",
        )
    ),
)

__all__ = ["assembly"]

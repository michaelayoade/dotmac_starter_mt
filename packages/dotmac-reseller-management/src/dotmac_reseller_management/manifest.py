"""Installable declaration for the tenant reseller owner."""

from dotmac_customers import (
    EVER_HAD_POINT,
    Named,
)
from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    ROLE_RIGHTS_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.web_surfaces import RESELLER, LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_reseller_management.definitions import (
    ACCOUNT,
    CUSTOMER_LINK,
    MEMBER,
    REQUEST,
)
from dotmac_reseller_management.models import (
    TABLES,
    ResellerCustomerAccountBinding,
    ResellerRequest,
)
from dotmac_reseller_management.service import COVERAGE_POINT, portal_reach


def _related(key: str, label: str, of: str, to: object, by: str) -> RelationSpec:
    return RelationSpec(
        key=key,
        label=LocalizedText(f"reseller_management.relation.{key}", label),
        of=of,
        list_code=to.kind.declared.spec.code,  # type: ignore[attr-defined]
        filter=by,
    )


module = module_manifest(
    ACCOUNT,
    CUSTOMER_LINK,
    MEMBER,
    REQUEST,
    links=(
        LinkRef(
            "dotmac_reseller_management.campaign_dates_link:module",
            ("reseller_management", "customers", "party"),
        ),
        LinkRef(
            "dotmac_reseller_management.month_link:module",
            ("reseller_management", "sales", "billing"),
        ),
        LinkRef(
            "dotmac_reseller_management.sales_link:module",
            ("reseller_management", "sales"),
        ),
    ),
    audit_actions=(
        "reseller_management.customer.brought",
        "reseller_management.customer.brought_kept",
        "reseller_management.member.let_in",
    ),
    dependencies=("customers", "party"),
    permissions=(
        PermissionSpec(
            "reseller_management.member.sign_in",
            "Give a reseller's person a sign-in to the reseller portal.",
            default_roles=("admin",),
            sensitive=True,
        ),
    ),
    words=audit_words({"reseller_management.member.let_in": "Person let in"}),
    # What a reseller's person reaches in the portal.
    contributions=(
        Contribution(
            EVER_HAD_POINT,
            Partner(
                "reseller_management.links",
                Named(
                    "A reseller's link",
                    ResellerCustomerAccountBinding.customer_id,
                    ResellerCustomerAccountBinding.customer_account_ref,
                    ResellerRequest.customer_account_ref,
                ),
            ),
        ),
        Contribution(
            "customers.portal_accounts",
            Partner("reseller_management.reseller", (RESELLER, portal_reach)),
        ),
    ),
    # Said here once: what a reseller and a customer show of each other.
    relations=(
        _related("customers", "Customers", "reseller", CUSTOMER_LINK, "account_id"),
        _related("members", "Members", "reseller", MEMBER, "account_id"),
        _related("requests", "Requests", "reseller", REQUEST, "account_id"),
        _related("reseller", "Reseller", "customer", CUSTOMER_LINK, "customer_id"),
    ),
    code="reseller_management",
    version="0.1.0a1",
    core=False,
    short_code="reseller",
    migration_prefix="rm",
    migration_branch="reseller_management",
    tables=TABLES,
    outbox_event_types=("reseller.account.status-changed.v1",),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        ROLE_RIGHTS_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
    extension_points=(
        ExtensionPoint(
            COVERAGE_POINT,
            Partner,
            asks=(
                Ask("answer", when="save", shown="asker:reseller_management.request"),
            ),
        ),
    ),
)

__all__ = ["module"]

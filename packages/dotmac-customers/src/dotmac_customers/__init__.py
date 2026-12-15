"""Tenant customer-account owner."""

from dotmac_customers.contracts import (
    AccountStatus,
    Conflict,
    CreateCustomerAccount,
    CustomerError,
    LinkPartyReference,
    NotFound,
    PartyReferenceRole,
    SetCustomerProfile,
)
from dotmac_customers.manifest import module
from dotmac_customers.migrations import versions_dir
from dotmac_customers.models import (
    CustomerAccount,
    CustomerPartyReference,
    CustomerProfile,
)
from dotmac_customers.service import (
    create_account,
    ensure_party_account_holder,
    get_account,
    get_account_by_party_reference,
    link_party_reference,
    rename_account,
    set_profile,
    transition_account,
)

__version__ = "0.1.0a2+dev"

__all__ = [
    "AccountStatus",
    "Conflict",
    "CreateCustomerAccount",
    "CustomerAccount",
    "CustomerError",
    "CustomerPartyReference",
    "CustomerProfile",
    "LinkPartyReference",
    "NotFound",
    "PartyReferenceRole",
    "SetCustomerProfile",
    "__version__",
    "create_account",
    "ensure_party_account_holder",
    "get_account",
    "get_account_by_party_reference",
    "link_party_reference",
    "module",
    "rename_account",
    "set_profile",
    "transition_account",
    "versions_dir",
]

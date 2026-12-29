"""Public typed surface for ``dotmac-reseller-management``."""

from dotmac_reseller_management.contracts import (
    BindCustomerAccount,
    BindMember,
    ChangeStatus,
    ContractError,
    CreateResellerAccount,
    PublishAuthority,
    SetParent,
)
from dotmac_reseller_management.manifest import module
from dotmac_reseller_management.migrations import versions_dir
from dotmac_reseller_management.service import (
    Conflict,
    InvalidTransition,
    NotFound,
    ResellerManagementError,
    bind_customer_account,
    bind_member,
    create_account,
    customers_of_member,
    end_customer_binding,
    end_member_binding,
    publish_authority,
    require_own_customer,
    send_request,
    set_parent,
    transition_account,
)

__version__ = "0.1.0a1"

__all__ = [
    "BindCustomerAccount",
    "BindMember",
    "ChangeStatus",
    "Conflict",
    "ContractError",
    "CreateResellerAccount",
    "InvalidTransition",
    "NotFound",
    "PublishAuthority",
    "ResellerManagementError",
    "SetParent",
    "__version__",
    "bind_customer_account",
    "bind_member",
    "create_account",
    "end_customer_binding",
    "end_member_binding",
    "send_request",
    "customers_of_member",
    "require_own_customer",
    "module",
    "publish_authority",
    "set_parent",
    "transition_account",
    "versions_dir",
]

"""What another module needs to have a key to a customer.

A module says ``link_outside("customers", "customer", ...,
prerequisite="customer_catalog.v1")``: its column holds the account's ``id``
and its key is ``(tenant_id, column)`` to
``mod_customers.customer_accounts (tenant_id, id)``. The application binds
``customer_catalog.v1`` to ``cu_0005_party_contacts_addresses``.
"""

from __future__ import annotations

from typing import Final

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import register_verifier
from dotmac_kernel.prerequisites import PrerequisiteSpec, register_prerequisites
from sqlalchemy.engine import Connection

CUSTOMER_CATALOG_V1: Final = PrerequisiteSpec(
    name="customer_catalog.v1",
    summary=(
        "mod_customers.customer_accounts with id and tenant_id and a unique "
        "identity on (tenant_id, id), under forced row-level security."
    ),
    owner="customers",
)


def verify_customer_catalog(bind: Connection) -> None:
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    keys = (
        inspector.get_unique_constraints("customer_accounts", schema="mod_customers")
        if inspector.has_table("customer_accounts", schema="mod_customers")
        else []
    )
    if not any(k["column_names"] == ["tenant_id", "id"] for k in keys):
        raise RuntimeError(
            "customer_catalog.v1: mod_customers.customer_accounts has no unique "
            "identity on (tenant_id, id)"
        )


register_prerequisites([CUSTOMER_CATALOG_V1])
register_verifier(CUSTOMER_CATALOG_V1.name, verify_customer_catalog)

__all__ = ["CUSTOMER_CATALOG_V1", "verify_customer_catalog"]

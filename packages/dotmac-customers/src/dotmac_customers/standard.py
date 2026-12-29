"""The ports where an application installs none (``ports.current_ports``).

Customer numbers come from a series on the numbering page, so numbering is
composed; an application with its own numbers or relations installs its own
``CustomerPorts`` instead.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.record_numbers import give_one, needs_numbers, series_rule
from dotmac_party import ContactReader
from dotmac_ui.entities import EntityTable

from dotmac_customers.models import CustomerAccount
from dotmac_customers.ports import CustomerPorts, current_ports
from dotmac_customers.presentation import CUSTOMER_KIND_SPEC

__all__ = ["STANDARD_PORTS"]

_RULE: Final = series_rule(
    "Customer number", series="customers.account_number", prefix="C-"
)


def _number(db: Any, scope: TenantScope, _key: str) -> str:
    # asked inside the save that makes the account, after its person exists
    return give_one(
        db,
        scope.tenant_id,
        CustomerAccount.__table__.c.account_number,
        _RULE,
        uuid4(),
    )


STANDARD_PORTS: Final = CustomerPorts(
    entities=EntityTable([CUSTOMER_KIND_SPEC]),
    next_number=_number,
    # Party's own: no contact is kept here
    contacts=ContactReader(),
    # other modules say their own on the record page
    relations=lambda _db, _scope, _account_id, _viewer: (),
)

# the start asks for Numbering unless the application gives its own numbers
needs_numbers("customers", lambda: current_ports().next_number is _number)

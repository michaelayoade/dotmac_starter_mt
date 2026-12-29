"""What can't be computed: the chosen triples, and the applications. One place.

A triple is chosen where three modules pass one thing on, so that no pair plays
it through.
"""

from __future__ import annotations

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.testing.compositions import Triple

from app.erp import blocks as erp_blocks

TRIPLES: tuple[Triple, ...] = (
    Triple(
        ("billing", "customers", "payments"),
        "a customer's money comes in and settles an invoice",
    ),
    Triple(("billing", "sales", "services"), "a sold order starts and is billed"),
    Triple(
        ("inventory", "payables", "procurement"),
        "what was ordered, received and billed by the supplier is matched",
    ),
    Triple(
        ("customers", "inbox", "ticketing"),
        "a customer's message becomes their ticket and is answered",
    ),
    Triple(
        ("inventory", "services", "work_orders"),
        "a visit uses stock and changes what the customer holds",
    ),
    Triple(("accounting", "payroll", "people"), "staff pay is booked"),
    Triple(
        ("billing", "collections", "subscriptions"),
        "a recurring charge goes unpaid and is chased",
    ),
    Triple(
        ("banking", "payables", "tax"),
        "a supplier is paid less the tax held back, and the bank line matches",
    ),
)

#: Name to why its set can't be made yet.
APPLICATIONS: dict[str, str] = {
    "sub": "comes later: Sub's own list of modules, after it adopts them",
    "third": "comes later: property management, after the wiring is decided",
}

# The small financial applications FC01 to FC12
# (impact/starter-small-finance-apps.md, table of section 1): the modules each
# one is said to need. What stays on is in every set and not named.
_INVOICING = (
    "billing",
    "customers",
    "document_rendering",
    "numbering",
    "tax",
    "template_studio",
)
_PROVIDERS = (*_INVOICING, "integration", "money_flows", "payments")
SMALL: dict[str, tuple[str, ...]] = {
    # no Tax: the "company charges VAT" switch answers
    "FC01-invoicing": tuple(c for c in _INVOICING if c != "tax"),
    "FC02-bookkeeping": ("accounting", "numbering"),
    "FC03-assets": ("assets", "numbering"),
    "FC04-expenses": ("approvals", "expenses", "numbering"),
    "FC05-supplier-bills": ("approvals", "numbering", "payables", "tax"),
    "FC06-payroll": ("payroll", "payroll_people", "people"),
    "FC07-subscriptions": ("customers", "numbering", "subscriptions"),
    "FC08-usage-pricing": (
        "customers",
        "numbering",
        "services",
        "usage",
        "usage_rating",
    ),
    "FC09-payments": _PROVIDERS,
    "FC10-accounting": (*_INVOICING, "accounting"),
    "FC11-collections": (*_INVOICING, "collections"),
}
SMALL["FC12-everything"] = tuple(sorted({c for codes in SMALL.values() for c in codes}))

_PAPERS = {"billing": "dotmac_billing.papers:module_with_papers"}
_ONLINE = {"money_flows": "dotmac_money_flows.provider_money:module_with_providers"}
_CHASING = {"collections": "dotmac_collections.chasing_screens:module_with_chasing"}
#: The variant of a module a set composes, where it isn't the one the whole
#: application composes by itself. Where nothing is named, that one is taken.
VARIANTS: dict[str, dict[str, str]] = {
    "M3-books": {"accounting": "dotmac_accounting.totals_flow:module_with_totals"},
    "FC01-invoicing": _PAPERS,
    # the plain module where the reference application takes a richer one, so
    # the table says no more than the set needs
    "FC03-assets": {"assets": "dotmac_assets.manifest:module"},
    "FC04-expenses": {
        "approvals": "dotmac_approvals.manifest:module",
        "expenses": "dotmac_expenses.manifest:module",
    },
    "FC05-supplier-bills": {
        "approvals": "dotmac_approvals.manifest:module",
        "banking": "dotmac_banking.manifest:module",
        "payables": "dotmac_payables.manifest:module",
    },
    "FC07-subscriptions": {
        "subscriptions": (
            "dotmac_subscriptions.charged_elsewhere:module_charged_elsewhere"
        )
    },
    "FC09-payments": {**_PAPERS, **_ONLINE},
    "FC10-accounting": _PAPERS,
    "FC11-collections": {**_PAPERS, **_CHASING},
    "FC12-everything": {**_PAPERS, **_CHASING},
}

#: The network set-ups that must load without the rest (Michael, 2026-12-27:
#: impact/starter-network-composability.md names them). Which modules each one
#: is, is read from that paper's goal and is to be confirmed.
_SUBSCRIBERS = ("billing", "customers", "subscriptions")
_NETWORK = ("integration", "network_control", "network_observability")
CONFIGURATIONS: dict[str, tuple[str, ...]] = {
    # transaction to books (milestone M3); its connector is a plugin, not a
    # module: ``tests/composition_books.py`` says whether it is installed
    "M3-books": ("accounting", "approvals", "integration", "numbering"),
    "enterprise-network": (
        *_NETWORK,
        "ipam",
        "network_inventory",
        "network_topology",
    ),
    "monitoring-only": ("network_observability",),
    "ip-addresses-only": ("ipam",),
    "fibre-company": ("fiber_plant",),
    "data-centre": (
        "ipam",
        "network_inventory",
        "network_observability",
        "network_topology",
    ),
    "router-management": ("integration", "network_control", "network_inventory"),
    "wireless-isp": (*_SUBSCRIBERS, *_NETWORK, "ipam", "network_access"),
    "fibre-isp": (
        *_SUBSCRIBERS,
        *_NETWORK,
        "fiber_plant",
        "ipam",
        "network_access",
        "pon_access",
    ),
    "managed-wifi": (*_NETWORK, "customers", "remote_access"),
    "operations-centre": (
        "network_assurance",
        "network_observability",
        "operational_escalations",
        "ticketing",
        "work_orders",
    ),
    "all-of-sub": (
        *_SUBSCRIBERS,
        *_NETWORK,
        "collections",
        "fiber_plant",
        "inventory",
        "ipam",
        "network_access",
        "network_assurance",
        "network_inventory",
        "network_topology",
        "payments",
        "pon_access",
        "remote_access",
        "sales",
        "services",
        "ticketing",
        "work_orders",
    ),
    **SMALL,
}

#: The staff application by itself (`app/staff`): a company, its staff, rights,
#: sign-in and history. The kernel and the design system are in every set.
CONFIGURATIONS["staff-administration"] = (
    "brand_profiles",
    "durable_timers",
    "files",
    "numbering",
    "party",
    "records",
    "settings_admin",
    "staff_workspace",
)

# The ERP (`app/erp`): the staff application and its blocks, each module in the
# form the ERP composes. Read from its own list, so a new block needs no line here.
_ERP = erp_blocks.added()
CONFIGURATIONS["erp"] = (
    *CONFIGURATIONS["staff-administration"],
    *(module.code for module in _ERP),
)
VARIANTS["erp"] = {
    value.code: f"{erp_blocks.__name__}:{name}"
    for name, value in vars(erp_blocks).items()
    if isinstance(value, ModuleManifest)
}

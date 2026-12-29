"""Posting definitions as a contract: what an application reads another's
financial facts by. Data only: no table, page, setting or manifest, and no
import of the kernel, an application or a module.

One file per owner of roles (``billing``), its role and key names said here at
the front door; ``DAILY_TOTAL_WORDS`` for the message and ``CATALOGUES``: every
owner with the function that gives its roles.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from dotmac_posting_contracts.billing import (
    ASSET_SALE,
    BILLING_OWNER,
    CASH,
    CATEGORY,
    CUSTOMER_CREDIT,
    DESTINATION,
    GL_TARGET_CLASS,
    ISSUE_DATE_KEY,
    LANE,
    NO_REVENUE_CLASS,
    NON_CASH_CREDIT_COST,
    OPENING_CLEARING,
    OPENING_VARIANCE_SUSPENSE,
    OPENING_VARIANCE_TARGET,
    OUTPUT_TAX_SETTLED,
    OUTPUT_TAX_UNSETTLED,
    PASSED_ON,
    PREPAID_FUNDING,
    PROVIDER_FEE,
    PROVIDER_LOSS,
    RECEIVABLE,
    REVENUE,
    REVENUE_CLASS,
    SALES_DISCOUNT,
    SOURCE,
    TAX_CODE_ID,
    TAX_EVIDENCE_MISMATCH,
    TO_BE_PAID_BACK,
    TREATMENT_CODE,
    UNKEYED_REASON,
    WITHHOLDING_RECEIVABLE,
)
from dotmac_posting_contracts.billing import (
    catalogue_data as _billing_roles,
)
from dotmac_posting_contracts.catalogue import (
    AccountClassName,
    CatalogueData,
    RoleData,
    TaxPhase,
)
from dotmac_posting_contracts.daily_total import (
    DAILY_TOTAL_WORDS,
    ROLE_PREFIX,
    DailyTotalMessage,
    DailyTotalSaid,
    SaidDocument,
    SaidLine,
    UnreadableTotal,
    read_daily_total,
    unknown_words,
)

__version__ = "0.1.0a1"

CATALOGUES: Final[Mapping[str, Callable[[], CatalogueData]]] = MappingProxyType(
    {BILLING_OWNER: _billing_roles}
)

__all__ = [
    "ASSET_SALE",
    "AccountClassName",
    "CatalogueData",
    "DailyTotalMessage",
    "DailyTotalSaid",
    "ROLE_PREFIX",
    "RoleData",
    "SaidDocument",
    "SaidLine",
    "TaxPhase",
    "UnreadableTotal",
    "read_daily_total",
    "unknown_words",
    "BILLING_OWNER",
    "CASH",
    "CATALOGUES",
    "CATEGORY",
    "CUSTOMER_CREDIT",
    "DAILY_TOTAL_WORDS",
    "DESTINATION",
    "GL_TARGET_CLASS",
    "ISSUE_DATE_KEY",
    "LANE",
    "NON_CASH_CREDIT_COST",
    "NO_REVENUE_CLASS",
    "OPENING_CLEARING",
    "OPENING_VARIANCE_SUSPENSE",
    "OPENING_VARIANCE_TARGET",
    "OUTPUT_TAX_SETTLED",
    "OUTPUT_TAX_UNSETTLED",
    "PASSED_ON",
    "PREPAID_FUNDING",
    "PROVIDER_FEE",
    "PROVIDER_LOSS",
    "RECEIVABLE",
    "REVENUE",
    "REVENUE_CLASS",
    "SALES_DISCOUNT",
    "SOURCE",
    "TAX_CODE_ID",
    "TAX_EVIDENCE_MISMATCH",
    "TO_BE_PAID_BACK",
    "TREATMENT_CODE",
    "UNKEYED_REASON",
    "WITHHOLDING_RECEIVABLE",
    "__version__",
]

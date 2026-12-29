"""The roles Billing's financial facts name: published DATA, no code of a module.

Billing states which economic roles a fact moves and under which structural
keys; it never names an account (ADR 0020 amendment 2026-12-07). Billing owns
what its roles mean; the accounting application reads them from
``catalogue_data()`` with or without Billing installed.

A released role never changes: not its keys, account classes, VAT mark or
meaning. Anything else is a new role under a new version, and none is removed.
``SINCE`` says which version a role came with and ``RELEASED`` keeps a
fingerprint of each released version (``released.changed``).

Design GAP-7 section 2.3. Role names and key names match the wire pattern
``^[a-z][a-z0-9_]{0,63}$`` of ``accounting.posting.consequence.v1``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from dotmac_posting_contracts.catalogue import (
    AccountClassName,
    CatalogueData,
    RoleData,
    TaxPhase,
)

BILLING_OWNER: Final = "billing"
CATALOGUE_VERSION: Final = "3"

# Roles.
RECEIVABLE: Final = "receivable"
CUSTOMER_CREDIT: Final = "customer_credit"
PREPAID_FUNDING: Final = "prepaid_funding"
REVENUE: Final = "revenue"
SALES_DISCOUNT: Final = "sales_discount"
OUTPUT_TAX_UNSETTLED: Final = "output_tax_unsettled"
OUTPUT_TAX_SETTLED: Final = "output_tax_settled"
WITHHOLDING_RECEIVABLE: Final = "withholding_receivable"
CASH: Final = "cash"
PROVIDER_FEE: Final = "provider_fee"
PROVIDER_LOSS: Final = "provider_loss"
TO_BE_PAID_BACK: Final = "to_be_paid_back"
PASSED_ON: Final = "passed_on"
NON_CASH_CREDIT_COST: Final = "non_cash_credit_cost"
OPENING_CLEARING: Final = "opening_clearing"
OPENING_VARIANCE_SUSPENSE: Final = "opening_variance_suspense"
OPENING_VARIANCE_TARGET: Final = "opening_variance_target"

#: A sold asset on an invoice: never the revenue of a class.
ASSET_SALE: Final = "asset_sale"

# Keys.
REVENUE_CLASS: Final = "revenue_class"
TAX_CODE_ID: Final = "tax_code_id"
TREATMENT_CODE: Final = "treatment_code"
ISSUE_DATE_KEY: Final = "document_issued_on"  # accounting's constant of the same value
DESTINATION: Final = "destination"
SOURCE: Final = "source"
CATEGORY: Final = "category"
LANE: Final = "lane"
GL_TARGET_CLASS: Final = "gl_target_class"

#: A structural placeholder lives under its OWN key name, never in the namespace of
#: a real value (``charge_component`` and ``treatment_code`` are free text): a
#: ``revenue_class`` or ``treatment_code`` wildcard cannot absorb it, and Finance
#: must map it explicitly. The value says why the real key is absent.
UNKEYED_REASON: Final = "unkeyed_reason"
NO_REVENUE_CLASS: Final = "no_revenue_class"
TAX_EVIDENCE_MISMATCH: Final = "tax_evidence_mismatch"

_TAX_KEYS: Final = (TAX_CODE_ID, TREATMENT_CODE, UNKEYED_REASON)
_REVENUE_KEYS: Final = (REVENUE_CLASS, UNKEYED_REASON)


def _role(
    role: str,
    classes: tuple[AccountClassName, ...],
    *,
    mapping: tuple[str, ...] = (),
    required: tuple[str, ...] = (),
    wildcard: bool = False,
    meaning: str,
    phase: TaxPhase | None = None,
) -> RoleData:
    return {
        "role": role,
        "mapping_keys": list(mapping),
        "required_keys": list(required),
        "allowed_classes": sorted(classes),
        "wildcard_allowed": wildcard,
        "meaning": meaning,
        "tax_phase": phase,
    }


def catalogue_data() -> CatalogueData:
    """The catalogue in the shape accounting's ``RoleCatalogue.from_data`` parses."""
    return {
        "owner": BILLING_OWNER,
        "version": CATALOGUE_VERSION,
        "roles": [
            _role(RECEIVABLE, ("ASSET",), meaning="receivable lane (AR control)"),
            _role(
                CUSTOMER_CREDIT,
                ("LIABILITY",),
                meaning="available_credit lane: prepayment / customer credit liability",
            ),
            _role(PREPAID_FUNDING, ("LIABILITY",), meaning="prepaid_funding lane"),
            _role(
                REVENUE,
                ("REVENUE",),
                mapping=_REVENUE_KEYS,
                wildcard=True,
                meaning="revenue per class (gross of line discounts)",
            ),
            _role(
                SALES_DISCOUNT,
                ("REVENUE",),
                mapping=_REVENUE_KEYS,
                wildcard=True,
                meaning="discount on the line; map to the revenue account to net it",
            ),
            _role(
                ASSET_SALE,
                ("ASSET", "LIABILITY"),
                meaning="sold asset, before tax: the account the asset module names",
            ),
            _role(
                OUTPUT_TAX_UNSETTLED,
                ("LIABILITY",),
                mapping=_TAX_KEYS,
                required=(ISSUE_DATE_KEY,),
                meaning="output tax on the unsettled part of a document",
                phase="deferred",
            ),
            _role(
                OUTPUT_TAX_SETTLED,
                ("LIABILITY",),
                mapping=_TAX_KEYS,
                required=(ISSUE_DATE_KEY,),
                meaning="output tax on the settled part of a document",
                phase="due",
            ),
            _role(
                WITHHOLDING_RECEIVABLE,
                ("ASSET",),
                mapping=(TAX_CODE_ID,),
                meaning=(
                    "tax deducted at source by the customer (WHT, agency stamp "
                    "duty); asset only, never a liability, never a wildcard"
                ),
            ),
            _role(
                CASH,
                ("ASSET",),
                mapping=(DESTINATION, SOURCE),
                wildcard=True,
                meaning="cash received or refunded: bank destination, else source",
            ),
            _role(
                PROVIDER_FEE,
                ("EXPENSE",),
                mapping=(SOURCE,),
                wildcard=True,
                meaning="what a payment provider kept of a payout, by provider",
            ),
            _role(
                PROVIDER_LOSS,
                ("EXPENSE",),
                mapping=(SOURCE,),
                wildcard=True,
                meaning="what a provider took beyond a payment's own: our loss",
            ),
            _role(
                TO_BE_PAID_BACK,
                ("LIABILITY",),
                meaning="credit a customer asked back, not yet sent to them",
            ),
            _role(
                PASSED_ON,
                ("LIABILITY",),
                meaning=(
                    "between a payer's payment and the customer it paid for; nil "
                    "after every step"
                ),
            ),
            _role(
                NON_CASH_CREDIT_COST,
                ("EXPENSE", "REVENUE"),
                mapping=(CATEGORY,),
                wildcard=True,
                meaning="cost or contra-revenue of a promotional credit",
            ),
            _role(
                OPENING_CLEARING,
                ("ANY",),
                mapping=(LANE,),
                wildcard=True,
                meaning="counterpart of opening items (clearing form)",
            ),
            _role(
                OPENING_VARIANCE_SUSPENSE,
                ("ANY",),
                mapping=(LANE,),
                wildcard=False,
                meaning=(
                    "the account that holds an unrecognised opening variance for "
                    "this lane: the suspense account under clearing, the lane's own "
                    "control account under carried"
                ),
            ),
            _role(
                OPENING_VARIANCE_TARGET,
                ("EXPENSE", "REVENUE", "LIABILITY"),
                mapping=(GL_TARGET_CLASS,),
                meaning="recognised opening variance target",
            ),
        ],
    }


#: The version each role came with. Not part of what ``from_data`` reads.
SINCE: Final[Mapping[str, str]] = MappingProxyType(
    {
        RECEIVABLE: "2",
        CUSTOMER_CREDIT: "2",
        PREPAID_FUNDING: "2",
        REVENUE: "2",
        SALES_DISCOUNT: "2",
        ASSET_SALE: "2",
        OUTPUT_TAX_UNSETTLED: "2",
        OUTPUT_TAX_SETTLED: "2",
        WITHHOLDING_RECEIVABLE: "2",
        CASH: "2",
        PROVIDER_FEE: "2",
        PROVIDER_LOSS: "3",
        TO_BE_PAID_BACK: "2",
        PASSED_ON: "2",
        NON_CASH_CREDIT_COST: "2",
        OPENING_CLEARING: "2",
        OPENING_VARIANCE_SUSPENSE: "2",
        OPENING_VARIANCE_TARGET: "2",
    }
)
#: The fingerprint of what machines read, per released version. A line is added
#: for a new version; a line that is here is never changed.
RELEASED: Final[Mapping[str, str]] = MappingProxyType(
    {
        "2": "a6d117ec57b2cfc32db51f4b6220e3a21a628e8cc9eac6d22be8d06044d2d45d",
        "3": "1327fe42353e7449fc02ade50f35170d06ec11dc80b4393358aae5b6dd2c25ec",
    }
)


__all__ = [
    "ASSET_SALE",
    "BILLING_OWNER",
    "CASH",
    "CATALOGUE_VERSION",
    "CATEGORY",
    "CUSTOMER_CREDIT",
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
    "RELEASED",
    "REVENUE",
    "REVENUE_CLASS",
    "SALES_DISCOUNT",
    "SINCE",
    "SOURCE",
    "TAX_CODE_ID",
    "TAX_EVIDENCE_MISMATCH",
    "TO_BE_PAID_BACK",
    "TREATMENT_CODE",
    "UNKEYED_REASON",
    "WITHHOLDING_RECEIVABLE",
    "catalogue_data",
]

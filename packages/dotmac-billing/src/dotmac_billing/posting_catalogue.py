"""Billing's posting role catalogue: published DATA, not code in accounting.

Billing states which economic roles a fact moves and under which structural
keys; it never names an account (ADR 0020 amendment 2026-12-07). The accounting
posting intake validates every line against this catalogue, which the assembly
registers from ``catalogue_data()`` (accounting never imports billing and billing
never imports accounting). Account classes use accounting's vocabulary as plain
strings so billing needs no accounting import; ``ANY`` admits every class.

Design GAP-7 section 2.3. Role names and key names match the wire pattern
``^[a-z][a-z0-9_]{0,63}$`` of ``accounting.posting.consequence.v1``.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Final

CATALOGUE_OWNER: Final = "billing"
CATALOGUE_VERSION: Final = "1"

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
NON_CASH_CREDIT_COST: Final = "non_cash_credit_cost"
OPENING_CLEARING: Final = "opening_clearing"
OPENING_VARIANCE_SUSPENSE: Final = "opening_variance_suspense"
OPENING_VARIANCE_TARGET: Final = "opening_variance_target"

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
    classes: tuple[str, ...],
    *,
    mapping: tuple[str, ...] = (),
    required: tuple[str, ...] = (),
    wildcard: bool = False,
    meaning: str,
    phase: str | None = None,
) -> dict[str, Any]:
    return {
        "role": role,
        "mapping_keys": list(mapping),
        "required_keys": list(required),
        "allowed_classes": sorted(classes),
        "wildcard_allowed": wildcard,
        "meaning": meaning,
        "tax_phase": phase,
    }


def catalogue_data() -> dict[str, Any]:
    """The catalogue in the shape accounting's ``RoleCatalogue.from_data`` parses."""
    return {
        "owner": CATALOGUE_OWNER,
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


def catalogue_digest() -> str:
    body = json.dumps(
        catalogue_data(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def declared_roles() -> frozenset[str]:
    return frozenset(item["role"] for item in catalogue_data()["roles"])


__all__ = [
    "CASH",
    "CATALOGUE_OWNER",
    "CATALOGUE_VERSION",
    "CUSTOMER_CREDIT",
    "ISSUE_DATE_KEY",
    "NON_CASH_CREDIT_COST",
    "OPENING_CLEARING",
    "OPENING_VARIANCE_SUSPENSE",
    "OPENING_VARIANCE_TARGET",
    "OUTPUT_TAX_SETTLED",
    "OUTPUT_TAX_UNSETTLED",
    "PREPAID_FUNDING",
    "RECEIVABLE",
    "REVENUE",
    "SALES_DISCOUNT",
    "NO_REVENUE_CLASS",
    "TAX_EVIDENCE_MISMATCH",
    "UNKEYED_REASON",
    "WITHHOLDING_RECEIVABLE",
    "catalogue_data",
    "catalogue_digest",
    "declared_roles",
]

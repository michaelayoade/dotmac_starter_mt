"""Billing as an application composes it: what it declares, with its pages."""

from __future__ import annotations

from dotmac_billing.account_pages import module
from dotmac_billing.declared import (
    ACCOUNT_NAMES_POINT,
    APPROVALS_POINT,
    COMMANDS,
    DRAFT_TABLES,
    LINE_TAX_POINT,
    LOCK_ORDER,
    PORTAL_PAYMENTS_POINT,
    REPEAT_RULES,
)

__all__ = [
    "ACCOUNT_NAMES_POINT",
    "APPROVALS_POINT",
    "COMMANDS",
    "DRAFT_TABLES",
    "LINE_TAX_POINT",
    "LOCK_ORDER",
    "PORTAL_PAYMENTS_POINT",
    "REPEAT_RULES",
    "module",
]

"""Banking, as money-flows asks it. ``banking_link`` answers; without it a bank
line is given to nobody and a payout names no bank account."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.contributions import partner
from dotmac_kernel.module_choice import ModuleSwitchedOff

BANK: Final = "money_flows.bank"


def banking() -> Any:
    """The one that answers, or ``None``."""
    try:
        return partner(BANK)
    except ModuleSwitchedOff:
        return None


__all__ = ["BANK", "banking"]

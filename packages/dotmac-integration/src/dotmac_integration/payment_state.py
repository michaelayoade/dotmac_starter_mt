"""Where one payment stands, in the same words for every provider.

One payment is one reference on one connection. A later word about it replaces
the earlier one, except that money that moved never goes back to not moved (a
refund or a dispute is its own notice, not an earlier state).
"""

from __future__ import annotations

from typing import Final

#: The provider has the payment and has not finished with it.
UNDER_WAY: Final = "under_way"
PAID: Final = "paid"
FAILED: Final = "failed"
#: Sent, and whether the provider has it is not known: never read as failed.
UNKNOWN: Final = "unknown"

_WORDS: Final = {
    **dict.fromkeys(("success", "successful", "succeeded", "processed"), PAID),
    **dict.fromkeys(("pending", "processing", "ongoing", "queued"), UNDER_WAY),
    **dict.fromkeys(("failed", "abandoned", "reversed", "cancelled"), FAILED),
}


def state_of(provider_status: object) -> str:
    """ "paid", "under_way" or "failed"; "" for a word not known, never guessed."""
    return _WORDS.get(str(provider_status or "").casefold(), "")


def later_state(known: str, told: str) -> str:
    """The state after being told ``told`` of a payment last known as ``known``."""
    if known == PAID:
        return PAID
    return told or known

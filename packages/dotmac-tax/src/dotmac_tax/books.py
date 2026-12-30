"""What tax books by role; the company's posting rules say which account."""

from __future__ import annotations

from typing import Any, Final

OWNER: Final = "tax"
TAX_OWED: Final = "tax_owed"
PENALTY: Final = "tax_penalty"
INTEREST: Final = "tax_interest"
TAX_OUTPUT: Final = "tax_output"
TAX_INPUT: Final = "tax_input"
TAX_TO_RECEIVE: Final = "tax_to_receive"
TAX_WITHHELD: Final = "tax_withheld"
TAX_ACCRUED: Final = "tax_accrued"
TAX_ADJUSTMENT: Final = "tax_adjustment"
#: Which return the money pays; one account for all others if none is said.
RETURN_KEY: Final = "return_code"


def catalogue_data() -> dict[str, Any]:
    """The roles, in the shape accounting's ``RoleCatalogue.from_data`` reads."""

    def role(name: str, classes: list[str], meaning: str, keyed: bool) -> Any:
        return {
            "role": name,
            "mapping_keys": [RETURN_KEY] if keyed else [],
            "allowed_classes": classes,
            "wildcard_allowed": keyed,
            "meaning": meaning,
        }

    return {
        "owner": OWNER,
        "version": "2",
        "roles": [
            role(TAX_OWED, ["LIABILITY", "ASSET"], "tax owed to the office", True),
            role(TAX_OUTPUT, ["LIABILITY", "ASSET"], "tax charged on sales", True),
            role(TAX_INPUT, ["ASSET", "LIABILITY"], "tax paid on purchases", True),
            role(TAX_TO_RECEIVE, ["ASSET", "LIABILITY"], "tax to get back", True),
            role(TAX_WITHHELD, ["LIABILITY", "ASSET"], "tax kept from others", True),
            role(
                TAX_ACCRUED,
                ["LIABILITY", "ASSET", "EXPENSE"],
                "other tax charged, before it is filed",
                True,
            ),
            role(
                TAX_ADJUSTMENT,
                ["EXPENSE", "REVENUE", "LIABILITY", "ASSET"],
                "the other side of an adjustment on a return",
                True,
            ),
            role(PENALTY, ["EXPENSE"], "penalties for tax", False),
            role(INTEREST, ["EXPENSE"], "interest on late tax", False),
        ],
    }


__all__ = [
    "INTEREST",
    "OWNER",
    "PENALTY",
    "RETURN_KEY",
    "TAX_ACCRUED",
    "TAX_ADJUSTMENT",
    "TAX_INPUT",
    "TAX_OUTPUT",
    "TAX_OWED",
    "TAX_TO_RECEIVE",
    "TAX_WITHHELD",
    "catalogue_data",
]

"""The typed shape of an owner's roles, as every owner of this package gives them."""

from __future__ import annotations

from typing import Literal, TypedDict

#: ``deferred``: tax that waits for payment; ``due``: tax that is owed.
TaxPhase = Literal["deferred", "due"]
AccountClassName = Literal["ANY", "ASSET", "EQUITY", "EXPENSE", "LIABILITY", "REVENUE"]


class RoleData(TypedDict):
    role: str
    #: Alternatives: a line carries exactly one, which chooses the account.
    mapping_keys: list[str]
    #: Always there, and choose nothing.
    required_keys: list[str]
    allowed_classes: list[AccountClassName]
    wildcard_allowed: bool
    meaning: str
    tax_phase: TaxPhase | None


class CatalogueData(TypedDict):
    owner: str
    version: str
    roles: list[RoleData]


__all__ = ["AccountClassName", "CatalogueData", "RoleData", "TaxPhase"]

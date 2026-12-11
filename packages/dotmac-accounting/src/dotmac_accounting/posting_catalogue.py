"""Role catalogue registry for the posting intake.

A *role catalogue* is DATA published by a producer (billing publishes its own):
which roles it may send, which structural keys each role carries, which account
classes a role may map to, and whether a ``*`` wildcard mapping is allowed.
Accounting holds no producer code: the assembly registers the producer's
published catalogue data here, and the intake validates every line against it.

Account classes use accounting's vocabulary (``AccountClass``); the design's
"income" is ``REVENUE``, and ``ANY`` admits every class.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from dotmac_accounting.contracts import AccountClass, AccountingError
from dotmac_accounting.posting_contract import (
    _KEY_NAME,
    _ROLE,
    ISSUE_DATE_KEY,
    ConsequenceLine,
    canonical_json_bytes,
)

ANY_CLASS: Final = "ANY"
WILDCARD: Final = "*"


class CatalogueError(AccountingError):
    """A role catalogue is malformed, duplicated or conflicts with a registered one."""


@dataclass(frozen=True, slots=True)
class RoleSpec:
    """One role of a producer catalogue.

    ``mapping_keys`` are alternatives: a line must carry exactly one of them and
    its value selects the account rule (empty for a keyless role such as
    ``receivable``). ``required_keys`` must be present but never select an
    account (for example a document issue date carried as a memo key).
    ``allowed_classes`` is a set of ``AccountClass`` values or ``ANY``.
    """

    role: str
    mapping_keys: tuple[str, ...]
    allowed_classes: frozenset[str]
    wildcard_allowed: bool
    required_keys: tuple[str, ...] = ()
    meaning: str = ""
    #: Output-tax timing marker (data, so accounting hard-codes no producer
    #: role name): ``deferred`` is the unsettled-tax role, ``due`` the settled
    #: one. ``None`` for every other role.
    tax_phase: str | None = None

    def admits_class(self, account_class: AccountClass) -> bool:
        return (
            ANY_CLASS in self.allowed_classes
            or account_class.value in self.allowed_classes
        )

    def to_data(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "mapping_keys": list(self.mapping_keys),
            "required_keys": list(self.required_keys),
            "allowed_classes": sorted(self.allowed_classes),
            "wildcard_allowed": self.wildcard_allowed,
            "meaning": self.meaning,
            "tax_phase": self.tax_phase,
        }


@dataclass(frozen=True, slots=True)
class RoleCatalogue:
    owner: str
    version: str
    roles: Mapping[str, RoleSpec]

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> RoleCatalogue:
        """Parse published catalogue data (a JSON-able mapping); fail closed."""
        try:
            owner = str(data["owner"]).strip()
            version = str(data["version"]).strip()
            raw_roles = data["roles"]
        except KeyError as exc:
            raise CatalogueError(f"catalogue data lacks {exc.args[0]!r}") from None
        if not owner or not version or not isinstance(raw_roles, list) or not raw_roles:
            raise CatalogueError("catalogue needs owner, version and roles")
        valid_classes = {c.value for c in AccountClass} | {ANY_CLASS}
        roles: dict[str, RoleSpec] = {}
        for item in raw_roles:
            if not isinstance(item, Mapping) or "role" not in item:
                raise CatalogueError("each catalogue role is an object with a role")
            extra = set(item) - {
                "role",
                "mapping_keys",
                "required_keys",
                "allowed_classes",
                "wildcard_allowed",
                "meaning",
                "tax_phase",
            }
            if extra:
                raise CatalogueError(f"unknown role field(s): {sorted(extra)}")
            name = str(item["role"])
            if _ROLE.fullmatch(name) is None:
                raise CatalogueError(f"role name {name!r} is not a valid wire name")
            classes = frozenset(item["allowed_classes"])
            if not classes or not classes <= valid_classes:
                raise CatalogueError(f"role {name}: invalid allowed_classes")
            mapping = tuple(item.get("mapping_keys", ()))
            required = tuple(item.get("required_keys", ()))
            for key in (*mapping, *required):
                if not isinstance(key, str) or _KEY_NAME.fullmatch(key) is None:
                    raise CatalogueError(f"role {name}: invalid key name")
            wildcard = bool(item.get("wildcard_allowed", False))
            if wildcard and not mapping:
                raise CatalogueError(f"role {name}: a keyless role has no wildcard")
            if set(mapping) & set(required):
                raise CatalogueError(f"role {name}: key is both mapping and required")
            phase = item.get("tax_phase")
            if phase not in {None, "deferred", "due"}:
                raise CatalogueError(f"role {name}: invalid tax_phase")
            if phase is not None and (wildcard or not mapping):
                raise CatalogueError(
                    f"role {name}: tax-phase roles are keyed, no wildcard"
                )
            if phase is not None and ISSUE_DATE_KEY not in required:
                raise CatalogueError(
                    f"role {name}: a tax-phase role must require {ISSUE_DATE_KEY}"
                )
            if name in roles:
                raise CatalogueError(f"role {name} declared twice")
            roles[name] = RoleSpec(
                role=name,
                mapping_keys=mapping,
                allowed_classes=classes,
                wildcard_allowed=wildcard,
                required_keys=required,
                meaning=str(item.get("meaning", "")),
                tax_phase=phase,
            )
        phased = [r for r in roles.values() if r.tax_phase is not None]
        for phase_name in ("deferred", "due"):
            if sum(r.tax_phase == phase_name for r in phased) > 1:
                raise CatalogueError(f"more than one {phase_name} tax-phase role")
        if len({tuple(sorted(r.mapping_keys)) for r in phased}) > 1:
            raise CatalogueError("tax-phase roles must share the same mapping keys")
        return cls(owner=owner, version=version, roles=roles)

    def to_data(self) -> dict[str, Any]:
        return {
            "owner": self.owner,
            "version": self.version,
            "roles": [self.roles[name].to_data() for name in sorted(self.roles)],
        }

    def digest(self) -> str:
        return hashlib.sha256(canonical_json_bytes(self.to_data())).hexdigest()

    def undeclared_roles(self, lines: Iterable[ConsequenceLine]) -> list[str]:
        return sorted({line.role for line in lines if line.role not in self.roles})

    def line_key_problems(self, line: ConsequenceLine) -> list[str]:
        """Codes for a declared role whose line carries the wrong keys."""
        spec = self.roles.get(line.role)
        if spec is None:
            return ["undeclared_role"]
        present = {name for name, _ in line.keys}
        problems: list[str] = []
        chosen = present & set(spec.mapping_keys)
        if spec.mapping_keys and len(chosen) != 1:
            problems.append("exactly_one_mapping_key_required")
        if not spec.mapping_keys and present - set(spec.required_keys):
            problems.append("unexpected_key")
        if spec.mapping_keys and present - set(spec.mapping_keys) - set(
            spec.required_keys
        ):
            problems.append("unexpected_key")
        if set(spec.required_keys) - present:
            problems.append("required_key_missing")
        if ISSUE_DATE_KEY in spec.required_keys:
            value = dict(line.keys).get(ISSUE_DATE_KEY)
            if value is not None and not _is_iso_date(value):
                problems.append("issue_date_invalid")
        return problems


def _is_iso_date(value: str) -> bool:
    from datetime import date

    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


class RoleCatalogueRegistry:
    """Per-assembly registry of producer catalogues (never process-global)."""

    def __init__(self) -> None:
        self._by_owner: dict[str, RoleCatalogue] = {}

    def register(self, catalogue: RoleCatalogue) -> None:
        existing = self._by_owner.get(catalogue.owner)
        if existing is not None and existing.digest() != catalogue.digest():
            raise CatalogueError(
                f"owner {catalogue.owner!r} already registered a different catalogue"
            )
        self._by_owner[catalogue.owner] = catalogue

    def get(self, owner: str) -> RoleCatalogue:
        try:
            return self._by_owner[owner]
        except KeyError:
            raise CatalogueError(
                f"no role catalogue registered for {owner!r}"
            ) from None

    def owners(self) -> frozenset[str]:
        return frozenset(self._by_owner)


__all__ = [
    "ANY_CLASS",
    "WILDCARD",
    "CatalogueError",
    "RoleCatalogue",
    "RoleCatalogueRegistry",
    "RoleSpec",
]

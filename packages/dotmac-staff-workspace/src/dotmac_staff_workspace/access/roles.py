"""Role vocabulary: code roles, declared-only composition, SoD pair warnings.

Pure over the process-active permission catalogue; no I/O.

**Code roles.** The names `PermissionSpec.default_roles` mentions: a new role of
such a name starts with those rights, no company may take the name, and the
role is not renamed or retired. What a role holds NOW is in the database and is
answered by `dotmac_kernel.role_rights`, not here.

**SoD.** An assembly registers role pairs one person should not hold together.
Violations are WARNINGS; enforcement is the tenant dual-control policy (default
off, never compulsory).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from dotmac_kernel.contributions import ContributionError, loaded_modules
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.permissions import (
    STAFF_ROLE,
    SUPER_ROLE,
    PermissionCatalogue,
    active_permissions,
)


@dataclass(frozen=True, slots=True)
class CodeRole:
    slug: str
    permission_codes: tuple[str, ...]
    read_only: bool = True


@dataclass(frozen=True, slots=True)
class SodWarning:
    roles: tuple[str, str]
    message: str


def hidden_rights() -> frozenset[str]:
    """Rights of modules that are switched off: not shown and not granted."""
    try:
        return loaded_modules().hidden_rights
    except ContributionError:  # a process that composed no modules
        return frozenset()


def _bound(catalogue: PermissionCatalogue) -> dict[str, set[str]]:
    by_slug: dict[str, set[str]] = {}
    for code in catalogue.codes():
        spec = catalogue.spec(code)
        if spec is None:  # pragma: no cover - codes() and spec() agree
            continue
        for slug in spec.default_roles:
            by_slug.setdefault(slug, set()).add(code)
    staff = catalogue.start_codes(STAFF_ROLE)
    if staff:
        by_slug.setdefault(STAFF_ROLE, set()).update(staff)
    return by_slug


def code_roles(catalogue: PermissionCatalogue | None = None) -> tuple[CodeRole, ...]:
    """The code roles as shown: without the rights of switched-off modules."""
    catalogue = active_permissions() if catalogue is None else catalogue
    hidden = hidden_rights()
    return tuple(
        CodeRole(slug=slug, permission_codes=tuple(sorted(codes - hidden)))
        for slug, codes in sorted(_bound(catalogue).items())
        if codes - hidden
    )


def code_role_slugs(catalogue: PermissionCatalogue | None = None) -> frozenset[str]:
    """Every name a declared right starts with, switched off or not, and Super
    administrator: these roles are not renamed or retired."""
    catalogue = active_permissions() if catalogue is None else catalogue
    return catalogue.declared_role_slugs() | {SUPER_ROLE}


def validate_composition(
    permission_codes: Iterable[str], catalogue: PermissionCatalogue | None = None
) -> tuple[str, ...]:
    """The sorted, de-duplicated codes, or `BadRequestError` naming every
    undeclared one. Fails closed: an empty catalogue declares nothing."""
    catalogue = active_permissions() if catalogue is None else catalogue
    wanted = sorted(set(permission_codes))
    hidden = hidden_rights()
    undeclared = [
        code for code in wanted if not catalogue.is_declared(code) or code in hidden
    ]
    if undeclared:
        raise BadRequestError(
            "undeclared permission code(s): " + ", ".join(sorted(undeclared))
        )
    return tuple(wanted)


_SOD_PAIRS: set[frozenset[str]] = set()


def register_sod_pairs(pairs: Iterable[tuple[str, str]]) -> None:
    """Register role pairs that must not be held together (assembly-owned).

    Import-time registration, the same shape as Template Studio's
    `register_contexts`. A pair of one role with itself is refused.
    """
    for first, second in pairs:
        if first == second or not first or not second:
            raise ValueError("an SoD pair needs two different, non-empty role slugs")
        _SOD_PAIRS.add(frozenset((first, second)))


def registered_sod_pairs() -> frozenset[frozenset[str]]:
    return frozenset(_SOD_PAIRS)


def sod_warnings(role_slugs: Iterable[str]) -> tuple[SodWarning, ...]:
    held = set(role_slugs)
    found: list[SodWarning] = []
    for pair in sorted(_SOD_PAIRS, key=sorted):
        if pair <= held:
            first, second = sorted(pair)
            found.append(
                SodWarning(
                    roles=(first, second),
                    message=(
                        f"roles {first!r} and {second!r} are a separation-of-duties "
                        "pair; the tenant dual-control policy decides enforcement"
                    ),
                )
            )
    return tuple(found)


__all__ = [
    "CodeRole",
    "SodWarning",
    "code_role_slugs",
    "code_roles",
    "register_sod_pairs",
    "registered_sod_pairs",
    "sod_warnings",
    "validate_composition",
]

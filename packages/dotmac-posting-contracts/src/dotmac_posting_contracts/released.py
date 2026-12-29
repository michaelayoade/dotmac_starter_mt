"""Does a released version still read as it was released?

The fingerprint covers what machines read of every role that existed in that
version: its name, keys, account classes, wildcard and VAT mark. The sentence
that explains a role is not in it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Final

from dotmac_posting_contracts.catalogue import CatalogueData, RoleData

_MEANING: Final = "meaning"


def _read(role: RoleData) -> dict[str, object]:
    return {name: value for name, value in role.items() if name != _MEANING}


def fingerprint(data: CatalogueData, since: Mapping[str, str], version: str) -> str:
    """Of the roles of ``data`` that ``version`` has. A role with no ``since``
    is an error, never left out."""
    roles = sorted(
        (
            _read(role)
            for role in data["roles"]
            if int(since[role["role"]]) <= int(version)
        ),
        key=lambda role: str(role["role"]),
    )
    body = json.dumps(
        {"owner": data["owner"], "roles": roles},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def changed(
    data: CatalogueData,
    since: Mapping[str, str],
    released: Mapping[str, str],
) -> list[str]:
    """What is wrong with ``data`` against what was released; empty when right."""
    found = [
        f"version {version}: a released role was changed, added or removed"
        for version, known in sorted(released.items())
        if fingerprint(data, since, version) != known
    ]
    current = data["version"]
    if current not in released:
        found.append(f"version {current} has no released fingerprint")
    found += [
        f"{role}: since {came}, after the current version"
        for role, came in sorted(since.items())
        if int(came) > int(current)
    ]
    found += [
        f"{role}: has a version but is not in the catalogue"
        for role in sorted(set(since) - {r["role"] for r in data["roles"]})
    ]
    return found


__all__ = ["changed", "fingerprint"]

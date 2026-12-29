"""What the app supplies: the grants a licence can be issued for."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.orm import Session

from dotmac_licensing.ports import LicensableGrant


class Grants(Protocol):
    def choices(self, db: Session) -> list[tuple[str, str]]:
        """(allocation reference, what a person reads)."""
        ...

    def grant(
        self, db: Session, allocation_ref: str, terms: Mapping[str, Any]
    ) -> LicensableGrant:
        """The grant for one allocation; a ``ValueError`` refuses it."""
        ...


@dataclass(frozen=True, slots=True)
class LicensingHost:
    grants: Grants | None = None


_HOST = LicensingHost()


def install_licensing_host(host: LicensingHost) -> None:
    global _HOST
    _HOST = host


def licensing_host() -> LicensingHost:
    return _HOST

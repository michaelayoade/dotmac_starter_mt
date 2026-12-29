"""A listed secret name must exist in the sealed store. For tests that hand the
engine their own resolver, a row is enough; its value is never opened."""

from __future__ import annotations

from typing import Any

from dotmac_integration.sealed_store import ConnectorSecret, stored_names


def list_stored(db: Any, installation: Any, *names: str) -> None:
    for name in set(names) - stored_names(db, installation.id):
        db.add(
            ConnectorSecret(
                installation_id=installation.id,
                name=name,
                sealed_value="sealed:v1:test:unopened",
            )
        )
    db.flush()

"""A file is read and deleted at the connection it was written to (D-663)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_files.connected import ConnectedStorageProvider

TENANT = uuid4()
KEY = f"tenants/{TENANT}/a"


def test_the_place_is_asked_and_forgotten() -> None:
    connection, done = uuid4(), []
    client = SimpleNamespace(delete=lambda key: done.append(("delete", key)))
    places = SimpleNamespace(
        client=lambda tenant, key: (connection, client),
        forget=lambda tenant, key: done.append(("forget", key)),
    )
    ConnectedStorageProvider(lambda tenant: None, places=places).delete(KEY)
    assert done == [("delete", KEY), ("forget", KEY)]

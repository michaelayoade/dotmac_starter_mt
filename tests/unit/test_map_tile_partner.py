"""The map's background comes from the module that gives one, or none."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from dotmac_staff_workspace import map_pages


def test_no_giver_means_no_tile_source(monkeypatch: Any) -> None:
    monkeypatch.setattr(map_pages, "partner", lambda point: None)

    assert map_pages._source(None, uuid4()) is None


def test_the_giver_is_asked_for_this_organisation(monkeypatch: Any) -> None:
    organisation = uuid4()
    monkeypatch.setattr(
        map_pages, "partner", lambda point: lambda db, tenant: (point, tenant)
    )

    assert map_pages._source(None, organisation) == (
        "staff_workspace.tile_source",
        organisation,
    )

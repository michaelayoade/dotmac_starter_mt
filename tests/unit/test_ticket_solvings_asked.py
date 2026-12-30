"""D-1849: the reader takes the solvings' condition. Built, never sent; written,
not run."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.dataset_query import DatasetQuery
from dotmac_kernel.datasets import Use, Viewer
from dotmac_ticketing.screens.measures import SOLVINGS


@pytest.mark.parametrize("road", [Use.LIST, Use.FILE])
def test_the_solvings_are_asked_without_the_reopened_ones(
    monkeypatch: pytest.MonkeyPatch, road: Use
) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", "unit-test-" * 4)
    viewer = Viewer(uuid4(), lambda right: True, "staff")
    query = DatasetQuery(viewer, ("id", "fact"), {}, None, 1, road=road)
    reader = SOLVINGS.reader
    asked = reader.filtered_query(TenantScope(uuid4()), query)  # type: ignore[attr-defined]
    assert "NOT (EXISTS" in str(asked)

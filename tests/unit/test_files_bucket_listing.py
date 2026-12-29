"""Listing the chosen bucket opens its own session of the organisation."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_files import connected_link


def test_the_chosen_bucket_is_listed_over_the_application_s_own_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = object()
    runtime = SimpleNamespace(tenant_session=lambda tenant_id: nullcontext("db"))
    monkeypatch.setattr(connected_link, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(
        connected_link, "live_client", lambda *a: SimpleNamespace(client=client)
    )
    assert connected_link._bucket(uuid4()) is client

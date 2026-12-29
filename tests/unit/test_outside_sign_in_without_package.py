"""An app without the package that checks a provider's answer has no outside
sign-in. Written new, not run."""

from __future__ import annotations

import sys
from uuid import uuid4

import pytest
from dotmac_integration.outside_sign_in import ConnectedProviders


def test_no_link_and_no_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "dotmac_auth_oidc", None)
    source = ConnectedProviders()
    # nothing is read: the database is never touched
    assert source.codes(None, uuid4()) == {}  # type: ignore[arg-type]
    assert source.client(None, uuid4(), "any", "https://app.example") is None  # type: ignore[arg-type]

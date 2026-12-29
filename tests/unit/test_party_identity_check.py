"""Checking a person's identity number. New tests from the rules, unrun; asking
a provider is not exercised here."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_party import identity
from dotmac_party.contracts import PartyInvariantError
from dotmac_party.identity_record import IDENTITY


def test_checking_is_an_action_with_a_right_of_its_own() -> None:
    codes = [a.code for a in IDENTITY.kind.declared.spec.actions]
    assert "check" in codes


def test_the_right_to_see_the_details_does_not_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(identity.openers, "identity_rights", lambda *a: None)
    with pytest.raises(PartyInvariantError):
        identity.ask_identity_check(
            None,  # type: ignore[arg-type]
            scope=SimpleNamespace(tenant_id=uuid4()),  # type: ignore[arg-type]
            can=lambda right: right != identity.CHECK_RIGHT,
            actor=uuid4(),
            party_id=uuid4(),
        )

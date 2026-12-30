"""Party with no link to the integrator, or with asking switched off: asking is
refused in words and a number is "Not checked". Written new, not run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_party import identity


def _row(*_a: object) -> SimpleNamespace:
    return SimpleNamespace(
        identity_number_secret_sealed="sealed",
        consent_at=datetime.now(UTC),
        consent_how="in person",
        date_of_birth=None,
    )


def test_asking_is_refused_without_the_link_or_with_it_switched_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = SimpleNamespace(first_name="Made-up", last_name="Person")
    monkeypatch.setattr(identity.openers, "identity_rights", lambda *a: None)
    monkeypatch.setattr(identity, "_row", _row)
    monkeypatch.setattr(identity, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(identity, "link_on", lambda *a: False)
    with pytest.raises(identity.NoIdentityCheck, match="No identity check"):
        identity.ask_identity_check(
            SimpleNamespace(get=lambda *a: person),  # type: ignore[arg-type]
            scope=TenantScope(uuid4()),
            can=lambda right: True,
            actor=uuid4(),
            party_id=uuid4(),
        )


def test_without_the_link_nothing_is_said_to_be_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(identity, "partner", lambda point: None)
    monkeypatch.setattr(identity, "_require_read", lambda *a: None)
    monkeypatch.setattr(identity, "_row", _row)
    scope = TenantScope(uuid4())
    said = identity.check_word(
        None,  # type: ignore[arg-type]
        scope=scope,
        can=lambda right: True,
        party_id=uuid4(),
    )
    assert said[0] == "Not checked"
    assert (
        identity.word_for_number(
            None,  # type: ignore[arg-type]
            scope=scope,
            party_id=uuid4(),
            number="00000000000",
        )
        == ""
    )
    with pytest.raises(identity.NoIdentityCheck):
        identity.accept_difference(
            None,  # type: ignore[arg-type]
            scope=scope,
            can=lambda right: True,
            actor=uuid4(),
            party_id=uuid4(),
            reason="compared",
        )

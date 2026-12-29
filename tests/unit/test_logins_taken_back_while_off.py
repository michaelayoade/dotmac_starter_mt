"""D-522: a login is taken back also while network access is switched off."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_network_access import services_partner
from dotmac_network_access.manifest import module as network_access
from dotmac_services import ports


@pytest.mark.parametrize("signal", [ports.LOGIN_ENDED, ports.LOGIN_HANDED_OVER])
def test_it_is_followed_with_the_module_off(signal: str) -> None:
    found = [f for f in network_access.followers if f.on == signal]
    assert len(found) == 1 and found[0].even_off


def test_each_ended_service_with_a_live_login_is_retired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retired: list[str] = []
    monkeypatch.setattr(
        services_partner,
        "retire",
        lambda db, *, tenant_id, service_ref: retired.append(service_ref),
    )
    db = SimpleNamespace(scalars=lambda query: SimpleNamespace(all=lambda: ["a"]))
    services_partner.ended(db, uuid4(), ("a", "b"))  # type: ignore[arg-type]
    assert retired == ["a"]

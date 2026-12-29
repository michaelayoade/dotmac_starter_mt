"""A differing identity answer is accepted with a reason, by somebody else.
Written new, not run."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_party import identity
from dotmac_party.contracts import PartyInvariantError


def _accept(actor, party, reason):  # type: ignore[no-untyped-def]
    identity.accept_difference(
        None,  # type: ignore[arg-type]
        scope=TenantScope(uuid4()),
        can=lambda code: True,
        actor=actor,
        party_id=party,
        reason=reason,
    )


def test_ones_own_is_refused() -> None:
    me = uuid4()
    with pytest.raises(PartyInvariantError, match="somebody else"):
        _accept(me, me, "I looked")


def test_no_reason_is_refused() -> None:
    with pytest.raises(PartyInvariantError, match="why"):
        _accept(uuid4(), uuid4(), "  ")
